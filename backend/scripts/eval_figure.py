"""解答配图评测：题目 JSONL 逐题跑智能体，统计图形块的产出与合法率。

用法（backend/ 目录下）：
    uv run python -m scripts.eval_figure -c deepseek-flash

题目文件每行一个 JSON：{"question", "answer", "expect"}，expect 是
预期图形种类（graph/numberline/bar/line/pie）或 null（不该画图）。
复用 eval_accuracy 的求解通道；图形清洗用与 solver 相同的
figures.clean_answer，统计发出/保留/删除，报告落 data/experiments/。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from datetime import date
from pathlib import Path

from app.agent.figures import clean_answer
from scripts.eval_accuracy import solve_one

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROBLEMS = ROOT / "data" / "problems-figure.jsonl"
EXPERIMENT_DIR = ROOT / "data" / "experiments"

_RAW_FENCE = re.compile(r"```gauss-figure[ \t]*\n(.*?)```", re.DOTALL)


def block_kind(body: str) -> str | None:
    try:
        return str(json.loads(body).get("kind"))
    except Exception:
        return None


async def run(problems_path: Path, alias: str | None, limit: int | None) -> None:
    items = [json.loads(line) for line in problems_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if limit:
        items = items[:limit]
    results = []
    emitted = kept = 0
    expect_hit = expect_total = 0
    drew_when_none = 0
    positions: list[float] = []
    for index, item in enumerate(items, 1):
        try:
            raw, _tools, seconds = await solve_one(item["question"], alias)
        except Exception as exc:  # noqa: BLE001 单题失败不影响整体
            results.append({"question": item["question"], "error": str(exc)})
            print(f"[{index:>2}/{len(items)}] 调用失败：{exc}")
            continue
        raw_blocks = [block_kind(body) for body in _RAW_FENCE.findall(raw)]
        cleaned, report = clean_answer(raw)
        kept_kinds = [entry["kind"] for entry in report if entry["status"] == "kept"]
        emitted += len(report)
        kept += len(kept_kinds)
        # 图先行的位置指标：第一个图形块落在「步骤」小节内的相对位置，
        # 越小越靠前（0=步骤开头，1=末尾）
        first_fence = cleaned.find("```gauss-figure")
        body_start = cleaned.find("## 步骤")
        position = None
        if first_fence >= 0 and body_start >= 0 and len(cleaned) > body_start:
            position = round(max(first_fence - body_start, 0) / (len(cleaned) - body_start), 2)
            positions.append(position)
        expect = item.get("expect")
        hit = None
        if expect is None:
            if kept_kinds:
                drew_when_none += 1
        else:
            expect_total += 1
            hit = expect in kept_kinds
            if hit:
                expect_hit += 1
        results.append({
            "question": item["question"],
            "expect": expect,
            "emitted": len(report),
            "kept_kinds": kept_kinds,
            "dropped": [entry for entry in report if entry["status"] == "dropped"],
            "expected_hit": hit,
            "figure_position": position,
            "seconds": round(seconds, 1),
            "answer_tail": cleaned[-120:],
        })
        mark = "√" if (expect is None and not kept_kinds) or (expect and hit) else ("?" if kept_kinds or raw_blocks else "×")
        print(
            f"[{index:>2}/{len(items)}] {mark} {seconds:>5.1f}s 发出{len(report)}保留{len(kept_kinds)}"
            f" 期望={expect!r} 实得={kept_kinds or raw_blocks or '无图'}"
        )

    total = len(items)
    summary = {
        "model": alias or "default",
        "date": date.today().isoformat(),
        "problems_file": str(problems_path),
        "total": total,
        "blocks_emitted": emitted,
        "blocks_kept": kept,
        "legality": round(kept / emitted, 3) if emitted else None,
        "figure_position_avg": round(sum(positions) / len(positions), 2) if positions else None,
        "expect_total": expect_total,
        "expect_hit": expect_hit,
        "drew_when_none": drew_when_none,
    }
    EXPERIMENT_DIR.mkdir(parents=True, exist_ok=True)
    out = EXPERIMENT_DIR / f"figure-{summary['model']}-{summary['date']}.json"
    out.write_text(json.dumps({"summary": summary, "items": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\n发出图形块 {emitted}，保留 {kept}（合法率 {summary['legality']}）；"
        f"该画图的题命中 {expect_hit}/{expect_total}，不该画图的题画了 {drew_when_none}；报告 {out}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="解答配图评测")
    parser.add_argument("-c", "--config", default=None, help="模型别名，缺省用 config.toml 的默认模型")
    parser.add_argument("--file", type=Path, default=DEFAULT_PROBLEMS, help="题目 JSONL 路径")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 题")
    args = parser.parse_args()
    asyncio.run(run(args.file, args.config, args.limit))


if __name__ == "__main__":
    main()
