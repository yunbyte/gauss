"""Responses 接口适配层。

gauss 内部统一使用 chat 补全的消息格式（system/user/assistant/tool，
工具为 tool_calls 与 tool 应答）。接口风格为 responses 的模型不经
这条格式：这里把内部消息整体转换为 responses 的输入条目，流式事件
再归一成与 chat 路径相同的产出，智能体循环与各调用点因此只做一次
分支。每轮调用都做全量转换、不带响应端的状态，无状态且实现简单。

工具的声明格式两边也不同：chat 是 {type, function:{name,...}}，
responses 把 name/parameters 提到顶层，转换在这里一并处理。
"""

from __future__ import annotations

from collections.abc import AsyncIterator


def _convert_parts(content: list) -> list[dict]:
    """带图消息的内容分段：chat 的 text/image_url 段转 responses 段。"""
    parts: list[dict] = []
    for part in content:
        if part.get("type") == "image_url":
            parts.append({"type": "input_image", "image_url": part["image_url"]["url"]})
        else:
            parts.append({"type": "input_text", "text": part.get("text", "")})
    return parts


def to_input(messages: list[dict], tools: list[dict] | None = None) -> tuple[list, list | None]:
    """chat 消息列表与工具声明转 responses 的 input 条目与工具声明。

    转换保持原有顺序：助手消息里的工具调用产出 function_call 条目，
    后续 tool 消息产出同名 call_id 的 function_call_output 条目，
    服务端靠 call_id 把调用与结果配对。
    """
    input_items: list[dict] = []
    for message in messages:
        role = message["role"]
        content = message.get("content")
        if role == "tool":
            input_items.append(
                {
                    "type": "function_call_output",
                    "call_id": message["tool_call_id"],
                    "output": content or "",
                }
            )
            continue
        if role == "assistant" and message.get("tool_calls"):
            if content:
                input_items.append({"role": "assistant", "content": content})
            for call in message["tool_calls"]:
                function = call["function"]
                input_items.append(
                    {
                        "type": "function_call",
                        "call_id": call["id"],
                        "name": function["name"],
                        "arguments": function["arguments"],
                    }
                )
            continue
        if isinstance(content, str):
            input_items.append({"role": role, "content": content})
        else:
            input_items.append({"role": role, "content": _convert_parts(content or [])})

    tools_out: list[dict] | None = None
    if tools:
        tools_out = []
        for tool in tools:
            function = tool.get("function")
            if function:
                tools_out.append({"type": "function", **function})
            else:
                tools_out.append(tool)
    return input_items, tools_out


async def stream_round(
    client, model: str, messages: list[dict], tools: list[dict] | None, params: dict | None = None
) -> AsyncIterator[dict]:
    """跑一轮 responses 风格的流式调用，产出归一事件。

    事件两种：{"type": "delta", "text": 增量} 供打字机透出；
    流结束时 {"type": "calls", "calls": [{id, name, arguments}]}。
    工具调用取 output_item.done 的完整条目，不做参数增量聚合。
    """
    input_items, tools_out = to_input(messages, tools)
    kwargs: dict = {"model": model, "input": input_items, "stream": True}
    if tools_out:
        kwargs["tools"] = tools_out
    kwargs.update(params or {})
    stream = await client.responses.create(**kwargs)
    calls: list[dict] = []
    async for event in stream:
        event_type = getattr(event, "type", "")
        if event_type == "response.output_text.delta":
            yield {"type": "delta", "text": event.delta}
        elif event_type == "response.output_item.done":
            item = event.item
            if getattr(item, "type", "") == "function_call":
                calls.append(
                    {
                        "id": item.call_id,
                        "name": item.name,
                        "arguments": item.arguments,
                    }
                )
    yield {"type": "calls", "calls": calls}


async def complete_text(
    client, model: str, messages: list[dict], params: dict | None = None
) -> str:
    """responses 风格的非流式调用，返回正文文本。"""
    input_items, _ = to_input(messages, None)
    kwargs: dict = {"model": model, "input": input_items}
    kwargs.update(params or {})
    response = await client.responses.create(**kwargs)
    return response.output_text or ""
