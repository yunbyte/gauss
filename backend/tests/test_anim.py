"""动画模块测试：代码清洗校验、任务 CRUD、路由分支与流水线重试。

真实 manim 渲染用一场最小场景跑通全链路（约 10 秒）；流水线的
生成与渲染打桩验证重试逻辑。
"""

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from app.anim.generator import strip_fences, validate_scene_code
from app.anim.renderer import RenderError, render
from app.main import app
from app.store import db

client = TestClient(app)

GOOD_CODE = """from manim import *

class GaussAnim(Scene):
    def construct(self):
        t = Text("解方程", font="Noto Sans CJK SC")
        self.play(Write(t))
        self.wait(0.5)
"""


def test_strip_fences_and_validate():
    fenced = f"```python\n{GOOD_CODE}```"
    assert "class GaussAnim" in strip_fences(fenced)
    assert validate_scene_code(GOOD_CODE)
    import pytest

    with pytest.raises(ValueError):
        validate_scene_code("class Other(Scene):\n    pass")


def test_forbidden_tex_detection():
    from app.anim.generator import find_forbidden_tex

    assert find_forbidden_tex("m = MathTex(r'x^2')")
    assert find_forbidden_tex("t = Tex('你好')")
    assert not find_forbidden_tex('t = Text("x² + 2x = 8", font="Noto Sans CJK SC")')


def test_task_crud_and_interrupted_sweep():
    session_id = db.create_session()
    message_id = db.add_message(session_id, "assistant", "解答")
    task_id = db.create_task(message_id)
    task = db.get_task(task_id)
    assert task and task["status"] == "pending" and task["message_id"] == message_id
    db.update_task(task_id, status="rendering", attempt=2)
    assert db.get_task(task_id)["attempt"] == 2
    db.update_task(task_id, status="success", video_path="anim/1.mp4")
    assert db.get_task(task_id)["video_path"] == "anim/1.mp4"
    # 遗留未完成任务在启动清账后变为失败
    task_id2 = db.create_task(message_id)
    db.mark_interrupted_tasks()
    assert db.get_task(task_id2)["status"] == "failed"
    assert db.get_task(task_id)["status"] == "success"


def test_anim_routes_404_and_task_query():
    assert client.post("/api/messages/999999/animation").status_code == 404
    session_id = db.create_session()
    user_msg = db.add_message(session_id, "user", "题目")
    assert client.post(f"/api/messages/{user_msg}/animation").status_code == 404
    assert client.get("/api/tasks/999999").status_code == 404


def test_pipeline_tex_violation_skips_render(monkeypatch):
    """首版含 MathTex：不送渲染，直接带修复信号回炉，第二版干净则成功。"""
    from app.anim import pipeline

    session_id = db.create_session()
    message_id = db.add_message(session_id, "assistant", "画出函数图像")
    task_id = db.create_task(message_id)
    tex_code = "from manim import *\nclass GaussAnim(Scene):\n    def construct(self):\n        self.play(Write(MathTex('x^2')))"
    render_calls = {"n": 0}

    async def fake_generate(content, alias=None):
        return tex_code

    async def fake_revise(content, code, error, alias=None):
        assert "LaTeX" in error  # 回炉信号必须是可执行的改法
        return GOOD_CODE

    async def spy_render(code, out_path):
        render_calls["n"] += 1
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"mp4")

    monkeypatch.setattr(pipeline, "generate_anim_script", fake_generate)
    monkeypatch.setattr(pipeline, "revise_anim_script", fake_revise)
    monkeypatch.setattr(pipeline, "render", spy_render)

    asyncio.run(pipeline.run_task(task_id, message_id, None))
    assert db.get_task(task_id)["status"] == "success"
    assert render_calls["n"] == 1  # Tex 版本没消耗渲染


def test_pipeline_retry_logic(monkeypatch):
    """第一次渲染失败回炉，第二次成功；状态按尝试次数推进。"""
    from app.anim import pipeline

    session_id = db.create_session()
    message_id = db.add_message(session_id, "assistant", "解方程 2x=8")
    task_id = db.create_task(message_id)

    calls = {"generate": 0, "revise": 0}

    async def fake_generate(content, alias=None):
        calls["generate"] += 1
        return GOOD_CODE

    async def fake_revise(content, code, error, alias=None):
        calls["revise"] += 1
        assert error  # 回炉时带着上一版的报错
        return GOOD_CODE

    async def flaky_render(code, out_path):
        if calls["revise"] == 0:
            raise RenderError("NameError: name 'Tixt' is not defined")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"fake-mp4")

    monkeypatch.setattr(pipeline, "generate_anim_script", fake_generate)
    monkeypatch.setattr(pipeline, "revise_anim_script", fake_revise)
    monkeypatch.setattr(pipeline, "render", flaky_render)

    asyncio.run(pipeline.run_task(task_id, message_id, None))
    task = db.get_task(task_id)
    assert task["status"] == "success"
    assert calls == {"generate": 1, "revise": 1}
    assert task["video_path"].endswith(".mp4")
    # 失败到上限的分支（换一份解答内容，避开上一任务的成片缓存）
    mid2 = db.add_message(session_id, "assistant", "另一道题的最终解答")
    task_id2 = db.create_task(mid2)

    async def always_fail(code, out_path):
        raise RenderError("语法错误")

    monkeypatch.setattr(pipeline, "render", always_fail)
    asyncio.run(pipeline.run_task(task_id2, mid2, None))
    failed = db.get_task(task_id2)
    assert failed["status"] == "failed" and failed["attempt"] == pipeline.MAX_ATTEMPTS


def test_render_real_scene(tmp_path: Path):
    """真实 manim 渲染一场最小场景，验证沙箱全链路。"""
    out = tmp_path / "a.mp4"
    asyncio.run(render(GOOD_CODE, out))
    assert out.exists() and out.stat().st_size > 1000
