"""智能体主循环测试：用脚本化的假客户端覆盖纯文本、工具调用与验算熔断。"""

import asyncio
from types import SimpleNamespace

from app.agent.loop import agent_events
from app.agent.tool_schema import MAX_VERIFY_FAILURES, TOOLS


def content_chunk(text: str, finish: str | None = None):
    delta = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish)])


def tool_call_chunk(name: str, args: str, call_id: str = "call_1"):
    fragment = SimpleNamespace(index=0, id=call_id, function=SimpleNamespace(name=name, arguments=args))
    delta = SimpleNamespace(content=None, tool_calls=[fragment])
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)])


def finish_chunk(reason: str):
    delta = SimpleNamespace(content=None, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=reason)])


class FakeClient:
    """按脚本逐轮流式返回，记录每次调用看到的 tools 与最终消息。"""

    def __init__(self, script):
        self.script = [list(round_chunks) for round_chunks in script]
        self.seen_tools = []
        self.last_messages = None

    @property
    def chat(self):
        return SimpleNamespace(completions=self)

    async def create(self, model, messages, stream=True, tools=None):
        assert stream is True
        self.seen_tools.append(tools)
        self.last_messages = messages
        chunks = self.script.pop(0)
        has_calls = any(c.choices[0].delta.tool_calls for c in chunks)
        chunks.append(finish_chunk("tool_calls" if has_calls else "stop"))

        async def gen():
            for chunk in chunks:
                yield chunk

        return gen()


async def collect(events):
    return [ev async for ev in events]


def test_plain_content_without_tools():
    client = FakeClient([[content_chunk("答案：4")]])
    messages = [{"role": "user", "content": "2+2"}]
    events = asyncio.run(collect(agent_events(client, "m", messages)))
    names = [ev["event"] for ev in events]
    assert names == ["delta"]
    assert events[0]["data"]["text"] == "答案：4"
    # 无工具调用时不追加任何消息
    assert len(client.last_messages) == 1
    assert client.seen_tools == [TOOLS]


def test_tool_call_round_then_final_answer():
    script = [
        [tool_call_chunk("calculator", '{"expression": "2+2"}')],
        [content_chunk("## 答案\n$x=4$")],
    ]
    client = FakeClient(script)
    messages = [{"role": "user", "content": "解 2x=8 的答案保留计算"}]
    events = asyncio.run(collect(agent_events(client, "m", messages)))
    tool_events = [ev for ev in events if ev["event"] == "tool"]
    assert len(tool_events) == 1
    assert tool_events[0]["data"]["label"] == "计算器"
    assert "4" in tool_events[0]["data"]["summary"]
    # 第二轮消息里带上了助手工具调用与工具结果
    roles = [m["role"] for m in client.last_messages]
    assert roles == ["user", "assistant", "tool", "user"][: len(roles)]
    assert client.last_messages[1]["tool_calls"][0]["function"]["name"] == "calculator"
    assert "4" in client.last_messages[2]["content"]


def test_execute_tool_failure_is_readable():
    import asyncio

    from app.agent.tool_schema import execute_tool

    result = asyncio.run(execute_tool("calculator", "{不是 json"))
    assert result["ok"] is False
    assert "失败" in result["output"]
    result = asyncio.run(execute_tool("no_such_tool", "{}"))
    assert result["ok"] is False


def test_verify_failure_strip_tools():
    """验算连续失败达上限后，下一轮不再提供工具。"""
    verify_round = [tool_call_chunk("verify_substitution", '{"equation": "x+1=2", "substitutions": "x=5"}')]
    script = [verify_round.copy() for _ in range(MAX_VERIFY_FAILURES)] + [[content_chunk("收尾")]]
    client = FakeClient(script)
    events = asyncio.run(collect(agent_events(client, "m", [{"role": "user", "content": "解 x+1=2"}])))
    assert [ev["event"] for ev in events].count("tool") == MAX_VERIFY_FAILURES
    assert client.seen_tools == [TOOLS] * MAX_VERIFY_FAILURES + [None]
