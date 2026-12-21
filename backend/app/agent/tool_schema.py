"""解题智能体的工具定义与执行。

工具清单以 OpenAI function calling 格式声明；执行入口 execute_tool
统一做参数解析、超时与错误转换，工具失败信息回传模型供其修正重试。
"""

from __future__ import annotations

import asyncio
import json

from app.tools import sympy_tools

# 验算失败重试上限与工具调用总轮次上限
MAX_VERIFY_FAILURES = 3
MAX_TOOL_ROUNDS = 10
TOOL_TIMEOUT_SECONDS = 5

# 给前端展示的中文标签
TOOL_LABELS = {
    "calculator": "计算器",
    "solve_equation": "方程求解",
    "verify_substitution": "回代验算",
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "精确计算数学表达式的值。所有数值计算必须用本工具完成，禁止心算或估算。",
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "Python/SymPy 语法的表达式，例如 36287*4529、(1+sqrt(5))/2",
                    },
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "solve_equation",
            "description": "解方程或方程组（仅限等式，不支持不等式）。返回全部解。",
            "parameters": {
                "type": "object",
                "properties": {
                    "equations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "方程列表，每条为 lhs=rhs 字符串，例如 [\"x+y=7\", \"x-y=3\"]",
                    },
                    "variables": {
                        "type": "string",
                        "description": "未知数，逗号分隔，默认 \"x\"；方程组写 \"x,y\"",
                    },
                },
                "required": ["equations"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "verify_substitution",
            "description": "回代检验：把求得的解代回原方程，报告等式是否成立。每个方程的解在写入答案前都必须经过本工具验算。",
            "parameters": {
                "type": "object",
                "properties": {
                    "equation": {"type": "string", "description": "原方程，lhs=rhs 形式"},
                    "substitutions": {
                        "type": "string",
                        "description": "代入值，var=value 形式，多个用逗号分隔，例如 \"x=4\" 或 \"x=5, y=2\"",
                    },
                },
                "required": ["equation", "substitutions"],
            },
        },
    },
]

_DISPATCH = {
    "calculator": lambda args: sympy_tools.calculator(args["expression"]),
    "solve_equation": lambda args: sympy_tools.solve_equation(args["equations"], args.get("variables", "x")),
    "verify_substitution": lambda args: sympy_tools.verify_substitution(args["equation"], args["substitutions"]),
}


async def execute_tool(name: str, arguments: str) -> dict:
    """执行一次工具调用，返回 {output: 给模型, summary: 给前端, ok}。

    任何失败都转成模型可读的文字说明而不是抛异常，模型可以
    修正参数后再次调用。
    """
    try:
        args = json.loads(arguments or "{}")
        func = _DISPATCH.get(name)
        if func is None:
            raise ValueError(f"未定义的工具 {name}")
        output, summary = await asyncio.wait_for(
            asyncio.to_thread(func, args), timeout=TOOL_TIMEOUT_SECONDS
        )
        return {"output": output, "summary": summary, "ok": True}
    except Exception as exc:  # noqa: BLE001 统一转成模型可读的失败信息
        detail = f"工具 {name} 调用失败：{exc}"
        return {"output": detail, "summary": "调用失败", "ok": False}
