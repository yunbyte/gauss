"""解题编排：OCR、双通道消息组装、历史注入与持久化，产出 SSE 事件序列。

带会话的正式链路：注入最近历史（含限量的历史图片）→ 持久化用户
消息 → 智能体循环求解 → 持久化最终解答。无会话的调试链路只求解
不落库。
"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator
from datetime import datetime, timezone

from app.agent.loop import agent_events
from app.agent.prompts import SOLVE_SYSTEM_PROMPT
from app.llm.client import get_client
from app.ocr.engine import recognize
from app.store import db

# 历史注入的限量：最近消息条数与历史图片张数
HISTORY_LIMIT = 10
IMAGE_HISTORY_LIMIT = 3

# 带图消息的收尾指令：锚定任务，并重申双通道取舍规则
_IMAGE_TAIL = "请看上面的原图解答题目：文字与公式以 OCR 文本为准，图形的形状与位置关系以原图为准。"


def _mime_of(data: bytes) -> str:
    """按魔数判断图片类型。前端压缩后是 JPEG，直接上传的样例图多为 PNG。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    return "image/jpeg"


def build_user_content(
    question: str, ocr_markdown: str | None, image_data_url: str | None
) -> list[dict] | str:
    """组装当前轮的用户消息。

    双通道约定：OCR 文本作为抄写准确的题目条件，原图提供几何信息，
    两者一同发给多模态模型。纯文字题目返回字符串，带图返回分段列表。
    """
    text_blocks: list[str] = []
    if ocr_markdown:
        text_blocks.append(f"题目图片的 OCR 识别文本如下，数字与公式以此为准：\n\n{ocr_markdown}")
    if question:
        text_blocks.append(("补充要求" if ocr_markdown else "题目") + f"：\n\n{question}")
    if not text_blocks:
        raise ValueError("题目内容为空：既没有图片也没有文字")
    if not image_data_url:
        return "\n\n".join(text_blocks)
    parts = []
    joined = "\n\n".join(text_blocks)
    if joined:
        parts.append({"type": "text", "text": joined})
    parts.append({"type": "image_url", "image_url": {"url": image_data_url}})
    parts.append({"type": "text", "text": _IMAGE_TAIL})
    return parts


def build_history_messages(rows: list[db.MessageRow]) -> list[dict]:
    """历史消息转上下文。图片只带最近 IMAGE_HISTORY_LIMIT 张。"""
    messages: list[dict] = []
    image_budget = IMAGE_HISTORY_LIMIT
    for row in rows[-HISTORY_LIMIT:]:
        if row.role == "assistant":
            if row.content:
                messages.append({"role": "assistant", "content": row.content})
            continue
        image_part = None
        if row.image_path and image_budget > 0:
            path = db.resolve_media(row.image_path)
            if path:
                mime = "image/png" if path.suffix == ".png" else "image/jpeg"
                data_url = "data:%s;base64,%s" % (mime, base64.b64encode(path.read_bytes()).decode("ascii"))
                image_part = {"type": "image_url", "image_url": {"url": data_url}}
                image_budget -= 1
        if image_part:
            parts = ([{"type": "text", "text": row.content}] if row.content else []) + [image_part]
            messages.append({"role": "user", "content": parts})
        elif row.content:
            messages.append({"role": "user", "content": row.content})
    return messages


def _event(name: str, **data) -> dict:
    return {"event": name, "data": data}


async def solve_stream(
    question: str,
    image_bytes: bytes | None,
    model_alias: str | None,
    session_id: str | None = None,
) -> AsyncIterator[dict]:
    """完整解题流程，产出事件字典序列。

    阶段依次为图片 OCR（如有）与智能体循环求解；done 携带会话与
    消息 ID（无会话时为空）；任何一步失败统一产出 error 事件。
    """
    ocr_markdown = None
    image_data_url = None
    model = ""
    answer_id = None
    try:
        history: list[db.MessageRow] = []
        if session_id:
            history = db.get_messages(session_id)
            # 首条消息定为会话标题：取文字前 24 字，纯图片题用时间命名
            if not history:
                title = question.strip()[:24] if question.strip() else (
                    "图片题 " + datetime.now(timezone.utc).strftime("%m-%d %H:%M")
                )
                db.rename_session(session_id, title)
            image_path = ""
            if image_bytes:
                suffix = ".png" if _mime_of(image_bytes) == "image/png" else ".jpg"
                image_path = db.save_image(session_id, image_bytes, suffix)
            db.add_message(session_id, "user", question, image_path)
        if image_bytes:
            yield _event("stage", stage="ocr", status="running", label="图片识别中")
            ocr_markdown = await recognize(image_bytes)
            yield _event(
                "stage", stage="ocr", status="done", label="图片识别完成", markdown=ocr_markdown
            )
            image_data_url = "data:%s;base64,%s" % (
                _mime_of(image_bytes),
                base64.b64encode(image_bytes).decode("ascii"),
            )
        messages = [{"role": "system", "content": SOLVE_SYSTEM_PROMPT}]
        messages.extend(build_history_messages(history))
        messages.append(
            {"role": "user", "content": build_user_content(question, ocr_markdown, image_data_url)}
        )
        client, model = get_client(model_alias)
        yield _event("stage", stage="solve", status="running", label="模型求解中", model=model)
        # 智能体循环：正文累积为最终解答，工具轮次之间的过渡正文不算数
        buffer = ""
        async for ev in agent_events(client, model, messages):
            if ev["event"] == "tool":
                buffer = ""
            elif ev["event"] == "delta":
                buffer += ev["data"]["text"]
            yield ev
        if session_id:
            answer_id = db.add_message(session_id, "assistant", buffer, model=model)
    except Exception as exc:  # noqa: BLE001 统一转成 error 事件，前端可展示
        yield _event("error", message=str(exc))
        return
    yield _event("done", session_id=session_id, message_id=answer_id, model=model)
