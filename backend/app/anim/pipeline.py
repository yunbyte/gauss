"""动画任务流水线：生成 → 渲染 → 失败回炉，上限 3 次尝试。

任务状态写入 SQLite（pending → rendering(attempt N) → success/failed），
前端按任务 ID 轮询。渲染报错的尾段连同旧代码回传模型修复重出。
视频产物按答案文本哈希内容寻址：同一份解答跨会话共享成片，
任务创建时若成片已存在则直接标记成功，不再渲染。
"""

from __future__ import annotations

import asyncio

from app.anim.generator import find_forbidden_tex, generate_anim_script, revise_anim_script
from app.anim.generator import _TEX_HINT
from app.anim.renderer import ANIM_DIR, RenderError, render
from app.store import db
from app.store.similarity import content_hash

MAX_ATTEMPTS = 3
GENERATE_RETRIES = 3


async def _generate_with_retry(coro_factory, task_id: int, attempt: int) -> str:
    """生成脚本的网络请求带重试：办公代理偶发瞬断不该烧掉一次尝试。"""
    last_exc: Exception | None = None
    for i in range(GENERATE_RETRIES):
        try:
            return await coro_factory()
        except Exception as exc:  # noqa: BLE001 网络类失败重试
            last_exc = exc
            db.update_task(task_id, status="rendering", attempt=attempt)
            await asyncio.sleep(2 * (i + 1))
    raise last_exc  # type: ignore[misc]


def video_url_for(video_path: str) -> str:
    """库里的相对路径转媒体访问地址。"""
    return f"/api/media/{video_path}"


async def run_task(task_id: int, message_id: int, model_alias: str | None) -> None:
    """跑完整流水线。任何未捕获异常都落到 failed 状态。"""
    row = db.get_message(message_id)
    if row is None or row.role != "assistant":
        db.update_task(task_id, status="failed", error="消息不存在或不是解答消息")
        return
    content = row.content
    out_path = ANIM_DIR / f"{content_hash(content)}.mp4"
    relative = str(out_path.relative_to(db.MEDIA_DIR))
    # 内容寻址命中：同一份解答的成片已存在，直接成功不再渲染
    if out_path.exists():
        db.update_task(task_id, status="success", video_path=relative)
        return
    last_error = ""
    last_code = ""
    try:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            db.update_task(task_id, status="rendering", attempt=attempt)
            if attempt == 1:
                code = await _generate_with_retry(
                    lambda: generate_anim_script(content, model_alias), task_id, attempt
                )
            else:
                code = await _generate_with_retry(
                    lambda: revise_anim_script(content, last_code, last_error, model_alias),
                    task_id,
                    attempt,
                )
            last_code = code
            # 违禁检查在渲染前：Tex 系代码渲染必然失败，直接给出
            # 可执行的修复信号，省一次最长 4 分钟的无效渲染
            if find_forbidden_tex(code):
                last_error = _TEX_HINT
                continue
            try:
                await render(code, out_path)
                db.update_task(task_id, status="success", video_path=relative)
                return
            except RenderError as exc:
                last_error = str(exc)
        db.update_task(task_id, status="failed", error=last_error or "多次尝试均渲染失败")
    except Exception as exc:  # noqa: BLE001 兜底落状态，不让任务无声消失
        db.update_task(task_id, status="failed", error=str(exc)[:500])
