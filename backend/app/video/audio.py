"""讲题视频音轨：逐段配音与主音轨拼装。

音频是整条管线的时钟：每段旁白单独合成，实测时长加固定停顿得到
该段视频时长；主音轨按段时长帧级拼装（不足补静音）。画面渲染后
被强制对齐到主音轨长度，音画同步因此由构造保证而不是靠播放器。
段表(start/duration)同时供模板逐段定长与后续字幕定界使用。
成片用的主音轨在出片前整体过一遍质量检测。
"""

from __future__ import annotations

import wave
from pathlib import Path

from app.tts import engine as tts_engine
from app.tts import quality

# 段间停顿；片尾驻留稍长，也用来吸收视频相对音轨的帧取整误差
SEGMENT_GAP_SECONDS = 0.4
TAIL_SECONDS = 0.8
# 单段画面最短时长：旁白再短也保证过渡动画放得下
SCENE_MIN_SECONDS = 2.0
# 旁白后留下的呼吸空隙
SCENE_PAD_SECONDS = 0.3


class AudioQualityError(RuntimeError):
    """主音轨含失真信号，已中止出片。"""


async def build_track(storyboard: dict, workdir: Path) -> tuple[Path, list[dict]]:
    """逐段合成旁白并拼装主音轨，返回 (主音轨路径, 段表)。

    段长 = max(实测旁白时长 + 呼吸空隙, 最短时长) + 段间停顿；
    段表是音频时钟的唯一定义，模板与字幕都从这里取值。
    """
    workdir.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    for index, scene in enumerate(storyboard["scenes"]):
        wav = workdir / f"scene-{index}.wav"
        await tts_engine.synthesize_one(scene["speech"], wav)
        parts.append(wav)
    track = workdir / "track.wav"
    scenes = _assemble(parts, track)
    spans = quality.noisy_spans(track)
    if spans:
        raise AudioQualityError(f"主音轨自第 {spans[0][0]:.1f} 秒起含失真信号，已中止出片")
    return track, scenes


def _segment_frames(spoken: int, tail: int, rate: int) -> int:
    """一段在主音轨里占的采样帧数：旁白后留呼吸空隙，不足最短时长按最短计，再加段后停顿。"""
    return max(spoken + round(SCENE_PAD_SECONDS * rate), round(SCENE_MIN_SECONDS * rate)) + tail


def _assemble(parts: list[Path], out_path: Path) -> list[dict]:
    """按段拼装主音轨并给出段表：每段先写旁白的真实帧，再补静音到段长。

    段长全程按采样帧的整数计，各段采样参数须一致。段长不能由浮点
    秒数换算成字节数再截断：换算结果落在整数下方一丝时会少一个
    字节，主音轨自该处起每个样本都错开半个字节，之后全是满幅噪音。
    """
    with wave.open(str(parts[0]), "rb") as first:
        rate = first.getframerate()
        width, channels = first.getsampwidth(), first.getnchannels()
    block = width * channels
    gap = round(SEGMENT_GAP_SECONDS * rate)
    tail = round(TAIL_SECONDS * rate)
    scenes: list[dict] = []
    cursor = 0
    with wave.open(str(out_path), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(rate)
        for index, part in enumerate(parts):
            with wave.open(str(part), "rb") as src:
                data = src.readframes(src.getnframes())
            # 只写完整的采样帧：文件若在末尾缺半个样本，不能让它带偏后面的段
            spoken = len(data) // block
            data = data[: spoken * block]
            last = index == len(parts) - 1
            length = _segment_frames(spoken, tail if last else gap, rate)
            scenes.append({"index": index, "start": round(cursor / rate, 3), "duration": round(length / rate, 3)})
            out.writeframes(data)
            out.writeframes(b"\x00" * ((length - spoken) * block))
            cursor += length
    return scenes
