"""模型连通性检查。

在 backend/ 目录下执行：

    uv run python -m scripts.llm_ping              # 列出各提供商密钥状态
    uv run python -m scripts.llm_ping -c 别名      # 向指定模型发一条测试消息
    uv run python -m scripts.llm_ping -c 别名 你好 # 自定义测试消息
"""

from __future__ import annotations

import argparse
import asyncio

from app.config import settings
from app.llm.client import get_client, route_options
from app.llm.responses import complete_text


def main() -> None:
    parser = argparse.ArgumentParser(description="模型连通性检查")
    parser.add_argument("-c", "--chat", metavar="别名", help="向指定模型别名发一条测试消息")
    parser.add_argument("message", nargs="?", default="请只回复四个字：连通正常", help="测试消息内容")
    args = parser.parse_args()

    if not args.chat:
        print(f"默认模型: {settings.default_model}")
        for name, ready in settings.provider_status().items():
            print(f"提供商 {name}: {'密钥已配置' if ready else '缺少密钥'}")
        return

    async def chat() -> str:
        client, model = get_client(args.chat)
        style, extra_params = route_options(args.chat)
        messages = [{"role": "user", "content": args.message}]
        if style == "responses":
            return await complete_text(client, model, messages, extra_params)
        response = await client.chat.completions.create(
            model=model,
            messages=messages,
        )
        return response.choices[0].message.content or ""

    print(f"[{args.chat}] {asyncio.run(chat())}")


if __name__ == "__main__":
    main()
