"""视频分镜配图评测：题目逐题生成分镜，统计新图形体系的产出质量。

用法（backend/ 目录下）：
    uv run python -m scripts.eval_video_figure -c deepseek-flash

题目文件与解答配图评测同源（data/problems-figure.jsonl，expect 字段
是预期图型）。指标：
- 分镜合法率（生成 + 校验修复后通过的比例）
- 图型命中（expect 为 null 时要求全程无图）
- 语义抽查：graph 的表达式应来自题目；stats 的数值应能在题目里找到
  （数轴端点是解题结论，题目里没有，不查）
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from datetime import date
from pathlib import Path

from app.video.generator import generate_storyboard

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROBLEMS = ROOT / "data" / "problems-figure.jsonl"
EXPERIMENT_DIR = ROOT / "data" / "experiments"


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _numbers_of(text: str) -> set[str]:
    out = set()
    for value in re.findall(r"\d+(?:\.\d+)?", text):
        out.add(value)
        if "." in value:
            out.add(value.rstrip("0").rstrip("."))
    return out


def semantic_check(question: str, storyboard: dict) -> list[str]:
    """轻量语义抽查，返回问题描述列表（空列表即通过）。"""
    problems: list[str] = []
    question_norm = _normalize(question)
    question_numbers = _numbers_of(question)
    for no, scene in enumerate(storyboard["scenes"], 1):
        figure = scene["figure"]
        if not figure:
            continue
        kind = figure["kind"]
        if kind == "graph":
            for curve in figure.get("curves", []):
                expr = _normalize(curve["expr"]).lstrip("y=")
                if expr and expr not in question_norm and expr not in _normalize(
                    " ".join(scene["lines"]) + scene["speech"]
                ):
                    problems.append(f"段{no}：表达式 {curve['expr']} 未见于题目与板书")
        elif kind in ("bar", "pie"):
            values = figure.get("values", [])
            missing = [v for v in values if str(int(v)) not in question_numbers]
            if missing:
                problems.append(f"段{no}：数值 {missing} 在题目里找不到")
        elif kind == "line":
            for series in figure.get("series", []):
                missing = [
                    v for v in series.get("values", [])
                    if str(int(v)) not in question_numbers
                ]
                if missing:
                    problems.append(f"段{no}：序列值 {missing} 在题目里找不到")
    return problems


async def run(problems_path: Path, alias: str | None, limit: int | None) -> None:
    items = [json.loads(line) for line in problems_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if limit:
        items = items[:limit]
    results = []
    legal = expect_hit = expect_total = drew_when_none = semantic_ok = semantic_total = 0
    for index, item in enumerate(items, 1):
        entry: dict = {"question": item["question"], "expect": item.get("expect")}
        try:
            storyboard = await generate_storyboard(item["question"], alias)
        except Exception as exc:  # noqa: BLE001 单题失败不影响整体
            entry["error"] = str(exc)[:200]
            results.append(entry)
            print(f"[{index:>2}/{len(items)}] 分镜生成失败：{str(exc)[:80]}")
            continue
        entry["legal"] = True
        entry["question_type"] = storyboard["question_type"]
        legal += 1
        kinds = [s["figure"]["kind"] for s in storyboard["scenes"] if s["figure"]]
        entry["figure_kinds"] = kinds
        expect = item.get("expect")
        if expect is None:
            if kinds:
                entry["unexpected_figure"] = True
                drew_when_none += 1
        else:
            expect_total += 1
            if expect in kinds:
                expect_hit += 1
                entry["expected_hit"] = True
        issues = semantic_check(item["question"], storyboard)
        if expect is not None and kinds:
            semantic_total += 1
            if not issues:
                semantic_ok += 1
        entry["semantic_issues"] = issues
        results.append(entry)
        mark = "√" if (expect is None and not kinds) or (expect and expect in kinds) else "?"
        print(f"[{index:>2}/{len(items)}] {mark} 题型={storyboard['question_type']} 图={kinds or '无'} 语义={issues or '过'}")

    total = len(items)
    summary = {
        "model": alias or "default",
        "date": date.today().isoformat(),
        "total": total,
        "storyboard_legal": legal,
        "expect_total": expect_total,
        "expect_hit": expect_hit,
        "drew_when_none": drew_when_none,
        "semantic_ok": semantic_ok,
        "semantic_total": semantic_total,
    }
    EXPERIMENT_DIR.mkdir(parents=True, exist_ok=True)
    out = EXPERIMENT_DIR / f"video-figure-{summary['model']}-{summary['date']}.json"
    out.write_text(json.dumps({"summary": summary, "items": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\n分镜合法 {legal}/{total}；该画图命中 {expect_hit}/{expect_total}，"
        f"不该画硬画 {drew_when_none}；语义抽查通过 {semantic_ok}/{semantic_total}；报告 {out}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="视频分镜配图评测")
    parser.add_argument("-c", "--config", default=None, help="模型别名，缺省用 config.toml 的默认模型")
    parser.add_argument("--file", type=Path, default=DEFAULT_PROBLEMS, help="题目 JSONL 路径")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 题")
    args = parser.parse_args()
    asyncio.run(run(args.file, args.config, args.limit))


if __name__ == "__main__":
    main()
