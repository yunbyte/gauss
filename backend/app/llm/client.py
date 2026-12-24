"""模型客户端。

所有提供商都经 OpenAI 兼容接口访问，切换模型只改配置，不改代码。
接口风格有 chat 与 responses 两种（见 config.py 的说明），取客户端
用 get_client，取风格与附加参数用 route_options，取真实模型名用
model_name，都按别名解析。流式与工具调用的增量聚合在 agent.loop
内部完成，这里只负责按配置构造客户端。
"""

from __future__ import annotations

import httpx
from openai import AsyncOpenAI

from app.config import settings


def get_client(alias: str | None = None) -> tuple[AsyncOpenAI, str]:
    """按模型别名返回 (客户端, 真实模型名)。"""
    provider, model = settings.resolve(alias)
    # 解题与动画生成是分钟级的长生成,默认连接超时(5 秒)过短,整体放宽到
    # 600 秒;上游偶发抖动靠 SDK 层重试吸收。timeout 须同时给 httpx 客户端
    # 与 openai 客户端:后者自定义 http_client 后底层不再取用前者的 timeout,
    # 而每次请求的超时选项又来自 openai 客户端的 timeout 参数
    # 代理按提供商在 config.toml 用 use_proxy 标记,地址取 secrets.json 的
    # proxy_url;trust_env=False 不读环境变量,开发机与服务器行为一致
    http = httpx.AsyncClient(
        proxy=settings.proxy_url if provider.use_proxy else None,
        timeout=600.0,
        trust_env=False,
    )
    client = AsyncOpenAI(base_url=provider.base_url, api_key=provider.api_key,
                         http_client=http, timeout=600.0, max_retries=6)
    return client, model


def route_options(alias: str | None = None) -> tuple[str, dict]:
    """按模型别名返回 (接口风格, 附加请求参数)。"""
    return settings.route(alias)


def model_name(alias: str | None = None) -> str:
    """按模型别名返回真实模型名，不构造客户端，也不校验密钥。

    题库按键在取客户端之前就要用到模型名，命中时全程不需要密钥。
    别名未在配置中定义时原样返回，报错留给随后的 get_client。
    """
    name = alias or settings.default_model
    entry = settings.models.get(name)
    return entry.model if entry else name
