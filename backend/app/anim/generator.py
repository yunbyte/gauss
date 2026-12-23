"""动画脚本生成：解题 Markdown 转 Manim Scene 代码。

非流式调用（代码一次成型）。模型输出要求只含一个 GaussAnim 类；
这里剥掉代码围栏并做最小结构校验，剩余问题交给渲染重试循环兜底。
"""

from __future__ import annotations

import re

from app.agent.prompts import ANIM_REPAIR_INSTRUCTION, ANIM_SYSTEM_PROMPT
from app.llm.client import get_client, route_options
from app.llm.responses import complete_text

SCENE_CLASS = "GaussAnim"

# 本机无 LaTeX，Tex 系对象在渲染期必然失败；正则用词边界避免误伤 Text(
_TEX_FORBIDDEN = re.compile(r"MathTex|TexMobject|\bTex\(|\bSingleStringMathTex\(")
_TEX_HINT = (
    "代码使用了 Tex/MathTex（LaTeX 渲染），本环境没有安装 LaTeX，"
    "运行必然报 FileNotFoundError: latex。请把全部公式与文字改用 "
    'Text(..., font="Noto Sans CJK SC") 配 Unicode 数学符号（如 x²、√2、≤）'
    "表达，其余逻辑保持不变。"
)


def strip_fences(text: str) -> str:
    """去掉 markdown 代码围栏，取围栏内代码；无围栏时原样返回。"""
    match = re.search(r"```(?:python)?\s*\n(.*?)```", text, re.DOTALL)
    return (match.group(1) if match else text).strip()


def find_forbidden_tex(code: str) -> bool:
    """代码是否含 Tex 系调用。True 表示需打回重写而不是送渲染。"""
    return bool(_TEX_FORBIDDEN.search(code))


def validate_scene_code(code: str) -> str:
    """最小结构校验：必须有场景类定义，否则视为生成失败。"""
    if f"class {SCENE_CLASS}" not in code:
        raise ValueError(f"生成代码缺少 {SCENE_CLASS} 场景类")
    return code


async def _complete_code(messages: list[dict], model_alias: str | None) -> str:
    """按别名跑一次非流式生成，接口风格跟随模型配置。"""
    client, model = get_client(model_alias)
    style, extra_params = route_options(model_alias)
    if style == "responses":
        raw = await complete_text(client, model, messages, extra_params)
    else:
        response = await client.chat.completions.create(model=model, messages=messages)
        raw = response.choices[0].message.content or ""
    return raw


async def generate_anim_script(content: str, model_alias: str | None = None) -> str:
    """按解答内容生成完整 Manim 脚本代码。"""
    raw = await _complete_code(
        [
            {"role": "system", "content": ANIM_SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
        model_alias,
    )
    return validate_scene_code(strip_fences(raw))


async def revise_anim_script(
    content: str, previous_code: str, error: str, model_alias: str | None = None
) -> str:
    """渲染失败后的修复重生成：原解答、旧代码与报错一并回传。"""
    prompt = ANIM_REPAIR_INSTRUCTION.format(content=content, code=previous_code, error=error)
    raw = await _complete_code(
        [
            {"role": "system", "content": ANIM_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        model_alias,
    )
    return validate_scene_code(strip_fences(raw))
