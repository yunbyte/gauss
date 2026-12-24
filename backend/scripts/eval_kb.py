"""知识库检索评测：按 data/kb-eval.jsonl 的用例组跑检索，报告命中率。

用法（backend/ 目录下）：
    uv run python -m scripts.eval_kb              # 混合检索（向量+词面）
    uv run python -m scripts.eval_kb --lexical    # 只用词面包含度，作对照

用例分组与口径：
- same-text    手敲文字问库内题，期待命中试卷里对应题号块，前 1 名
- paraphrase   换说法问库内题，前 3 名
- same-image   迷你试卷页图走图片输入（OCR 后检索），前 3 名
- notes        讲义类查询，前 3 名
- out-of-set   库外题（m3 题集），不该被判成同题（综合分 ≥ 0.72）

报告落 data/experiments/kb-eval-<mode>-<日期>.json。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "data" / "experiments"


def load_cases() -> list[dict]:
    path = ROOT / "data" / "kb-eval.jsonl"
    cases = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                cases.append(json.loads(line))
    return cases


def ref_matches(ref: dict, expect: dict | None) -> bool:
    """检索结果是否命中期待：文档名包含 + 题号落在范围或标题包含。"""
    if expect is None or not ref:
        return False
    document = ref.get("document") or ref.get("filename") or ""
    if expect["doc"] not in document:
        return False
    if expect.get("q") is not None:
        low, high = ref.get("q_from"), ref.get("q_to")
        if low is None or not (low <= expect["q"] <= (high or low)):
            return False
        return True
    if expect.get("title"):
        return expect["title"] in (ref.get("title") or "")
    return True


async def run_case(case: dict) -> dict:
    from app.kb import service
    from app.ocr import engine as ocr_engine

    image_path = case.get("image")
    if image_path:
        ocr = await ocr_engine.recognize((ROOT / image_path).read_bytes())
        hits, analysis = await service.retrieve_with_analysis("", ocr)
    else:
        ocr = None
        hits, analysis = await service.retrieve_with_analysis(case["query"])
    ranks = [i for i, ref in enumerate(hits, 1) if ref_matches(ref, case.get("expect"))]
    result = {
        "id": case["id"],
        "group": case["group"],
        "hit_rank": min(ranks) if ranks else None,
        "top_score": hits[0]["score"] if hits else 0.0,
        "top_refs": [
            {
                "document": h["filename"],
                "q_from": h.get("q_from"),
                "title": h.get("title"),
                "kind": h.get("kind"),
                "score": h["score"],
            }
            for h in hits[:2]
        ],
    }
    if case["group"] == "out-of-set":
        # 库外题的两个口径：题目块综合分达到同题线（触发条件）；
        # 解析实际被带出（真实影响，带出即参考里多一份相近题解析）
        from app.kb.service import SAME_QUESTION_SCORE

        result["false_same"] = any(
            h.get("kind") == "question" and h["score"] >= SAME_QUESTION_SCORE for h in hits
        )
        result["analysis_brought"] = analysis["locator"] if analysis else None
    return result


async def run_all(cases: list[dict]) -> list[dict]:
    return list(await asyncio.gather(*(run_case(case) for case in cases)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lexical", action="store_true", help="停用向量，只用词面包含度")
    args = parser.parse_args()
    if args.lexical:
        os.environ["GAUSS_EMBED"] = "0"

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    results = asyncio.run(run_all(load_cases()))

    groups: dict[str, list[dict]] = {}
    for item in results:
        groups.setdefault(item["group"], []).append(item)
    summary = {}
    for name, items in groups.items():
        if name == "out-of-set":
            summary[name] = {
                "total": len(items),
                "false_same_count": sum(1 for i in items if i["false_same"]),
                "analysis_brought_count": sum(1 for i in items if i.get("analysis_brought")),
                "max_top_score": max(i["top_score"] for i in items),
            }
        else:
            summary[name] = {
                "total": len(items),
                "hit_at_1": sum(1 for i in items if i["hit_rank"] == 1),
                "hit_at_3": sum(1 for i in items if i["hit_rank"] and i["hit_rank"] <= 3),
                # 多题图片输入的入选上限随题数放宽，命中口径补一个"注入集合内"
                "hit_in_refs": sum(1 for i in items if i["hit_rank"]),
            }

    mode = "lexical" if args.lexical else "hybrid"
    report = {
        "mode": mode,
        "date": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"),
        "summary": summary,
        "cases": results,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"kb-eval-{mode}-{datetime.now().strftime('%Y-%m-%d')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"报告：{out}")


if __name__ == "__main__":
    main()
