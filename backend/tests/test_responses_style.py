"""Responses 接口风格测试：格式互转、智能体循环分支与路由解析。"""

import asyncio
from pathlib import Path
from types import SimpleNamespace

from app.agent.loop import agent_events
from app.config import Settings
from app.llm.responses import complete_text, to_input


def delta_event(text: str):
    return SimpleNamespace(type="response.output_text.delta", delta=text)


async def collect(events):
    return [ev async for ev in events]


def call_item_event(call_id: str, name: str, arguments: str):
    item = SimpleNamespace(type="function_call", call_id=call_id, name=name, arguments=arguments)
    return SimpleNamespace(type="response.output_item.done", item=item)


class FakeResponsesClient:
    """按脚本逐轮返回 responses 风格事件，记录每次调用的完整入参。"""

    def __init__(self, script):
        self.script = [list(round_events) for round_events in script]
        self.calls: list[dict] = []

    @property
    def responses(self):
        return self

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        events = self.script.pop(0)

        async def gen():
            for event in events:
                yield event

        return gen()


def test_to_input_converts_messages_and_tools():
    messages = [
        {"role": "system", "content": "系统提示"},
        {"role": "user", "content": "纯文字题"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "看图"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,xx"}},
            ],
        },
        {
            "role": "assistant",
            "content": "先计算",
            "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "calculator", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "4"},
    ]
    tools = [
        {
            "type": "function",
            "function": {"name": "calculator", "description": "计算", "parameters": {}},
        }
    ]
    input_items, tools_out = to_input(messages, tools)
    assert input_items[0] == {"role": "system", "content": "系统提示"}
    image_item = input_items[2]
    assert image_item["content"][0] == {"type": "input_text", "text": "看图"}
    assert image_item["content"][1] == {"type": "input_image", "image_url": "data:image/png;base64,xx"}
    # 助手文本与工具调用拆成两条，顺序保持，call_id 与工具结果配对
    assert input_items[3] == {"role": "assistant", "content": "先计算"}
    assert input_items[4]["type"] == "function_call"
    assert input_items[4]["call_id"] == "call_1"
    assert input_items[5] == {"type": "function_call_output", "call_id": "call_1", "output": "4"}
    # 工具声明：name/parameters 提到顶层
    assert tools_out == [
        {"type": "function", "name": "calculator", "description": "计算", "parameters": {}}
    ]


def test_agent_loop_responses_style_round_trip():
    """一轮工具调用加一轮收尾：事件序列、消息回写与输入转换全链路。"""
    script = [
        [delta_event("先计算。"), call_item_event("call_9", "calculator", '{"expression": "2+2"}')],
        [delta_event("## 答案\n4")],
    ]
    client = FakeResponsesClient(script)
    messages = [{"role": "user", "content": "2+2"}]
    events = asyncio.run(collect(agent_events(client, "m", messages, style="responses")))
    names = [ev["event"] for ev in events]
    assert names == ["delta", "tool", "delta"]
    assert events[1]["data"]["label"] == "计算器"
    # 第一轮：工具声明已摊平，name 在顶层
    first = client.calls[0]
    assert first["tools"][0]["name"] == "calculator"
    # 第二轮输入：助手文本、function_call 与 function_call_output 按 call_id 配对
    second_input = client.calls[1]["input"]
    types = [item.get("role") or item["type"] for item in second_input]
    assert types == ["user", "assistant", "function_call", "function_call_output"]
    assert second_input[3]["call_id"] == "call_9"
    assert "4" in second_input[3]["output"]
    assert second_input[2]["arguments"] == '{"expression": "2+2"}'


def test_agent_loop_responses_plain_answer_ends_loop():
    client = FakeResponsesClient([[delta_event("直接回答")]])
    messages = [{"role": "user", "content": "1+1"}]
    events = asyncio.run(collect(agent_events(client, "m", messages, style="responses")))
    assert [ev["event"] for ev in events] == ["delta"]
    # 无工具调用时不追加消息，也不再发起第二轮
    assert len(client.calls) == 1
    assert len(messages) == 1


def test_complete_text_returns_output_text():
    class Client:
        @property
        def responses(self):
            return self

        async def create(self, **kwargs):
            assert kwargs["input"] == [{"role": "user", "content": "你好"}]
            return SimpleNamespace(output_text="你好呀")

    assert asyncio.run(complete_text(Client(), "m", [{"role": "user", "content": "你好"}])) == "你好呀"


def test_settings_route(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text(
        'default_model = "a"\n'
        "\n"
        "[models.a]\n"
        'provider = "p1"\n'
        'model = "m1"\n'
        "\n"
        "[models.b]\n"
        'provider = "p2"\n'
        'model = "m2"\n'
        'api_style = "responses"\n'
        'params = { reasoning_effort = "none" }\n'
        "\n"
        "[models.c]\n"
        'provider = "p2"\n'
        'model = "m3"\n'
        "\n"
        "[providers.p1]\n"
        'base_url = "https://x"\n'
        "\n"
        "[providers.p2]\n"
        'base_url = "https://y"\n'
        'api_style = "responses"\n',
        encoding="utf-8",
    )
    settings = Settings(config, tmp_path / "missing-secrets.json")
    assert settings.route("a") == ("chat", {})
    assert settings.route("b") == ("responses", {"reasoning_effort": "none"})
    # 模型条目未写 api_style 时随提供商
    assert settings.route("c") == ("responses", {})
    # 未知别名兜底为 chat 空参数
    assert settings.route("nope") == ("chat", {})
