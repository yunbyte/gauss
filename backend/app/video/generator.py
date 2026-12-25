"""分镜生成：题目或解答文本转分镜 JSON。

非流式调用（脚本一次成型）。失败分两层：网络类失败在单次请求上
重试；输出不合结构时把违规清单整体回传模型修复，至多 REPAIR_ROUNDS
轮。全部轮次用尽仍不合法才向上抛错，由任务层决定降级策略。
"""

from __future__ import annotations

import asyncio

from app.agent.prompts import STORYBOARD_SYSTEM_PROMPT
from app.llm.client import get_client, route_options
from app.llm.responses import complete_text
from app.video.storyboard import StoryboardError, extract_json, validate_storyboard

# 单次请求超时与网络类重试次数（与口播稿改写同口径）
CALL_TIMEOUT_SECONDS = 120
CALL_RETRIES = 3
# 结构校验失败的回炉轮数上限
REPAIR_ROUNDS = 3

_REPAIR_INSTRUCTION = """\
你上一版分镜 JSON 未通过结构校验。请逐条修复下列问题，重新输出
完整的分镜 JSON（是完整脚本，不是只输出改动部分），输出要求与之前
一致：只含一个 JSON 对象，不带解释与代码块。

特别重申三条：全文禁止 LaTeX 记号（板书用 x²、√2、≤ 这类 Unicode
符号，旁白用中文读法）；board.lines 是该段结束时画面的完整内容，
未变化的行也要原样重复；若问题涉及旁白总字数，每段旁白压缩到
45 字以内（全片 ≤260 字，留出余量），可合并或删除次要段。

原题目/解答内容：

{content}

上一版输出：

{previous}

校验发现的问题：

{errors}
"""


async def _complete(messages: list[dict], model_alias: str | None) -> str:
    """按别名跑一次非流式生成，网络类失败带间隔重试。"""
    client, model = get_client(model_alias)
    style, extra_params = route_options(model_alias)
    last_error: Exception | None = None
    for attempt in range(CALL_RETRIES):
        try:
            if style == "responses":
                call = complete_text(client, model, messages, extra_params)
            else:
                call = client.chat.completions.create(model=model, messages=messages)
            response = await asyncio.wait_for(call, timeout=CALL_TIMEOUT_SECONDS + 10)
            return response if isinstance(response, str) else (response.choices[0].message.content or "")
        except Exception as exc:  # noqa: BLE001 网络类失败重试
            last_error = exc
            await asyncio.sleep(2 * (attempt + 1))
    raise last_error  # type: ignore[misc]


async def generate_storyboard(content: str, model_alias: str | None = None) -> dict:
    """题目或解答文本转合法分镜 JSON，校验不过自动回炉修复。

    解答里的 gauss-figure 块在进入分镜前剥掉：分镜的图形由自己的
    figure 体系描述，图文两套数据不混用。
    """
    from app.agent.figures import strip_blocks

    content = strip_blocks(content)
    user = content
    last_error = ""
    for round_no in range(1, REPAIR_ROUNDS + 1):
        raw = await _complete(
            [
                {"role": "system", "content": STORYBOARD_SYSTEM_PROMPT},
                {"role": "user", "content": user},
            ],
            model_alias,
        )
        try:
            return validate_storyboard(extract_json(raw))
        except StoryboardError as exc:
            last_error = str(exc)
            print(f"[video] 分镜第 {round_no} 轮校验未通过，回炉修复", flush=True)
            # 围栏与解释文字会挤占修复提示词，只回传尾段
            user = _REPAIR_INSTRUCTION.format(content=content, previous=raw[-2000:], errors=last_error)
    raise StoryboardError(f"分镜连续 {REPAIR_ROUNDS} 轮未通过校验，最后一轮问题：\n{last_error}")
