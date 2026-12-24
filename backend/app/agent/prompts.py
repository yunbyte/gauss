"""提示词加载。

提示词正文放在 prompts/ 目录下的 Markdown 文件中，调整提示词不需要动代码。
"""

from pathlib import Path

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


def _load(name: str) -> str:
    return (_PROMPTS_DIR / name).read_text(encoding="utf-8")


# 解题系统提示词：双通道输入约定与思路/步骤/答案的输出结构
SOLVE_SYSTEM_PROMPT = _load("solve.md")

# 讲题视频分镜提示词：旁白/板书/动作三层分镜 JSON 的约束与三套题型模板
STORYBOARD_SYSTEM_PROMPT = _load("storyboard.md")
