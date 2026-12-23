"""解题智能体主循环：流式输出、工具调用与答案自检。

循环每一轮流式调用模型：正文增量即时产出（打字机数据源）；
模型发起工具调用时执行 SymPy 工具，把结果回传后进入下一轮。
系统提示词要求方程的解写入答案前必须回代验算，验算不成立即
自检拦截，模型修正后重验，重试上限见 MAX_VERIFY_FAILURES，
超过上限后摘除工具强制模型收尾，避免无限循环。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from app.agent.tool_schema import (
    MAX_TOOL_ROUNDS,
    MAX_VERIFY_FAILURES,
    TOOLS,
    TOOL_LABELS,
    execute_tool,
)
from app.llm.responses import stream_round


async def agent_events(
    client, model: str, messages: list, style: str = "chat", params: dict | None = None
) -> AsyncIterator[dict]:
    """跑完整智能体循环，产出与 solve_stream 同形的事件字典。

    正文经 delta 事件透出；工具调用经 tool 事件透出（含中文标签
    与结果摘要）。循环结束是正常返回；全部失败路径由调用方的
    异常处理兜底转成 error 事件。style 决定每轮流式调用的接口
    风格，responses 风格的格式转换在 app.llm.responses 内完成，
    循环内部维护的消息列表始终是 chat 格式。
    """
    verify_failures = 0
    for round_index in range(MAX_TOOL_ROUNDS + 1):
        # 超出轮次上限或验算失败超限时摘除工具，强制模型收尾
        tools = None
        if round_index < MAX_TOOL_ROUNDS and verify_failures < MAX_VERIFY_FAILURES:
            tools = TOOLS
        content = ""
        calls: dict[int, dict] = {}
        if style == "responses":
            calls_list: list[dict] = []
            async for event in stream_round(client, model, messages, tools, params):
                if event["type"] == "delta":
                    content += event["text"]
                    yield {"event": "delta", "data": {"text": event["text"]}}
                elif event["type"] == "calls":
                    calls_list = event["calls"]
            calls = {
                index: {"id": call["id"], "name": call["name"], "args": call["arguments"]}
                for index, call in enumerate(calls_list)
            }
            if not calls:
                return
        else:
            stream = await client.chat.completions.create(
                model=model, messages=messages, stream=True, tools=tools, **(params or {})
            )
            finish_reason = None
            async for chunk in stream:
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta
                if delta.content:
                    content += delta.content
                    yield {"event": "delta", "data": {"text": delta.content}}
                for fragment in getattr(delta, "tool_calls", None) or []:
                    slot = calls.setdefault(fragment.index, {"id": "", "name": "", "args": ""})
                    if fragment.id:
                        slot["id"] = fragment.id
                    if fragment.function and fragment.function.name:
                        slot["name"] = fragment.function.name
                    if fragment.function and fragment.function.arguments:
                        slot["args"] += fragment.function.arguments
                if choice.finish_reason:
                    finish_reason = choice.finish_reason
            if finish_reason != "tool_calls" or not calls:
                return
        messages.append(
            {
                "role": "assistant",
                "content": content or None,
                "tool_calls": [
                    {
                        "id": slot["id"],
                        "type": "function",
                        "function": {"name": slot["name"], "arguments": slot["args"]},
                    }
                    for slot in calls.values()
                ],
            }
        )
        for slot in calls.values():
            result = await execute_tool(slot["name"], slot["args"])
            if slot["name"] == "verify_substitution" and result["ok"] and "不成立" in result["output"]:
                verify_failures += 1
            messages.append({"role": "tool", "tool_call_id": slot["id"], "content": result["output"]})
            yield {
                "event": "tool",
                "data": {
                    "name": slot["name"],
                    "label": TOOL_LABELS.get(slot["name"], slot["name"]),
                    "summary": result["summary"],
                },
            }
