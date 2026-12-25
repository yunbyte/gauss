"""解题编排：OCR、双通道消息组装、历史注入、题库复用与持久化，产出 SSE 事件序列。

带会话的正式链路：题库三段式（精确命中重放 → 相似解法注入 few-shot →
实时生成并回写）→ 知识库参考资料注入 → 持久化最终解答。无会话的调试链路同样享受缓存，
但不落会话消息。追问轮次依赖会话上下文，不参与复用。
"""

from __future__ import annotations

import base64
import hashlib
import os
from collections.abc import AsyncIterator
from datetime import datetime

from app.agent.loop import agent_events
from app.agent import figures
from app.agent.prompts import SOLVE_SYSTEM_PROMPT
from app.llm.client import get_client, model_name, route_options
from app.kb import service
from app.ocr.engine import recognize
from app.store import db
from app.store.similarity import question_key

# 历史注入的限量：最近消息条数与历史图片张数
HISTORY_LIMIT = 10
IMAGE_HISTORY_LIMIT = 3

# 题库相似度阈值：达到 FULL 视为同题整包复用，FEWSHOT 以上注入参考解法
SIM_FULL_REUSE = 0.92
SIM_FEWSHOT = 0.75
# 重放缓存解答时每次 delta 的字符数
REPLAY_CHUNK_SIZE = 120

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


def _replay_chunks(text: str, size: int = REPLAY_CHUNK_SIZE):
    """把缓存解答切成 delta 片段，前端照常按打字机渲染。"""
    for start in range(0, len(text), size):
        yield text[start : start + size]


def _reuse_enabled() -> bool:
    return os.environ.get("GAUSS_REUSE", "1") != "0"


def _kb_enabled() -> bool:
    return os.environ.get("GAUSS_KB", "1") != "0"


async def solve_stream(
    question: str,
    image_bytes: bytes | None,
    model_alias: str | None,
    session_id: str | None = None,
) -> AsyncIterator[dict]:
    """完整解题流程，产出事件字典序列。

    阶段依次为图片 OCR（如有）与智能体循环求解；done 携带会话与
    消息 ID 及 reused 标记；任何一步失败统一产出 error 事件。
    """
    ocr_markdown = None
    image_data_url = None
    model = ""
    answer_id = None
    try:
        history: list[db.MessageRow] = []
        if session_id:
            history = db.get_messages(session_id)
            # 首条消息定为会话标题：取文字前 24 字，纯图片题用本地时间命名
            if not history:
                title = question.strip()[:24] if question.strip() else (
                    "图片题 " + datetime.now().astimezone().strftime("%m-%d %H:%M")
                )
                db.rename_session(session_id, title)
            image_path = ""
            if image_bytes:
                suffix = ".png" if _mime_of(image_bytes) == "image/png" else ".jpg"
                image_path = db.save_image(session_id, image_bytes, suffix)
            db.add_message(session_id, "user", question, image_path)

        # 题库复用只在会话首轮参与：追问的答案依赖上下文，缓存会张冠李戴
        first_turn = not history
        reuse = _reuse_enabled() and first_turn
        # 题库条目按模型分开存取，换模型提问拿到的是该模型自己的解答
        model = model_name(model_alias)
        image_hash = None
        if reuse:
            image_hash = hashlib.sha256(image_bytes).hexdigest() if image_bytes else ""
            cached = db.get_solution(question_key(question, image_hash, model))
            if cached:
                yield _event("stage", stage="solve", status="running", label="题库命中，直接返回")
                for chunk in _replay_chunks(cached["answer"]):
                    yield _event("delta", text=chunk)
                if session_id:
                    answer_id = db.add_message(
                        session_id, "assistant", cached["answer"], model=cached["model"]
                    )
                yield _event(
                    "done",
                    session_id=session_id,
                    message_id=answer_id,
                    model=cached["model"],
                    reused=True,
                    kb_used=False,
                )
                return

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
        # 相似层：中等相似的历史解法作 few-shot 参考（只提质量，不省生成）
        search_text = question if not ocr_markdown else f"{question}\n{ocr_markdown}"
        if reuse:
            reference = db.find_similar_solution(search_text, SIM_FEWSHOT, SIM_FULL_REUSE)
            if reference:
                messages.insert(
                    1,
                    {
                        "role": "system",
                        "content": (
                            "题库中有一道相似题目的历史解法，仅供参照格式与思路；"
                            "两题未必相同，数字与条件一律以当前题目为准：\n\n"
                            f"【相似题目】{reference['question'][:400]}\n\n"
                            f"【历史解法】{reference['answer'][:1200]}"
                        ),
                    },
                )
        # 知识库检索：与复用无关，每轮解题都尝试注入参考资料
        kb_used = False
        kb_refs: list[dict] = []
        if _kb_enabled():
            try:
                hits, analysis = await service.retrieve_with_analysis(question, ocr_markdown)
            except Exception:  # noqa: BLE001 检索失败不阻断解题
                hits, analysis = [], None
            blocks = []
            if analysis:
                # 同题解析放第一条：参照思路，数字与条件以当前题目为准
                blocks.append(
                    "【参考资料1·同题解析】知识库中同题或相近题目的解答，"
                    "只参照思路与格式，数字与条件一律以当前题目为准：\n\n"
                    f"{analysis['text']}"
                )
                kb_refs.append(
                    {
                        "document": analysis["document"],
                        "locator": analysis["locator"],
                        "kind": analysis["kind"],
                    }
                )
            for index, item in enumerate(hits, len(blocks) + 1):
                blocks.append(f"【参考资料{index}】{item['text'][:800]}")
                locator = item.get("title") or ""
                if item.get("q_from") is not None:
                    high = item.get("q_to") or item["q_from"]
                    locator = (
                        f"第 {item['q_from']} 题"
                        if item["q_from"] == high
                        else f"第 {item['q_from']}-{high} 题"
                    )
                kb_refs.append(
                    {"document": item["filename"], "locator": locator, "kind": item["kind"]}
                )
            if blocks:
                kb_used = True
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            "以下是知识库中检索到的参考资料，仅供引用；资料与题目无关的"
                            "部分直接忽略，数字与条件一律以当前题目为准：\n\n"
                            + "\n\n".join(blocks)
                        ),
                    }
                )
        messages.append(
            {"role": "user", "content": build_user_content(question, ocr_markdown, image_data_url)}
        )
        client, _ = get_client(model_alias)
        style, extra_params = route_options(model_alias)
        yield _event("stage", stage="solve", status="running", label="模型求解中", model=model)
        # 智能体循环：正文累积为最终解答，工具轮次之间的过渡正文不算数；
        # full_text 全程累积——模型在工具后只补写一小段而非重写全文时，
        # 用它兜底，避免前面的求解过程被截断丢失
        buffer = ""
        full_text = ""
        async for ev in agent_events(client, model, messages, style=style, params=extra_params):
            if ev["event"] == "tool":
                buffer = ""
            elif ev["event"] == "delta":
                buffer += ev["data"]["text"]
                full_text += ev["data"]["text"]
            yield ev
        # 图形块核对（宁缺毋滥）：合法块补采样点入库，不合法块整体删除；
        # 流式期间已按原始文本展示，落库的是清洗后的内容，完成同步后前端
        # 据此渲染。核对自身异常不拦解答，保留原文
        try:
            cleaned = figures.clean_answer(buffer)[0]
            if "## 思路" not in cleaned and "## 思路" in figures.clean_answer(full_text)[0]:
                # 最后一段只是补充（如工具后换一种解法再讲一遍）：回退到
                # 完整累积文本，两种解法都保留
                cleaned = figures.clean_answer(full_text)[0]
            buffer = cleaned
        except Exception:  # noqa: BLE001 图形清洗失败不拦解答
            pass
        if session_id:
            answer_id = db.add_message(session_id, "assistant", buffer, model=model)
        if reuse and buffer:
            db.put_solution(
                question_key(question, image_hash or "", model), search_text, buffer, model
            )
    except Exception as exc:  # noqa: BLE001 统一转成 error 事件，前端可展示
        yield _event("error", message=str(exc))
        return
    yield _event(
        "done",
        session_id=session_id,
        message_id=answer_id,
        model=model,
        reused=False,
        kb_used=kb_used,
        kb_refs=kb_refs,
    )
