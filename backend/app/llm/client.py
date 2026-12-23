"""模型客户端。

所有提供商都经 OpenAI 兼容接口访问，切换模型只改配置，不改代码。
接口风格有 chat 与 responses 两种（见 config.py 的说明），取客户端
用 get_client，取风格与附加参数用 route_options，两者都按别名解析。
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


def route_options(alias: str | None = None) -> tuple[str, dict]:
    """按模型别名返回 (接口风格, 附加请求参数)。"""
    return settings.route(alias)
