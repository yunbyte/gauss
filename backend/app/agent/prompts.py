"""提示词加载。

提示词正文放在 prompts/ 目录下的 Markdown 文件中，调整提示词不需要动代码。
"""

from pathlib import Path

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


def _load(name: str) -> str:
    return (_PROMPTS_DIR / name).read_text(encoding="utf-8")


# 解题系统提示词：双通道输入约定与思路/步骤/答案的输出结构
SOLVE_SYSTEM_PROMPT = _load("solve.md")

# 口播稿改写提示词：LaTeX 转中文读法，输出分段 JSON 数组
SPEECH_SYSTEM_PROMPT = _load("speech.md")

# 动画脚本生成提示词：Manim 代码约束与三套题型结构模板
ANIM_SYSTEM_PROMPT = _load("anim.md")

# 动画修复提示词：渲染报错后的回炉重生成
ANIM_REPAIR_INSTRUCTION = """\
你上一版 Manim 代码渲染失败。请结合报错信息修复问题，重新输出
完整的动画代码。输出要求与之前一致：只含 GaussAnim 一个 Scene 类，
不带解释与代码块。

特别重申：本环境没有安装 LaTeX，任何 Tex、MathTex 调用都会失败，
公式一律改用 Text 加 Unicode 数学符号（x²、√2、≤、∠）表达。

原解答内容：

{content}

上一版代码：

{code}

渲染报错（截尾）：

{error}
"""
