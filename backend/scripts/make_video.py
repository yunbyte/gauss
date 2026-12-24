"""讲题视频端到端冒烟：一道题出一条带语音与字幕的讲解视频。

用法（backend/ 目录下）：
    uv run python -m scripts.make_video --index 1 -c deepseek-flash
    uv run python -m scripts.make_video --text "解方程：4x - 7 = 5"

--index 取题目 JSONL 的第 N 题（与 eval 同源），--text 直接给题目。
走完整产物链（模板渲染、失败自动保底、字幕烧录）。产物落
data/experiments/video-smoke/，保留分镜 JSON 供抽检。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from app.video.pipeline import produce_full_video

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROBLEMS = ROOT / "data" / "problems-m3.jsonl"
OUT_DIR = ROOT / "data" / "experiments" / "video-smoke"


async def run(question: str, answer: str | None, alias: str | None) -> None:
    content = f"题目：{question}" + (f"\n参考答案：{answer}" if answer else "")
    workdir = OUT_DIR / time.strftime("%H%M%S")
    print(f"工作目录：{workdir}")

    started = time.monotonic()
    result = await produce_full_video(content, workdir, alias)
    elapsed = time.monotonic() - started

    (workdir / "storyboard.json").write_text(
        json.dumps(result.storyboard, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    total = sum(scene["duration"] for scene in result.scene_times)
    route = "幻灯片保底" if result.fallback else "Manim 模板"
    print(f"成片：{result.video_path}")
    print(f"路线 {route}；分段 {len(result.scene_times)} 个，音频时钟合计 {total:.1f} 秒，端到端 {elapsed:.1f} 秒")
    for scene in result.scene_times:
        print(f"  段{scene['index'] + 1}: start={scene['start']:>6.2f}s duration={scene['duration']:.2f}s")


def main() -> None:
    parser = argparse.ArgumentParser(description="讲题视频端到端冒烟")
    parser.add_argument("--index", type=int, default=None, help="题目 JSONL 的第 N 题（1 起）")
    parser.add_argument("--text", default=None, help="直接给题目文本")
    parser.add_argument("--problems", type=Path, default=DEFAULT_PROBLEMS)
    parser.add_argument("-c", default=None, help="模型别名，缺省用 default_model")
    args = parser.parse_args()
    if args.text:
        question, answer = args.text, None
    elif args.index:
        lines = [line for line in args.problems.read_text(encoding="utf-8").splitlines() if line.strip()]
        item = json.loads(lines[args.index - 1])
        question, answer = item["question"], item.get("answer")
    else:
        raise SystemExit("需要 --index 或 --text")
    asyncio.run(run(question, answer, args.c))


if __name__ == "__main__":
    main()
