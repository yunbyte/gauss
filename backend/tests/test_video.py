"""讲题视频管线单元测试：字幕、音轨拼装、任务表、场景代码与保底渲染。"""

import asyncio
import json
import math
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from app.store import db
from app.tts import quality
from app.video import audio
from app.video.audio import _assemble
from app.video.scene import SCENE_CLASS, build_scene_code
from app.video.subtitles import _format_timestamp, build_srt


def test_srt_blocks():
    storyboard = {"scenes": [{"speech": "第一段旁白"}, {"speech": "第二段旁白"}]}
    times = [
        {"index": 0, "start": 0.0, "duration": 3.5},
        {"index": 1, "start": 3.5, "duration": 2.25},
    ]
    srt = build_srt(storyboard, times)
    assert srt.split("\n\n")[0] == "1\n00:00:00,000 --> 00:00:03,500\n第一段旁白"
    assert "2\n00:00:03,500 --> 00:00:05,750\n第二段旁白" in srt


def test_srt_timestamp():
    assert _format_timestamp(0) == "00:00:00,000"
    assert _format_timestamp(3661.5) == "01:01:01,500"
    # 毫秒向下取整，块尾不越界
    assert _format_timestamp(2.9999) == "00:00:02,999"


def _write_silent_wav(path, seconds: float, framerate: int = 8000) -> None:
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(framerate)
        audio.writeframes(b"\x00\x00" * int(seconds * framerate))


def _write_tone_wav(path, frames: int, freq: float, framerate: int = 44100) -> None:
    """写定帧数的单音 wav（16 位单声道），帧数由调用方指定。"""
    samples = (0.12 * np.sin(2 * np.pi * freq * np.arange(frames) / framerate) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(framerate)
        out.writeframes(samples.tobytes())


def _raw_frames(path) -> bytes:
    with wave.open(str(path), "rb") as src:
        return src.readframes(src.getnframes())


# 三个长段取自三角形内角和那条视频，74983 帧是不足两秒的短段。其中 692654 与
# 74983 帧的段长经浮点秒数换算落在偶数下方一丝（如 1447047.999…），截断后为奇数字节
TRIANGLE_FRAMES = [74983, 621841, 692654, 433111]


def test_assemble_pads_each_scene(tmp_path):
    """主音轨按段长拼装：每段先写旁白真实帧，不足部分补静音，段表随之给出。"""
    first, second, track = tmp_path / "a.wav", tmp_path / "b.wav", tmp_path / "track.wav"
    _write_tone_wav(first, 8000, 200, framerate=8000)  # 1 秒：不足最短 2 秒，再加 0.4 秒停顿
    _write_tone_wav(second, 4000, 300, framerate=8000)  # 0.5 秒：2 秒，再加 0.8 秒片尾驻留
    scenes = _assemble([first, second], track)
    assert [(scene["start"], scene["duration"]) for scene in scenes] == [(0.0, 2.4), (2.4, 2.8)]
    assert _raw_frames(track) == (
        _raw_frames(first) + b"\x00\x00" * 11200 + _raw_frames(second) + b"\x00\x00" * 18400
    )


def test_assemble_keeps_sample_alignment(tmp_path):
    """各段旁白在主音轨里按采样帧对齐，段内其余部分全是静音。

    回归用例：段长曾由浮点秒数换算成字节数再截断，补静音少一个
    字节，主音轨自下一段起每个样本错开半个字节，全是满幅噪音。
    """
    parts = [tmp_path / f"{index}.wav" for index in range(len(TRIANGLE_FRAMES))]
    for index, (part, frames) in enumerate(zip(parts, TRIANGLE_FRAMES, strict=True)):
        _write_tone_wav(part, frames, 150 * (index + 1))
    track = tmp_path / "track.wav"
    scenes = _assemble(parts, track)
    _, samples = quality.read_wav(track)
    cursor = 0
    for index, (scene, part, frames) in enumerate(zip(scenes, parts, TRIANGLE_FRAMES, strict=True)):
        # 段长 = max(旁白 + 0.3 秒呼吸, 2 秒最短) + 停顿（末段 0.8 秒，其余 0.4 秒），按帧取整
        length = max(frames + 13230, 88200) + (35280 if index == len(parts) - 1 else 17640)
        assert np.array_equal(samples[cursor : cursor + frames], quality.read_wav(part)[1])
        assert not samples[cursor + frames : cursor + length].any()
        assert scene["start"] == pytest.approx(cursor / 44100, abs=0.001)
        assert scene["duration"] == pytest.approx(length / 44100, abs=0.001)
        cursor += length
    assert len(samples) == cursor
    assert quality.noisy_spans(track) == []


def _write_noise_wav(path, seconds: float, framerate: int = 44100) -> None:
    """写满幅白噪 wav，充当失真信号。"""
    samples = (0.95 * np.random.default_rng(0).standard_normal(int(seconds * framerate)) * 32767)
    samples = np.clip(samples, -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(framerate)
        out.writeframes(samples.tobytes())


def _stub_speech(monkeypatch, writer) -> None:
    """把逐段配音换成按段落序号写 wav 的桩。"""

    async def fake(text, out_path):
        writer(Path(out_path), int(Path(out_path).stem.split("-")[1]))

    monkeypatch.setattr(audio.tts_engine, "synthesize_one", fake)


def test_build_track_times_clean_speech(monkeypatch, tmp_path):
    """逐段配音走完整音轨流程：段表首尾相接，与主音轨等长，成品不含失真信号。"""
    _stub_speech(
        monkeypatch, lambda path, index: _write_tone_wav(path, TRIANGLE_FRAMES[index], 150 * (index + 1))
    )
    storyboard = {"scenes": [{"speech": f"第 {index} 段旁白"} for index in range(len(TRIANGLE_FRAMES))]}
    track, scenes = asyncio.run(audio.build_track(storyboard, tmp_path))
    assert [scene["index"] for scene in scenes] == list(range(len(TRIANGLE_FRAMES)))
    cursor = 0.0
    for scene in scenes:
        assert scene["start"] == pytest.approx(cursor, abs=0.002)
        cursor += scene["duration"]
    assert quality.duration(track) == pytest.approx(cursor, abs=0.01)
    assert quality.noisy_spans(track) == []


def test_build_track_rejects_distorted_track(monkeypatch, tmp_path):
    """成品主音轨含失真信号时中止出片。"""

    def writer(path, index):
        if index == 2:
            _write_noise_wav(path, 3.0)
        else:
            _write_tone_wav(path, TRIANGLE_FRAMES[index], 150 * (index + 1))

    _stub_speech(monkeypatch, writer)
    storyboard = {"scenes": [{"speech": "旁白"} for _ in TRIANGLE_FRAMES]}
    with pytest.raises(audio.AudioQualityError):
        asyncio.run(audio.build_track(storyboard, tmp_path))


def test_scene_code_carries_durations():
    storyboard = {
        "title": "冒烟",
        "scenes": [
            {
                "phase": "intro",
                "effect": "write",
                "lines": ["x = 1"],
                "highlight": [],
                "figure": None,
            }
        ],
    }
    code = build_scene_code(storyboard, [{"index": 0, "start": 0.0, "duration": 4.2}])
    assert "'duration': 4.2" in code
    assert SCENE_CLASS in code
    compile(code, "scene.py", "exec")


def test_video_db_roundtrip():
    session_id = db.create_session("视频任务")
    message_id = db.add_message(session_id, "assistant", "解：x = 1")
    video_id = db.create_video(message_id)
    db.update_video(video_id, status="running", stage="render", attempt=2)
    row = db.get_video(video_id)
    assert (row["status"], row["stage"], row["attempt"]) == ("running", "render", 2)

    db.update_video(
        video_id,
        status="success",
        video_path="video/x/lecture.mp4",
        storyboard=json.dumps({"title": "t"}, ensure_ascii=False),
    )
    row = db.get_video(video_id)
    assert row["video_path"] == "video/x/lecture.mp4"
    assert json.loads(row["storyboard"])["title"] == "t"
    assert db.get_latest_video(message_id)["id"] == video_id

    # 中断清理只影响未完成任务，成功任务不受波及
    other = db.create_video(message_id)
    db.update_video(other, status="running", stage="audio")
    db.mark_interrupted_videos()
    assert db.get_video(video_id)["status"] == "success"
    assert db.get_video(other)["status"] == "failed"

    assert db.delete_video(video_id) == "video/x/lecture.mp4"
    assert db.get_video(video_id) is None


def test_graph_fn_safety():
    from app.video.slides import _graph_fn

    fn = _graph_fn("y=1/x")
    assert math.isnan(fn(0))  # 除零不出值，画图时跳过该点
    assert fn(0.0001) == 20.0  # 巨值钳到边界

    parabola = _graph_fn("y=x²-4")
    assert parabola(2) == 0.0

    # ASCII 幂记号同样可解析（批量验证中模型偶发输出 x^2 形态）
    caret = _graph_fn("y=-x^2+2x+3")
    assert caret(3) == 0.0 and caret(-1) == 0.0 and caret(1) == 4.0


def test_draw_frame_smoke():
    from app.video.slides import _draw_frame

    scene = {"lines": ["解方程：x = 1", "两边减 3"], "highlight": [1], "figure": None}
    image = _draw_frame(scene, "冒烟标题", has_figure=False)
    assert image.size == (854, 480)


def test_run_video_task_falls_back_to_slides(monkeypatch):
    """模板渲染连续失败时降级幻灯片保底，字幕烧录后仍然出片。"""
    from app.video import pipeline, renderer
    from app.video.storyboard import validate_storyboard

    session_id = db.create_session("保底")
    message_id = db.add_message(session_id, "assistant", "解：x = 1")
    video_id = db.create_video(message_id)

    async def fake_storyboard(content, alias=None):
        return validate_storyboard(
            {
                "question_type": "equation",
                "title": "保底冒烟",
                "scenes": [
                    {"phase": "intro", "effect": "write", "speech": "先看题目。",
                     "board": {"lines": ["解方程：x + 1 = 2"]}},
                    {"phase": "step", "effect": "write", "speech": "目标是一。",
                     "board": {"lines": ["解方程：x + 1 = 2", "目标：求 x"]}},
                    {"phase": "step", "effect": "write", "speech": "两边减一。x 等于 1。",
                     "board": {"lines": ["解方程：x + 1 = 2", "目标：求 x", "两边减 1：x = 1"]}},
                    {"phase": "conclusion", "effect": "highlight", "speech": "解是 x 等于 1。",
                     "board": {"lines": ["解方程：x + 1 = 2", "目标：求 x", "两边减 1：x = 1"], "highlight": [3]}},
                ],
            }
        )

    async def fake_speech(text, out_path):
        _write_silent_wav(Path(out_path), 0.8)

    async def boom(scene_code, track, out):
        raise renderer.RenderError("模拟模板渲染失败")

    monkeypatch.setattr(pipeline, "generate_storyboard", fake_storyboard)
    monkeypatch.setattr(audio.tts_engine, "synthesize_one", fake_speech)
    monkeypatch.setattr(pipeline.renderer, "render_video", boom)

    asyncio.run(pipeline.run_video_task(video_id, message_id, None))
    row = db.get_video(video_id)
    assert row["status"] == "success", row["error"]
    produced = Path(db.MEDIA_DIR / row["video_path"])
    assert produced.is_file() and produced.stat().st_size > 0
    assert json.loads(row["storyboard"])["title"] == "保底冒烟"


def test_video_routes(monkeypatch):
    """路由层闭环：创建、幂等、单查、列表、404 与删除。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import routes_video

    async def instant_task(video_id, message_id, alias):
        db.update_video(video_id, status="success", video_path=f"video/{video_id}/lecture.mp4")

    monkeypatch.setattr(routes_video, "run_video_task", instant_task)
    app = FastAPI()
    app.include_router(routes_video.router)
    client = TestClient(app)

    session_id = db.create_session("路由")
    message_id = db.add_message(session_id, "assistant", "解：x = 1")
    user_message_id = db.add_message(session_id, "user", "问题")

    created = client.post(f"/api/messages/{message_id}/video")
    assert created.status_code == 200
    video_id = created.json()["id"]
    # 路由返回创建时的 pending；后台任务由事件循环调度，轮询到终态
    task = created.json()
    for _ in range(50):
        task = client.get(f"/api/videos/{video_id}").json()
        if task["status"] != "pending":
            break
        time.sleep(0.05)
    assert task["status"] == "success"
    assert task["video_url"].endswith("lecture.mp4")

    # 幂等：重复创建返回同一条任务
    assert client.post(f"/api/messages/{message_id}/video").json()["id"] == task["id"]
    assert client.get(f"/api/videos/{task['id']}").json()["id"] == task["id"]
    videos = client.get(f"/api/messages/{message_id}/videos").json()["videos"]
    assert [item["id"] for item in videos] == [task["id"]]
    # 非解答消息与不存在的任务都是 404
    assert client.post(f"/api/messages/{user_message_id}/video").status_code == 404
    assert client.get("/api/videos/999999").status_code == 404
    # 删除后单查 404
    assert client.delete(f"/api/videos/{task['id']}").json()["deleted"] == task["id"]
    assert client.get(f"/api/videos/{task['id']}").status_code == 404
