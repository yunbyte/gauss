"""模型客户端。

所有提供商都经 OpenAI 兼容接口访问，切换模型只改配置，不改代码。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from openai import AsyncOpenAI

from app.config import settings


def get_client(alias: str | None = None) -> tuple[AsyncOpenAI, str]:
    """按模型别名返回 (客户端, 真实模型名)。"""
    provider, model = settings.resolve(alias)
    client = AsyncOpenAI(base_url=provider.base_url, api_key=provider.api_key)
    return client, model


async def stream_chat(client: AsyncOpenAI, model: str, messages: list) -> AsyncIterator[str]:
    """流式对话，逐段产出正文增量。"""
    stream = await client.chat.completions.create(model=model, messages=messages, stream=True)
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content

