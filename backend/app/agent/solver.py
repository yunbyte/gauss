"""解题编排：OCR、双通道消息组装与模型流式调用，产出 SSE 事件序列。"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator

from app.agent.prompts import SOLVE_SYSTEM_PROMPT
from app.llm.client import get_client, stream_chat
from app.ocr.engine import recognize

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
    """组装用户消息。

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
    return [
        {"type": "text", "text": "\n\n".join(text_blocks)},
        {"type": "image_url", "image_url": {"url": image_data_url}},
        {"type": "text", "text": _IMAGE_TAIL},
    ]


def _event(name: str, **data) -> dict:
    return {"event": name, "data": data}


async def solve_stream(
    question: str, image_bytes: bytes | None, model_alias: str | None
) -> AsyncIterator[dict]:
    """完整解题流程，产出事件字典序列。

    阶段依次为图片 OCR（如有）与模型流式求解，最后 done；
    任何一步失败统一产出 error 事件。
    """
    ocr_markdown = None
    image_data_url = None
    model = ""
    try:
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
        messages = [
            {"role": "system", "content": SOLVE_SYSTEM_PROMPT},
            {"role": "user", "content": build_user_content(question, ocr_markdown, image_data_url)},
        ]
        client, model = get_client(model_alias)
        yield _event("stage", stage="solve", status="running", label="模型求解中", model=model)
        async for delta in stream_chat(client, model, messages):
            yield _event("delta", text=delta)
    except Exception as exc:  # noqa: BLE001 统一转成 error 事件，前端可展示
        yield _event("error", message=str(exc))
        return
    yield _event("done", model=model)
