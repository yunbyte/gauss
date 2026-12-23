"""口播稿改写：把解题 Markdown 转成分好段的中文口播稿。

改写用非流式调用（文本短、一次返回）。模型按要求输出 JSON 字符串
数组；解析失败时退回按空行分段，保证改写环节不阻断语音生成。
办公代理偶发瞬断会让请求长时间挂起，这里带显式超时与重试。
"""

from __future__ import annotations

import asyncio
import json
import re

from app.agent.prompts import SPEECH_SYSTEM_PROMPT
from app.llm.client import get_client, route_options
from app.llm.responses import complete_text

# 单次请求超时与重试次数
CALL_TIMEOUT_SECONDS = 60
CALL_RETRIES = 3


def normalize_reading(text: str) -> str:
    """朗读读法的确定性兜底：分数强制转成「分母 分之 分子」。

    口播稿里残留的斜杠分数或 LaTeX 分号不依赖模型自觉，这里统一
    转换，保证 TTS 读出的顺序是「三分之十五」而不是「十五三分之」。
    """
    text = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"\2 分之 \1", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", r"\2 分之 \1", text)
    return text


def parse_segments(text: str) -> list[str]:
    """从模型输出提取口播稿分段，优先 JSON 数组，退回空行分段。"""
    stripped = re.sub(r"^\s*```(?:json)?|```\s*$", "", text.strip(), flags=re.MULTILINE).strip()
    segments: list[str] = []
    try:
        items = json.loads(stripped)
        if isinstance(items, list):
            segments = [str(item).strip() for item in items]
    except json.JSONDecodeError:
        lines = re.split(r"\n\s*\n", stripped)
        for line in lines:
            # 去掉行首列表序号与 Markdown 标记
            cleaned = re.sub(r"^[-*\d.、#\s]+", "", line.strip())
            if cleaned:
                segments.append(cleaned)
    return [normalize_reading(item) for item in segments if item]


async def rewrite_speech(content: str, model_alias: str | None = None) -> list[str]:
    """解题 Markdown 转口播稿分段列表。"""
    client, model = get_client(model_alias)
    style, extra_params = route_options(model_alias)
    messages = [
        {"role": "system", "content": SPEECH_SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]
    last_error: Exception | None = None
    for attempt in range(CALL_RETRIES):
        try:
            if style == "responses":
                call = complete_text(client, model, messages, extra_params)
            else:
                call = client.chat.completions.create(
                    model=model,
                    messages=messages,
                    timeout=CALL_TIMEOUT_SECONDS,
                )
            response = await asyncio.wait_for(
                call,
                timeout=CALL_TIMEOUT_SECONDS + 10,
            )
            raw = response if isinstance(response, str) else (response.choices[0].message.content or "")
            segments = parse_segments(raw)
            if not segments:
                raise ValueError("口播稿改写结果为空")
            return segments
        except Exception as exc:  # noqa: BLE001 网络类失败重试
            last_error = exc
            await asyncio.sleep(2 * (attempt + 1))
    raise ValueError(f"口播稿改写失败（已重试 {CALL_RETRIES} 次）：{last_error}")
