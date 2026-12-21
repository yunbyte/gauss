"""模型客户端。

所有提供商都经 OpenAI 兼容接口访问，切换模型只改配置，不改代码。
流式与工具调用的增量聚合在 agent.loop 内部完成，这里只负责按
配置构造客户端。
"""

from __future__ import annotations

from openai import AsyncOpenAI

from app.config import settings


def get_client(alias: str | None = None) -> tuple[AsyncOpenAI, str]:
    """按模型别名返回 (客户端, 真实模型名)。"""
    provider, model = settings.resolve(alias)
    client = AsyncOpenAI(base_url=provider.base_url, api_key=provider.api_key)
    return client, model
