"""分镜生成评测：题目 JSONL 逐题生成分镜，结构校验出合法率。

用法（backend/ 目录下）：
    uv run python -m scripts.eval_storyboard -c deepseek-flash --limit 30

题目文件与 eval_accuracy 同源。V1 验收口径：合法分镜占比 ≥90%，
另人工抽检旁白读法与段划分。失败按首因归档（JSON 解析/结构违规/
网络失败），报告落 data/experiments/，逐题附完整分镜供人工抽检。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import date
from pathlib import Path

from app.video.generator import generate_storyboard
from app.video.storyboard import StoryboardError

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROBLEMS = ROOT / "data" / "problems-m3.jsonl"
EXPERIMENT_DIR = ROOT / "data" / "experiments"


def failure_kind(error: str) -> str:
    """按错误文本把失败归入三类之一，供报告统计与归因。"""
    if "JSON" in error:
        return "parse"
    if isinstance(error, str) and "校验" in error:
        return "schema"
    return "network"


async def eval_one(no: int, total: int, item: dict, alias: str | None, semaphore: asyncio.Semaphore) -> dict:
    """单题评测：生成分镜并记录耗时与失败原因，失败不影响整体。"""
    content = f"题目：{item['question']}\n参考答案：{item['answer']}"
    started = time.monotonic()
    async with semaphore:
        try:
            storyboard = await generate_storyboard(content, alias)
            result = {
                "question": item["question"],
                "ok": True,
                "seconds": round(time.monotonic() - started, 1),
                "title": storyboard["title"],
                "scene_count": len(storyboard["scenes"]),
                "storyboard": storyboard,
            }
            print(f"[{no:>2}/{total}] √ {result['seconds']:>5.1f}s {result['scene_count']}段 {result['title']}", flush=True)
            return result
        except Exception as exc:  # noqa: BLE001 单题失败不影响整体
            message = str(exc)[:600]
            kind = failure_kind(message)
            print(f"[{no:>2}/{total}] × {time.monotonic() - started:>5.1f}s {kind}：{message[:80]}", flush=True)
            return {
                "question": item["question"],
                "ok": False,
                "seconds": round(time.monotonic() - started, 1),
                "error": message,
                "kind": kind,
            }


async def run(problems_path: Path, alias: str | None, limit: int | None, concurrency: int) -> None:
    items = [
        json.loads(line)
        for line in problems_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if limit:
        items = items[:limit]
    semaphore = asyncio.Semaphore(concurrency)
    results = await asyncio.gather(
        *(eval_one(no, len(items), item, alias, semaphore) for no, item in enumerate(items, 1))
    )

    passed = sum(1 for item in results if item["ok"])
    kinds = {"parse": 0, "schema": 0, "network": 0}
    for item in results:
        if not item["ok"]:
            kinds[item["kind"]] += 1

    total = len(items)
    report = {
        "model": alias or "default",
        "date": date.today().isoformat(),
        "problems_file": str(problems_path.relative_to(ROOT)),
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "failure_kinds": kinds,
        "items": results,
    }
    EXPERIMENT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = EXPERIMENT_DIR / f"storyboard-{report['model']}-{report['date']}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\n合法 {passed}/{total}（{report['pass_rate']:.1%}），"
        f"失败分布 解析{kinds['parse']} 结构{kinds['schema']} 网络{kinds['network']}"
        f"；报告已写入 {report_path}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="分镜生成评测")
    parser.add_argument("-c", default=None, help="模型别名，缺省用配置的 default_model")
    parser.add_argument("--problems", type=Path, default=DEFAULT_PROBLEMS, help="题目 JSONL 文件")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 题")
    parser.add_argument("--concurrency", type=int, default=4, help="并发请求数")
    args = parser.parse_args()
    asyncio.run(run(args.problems, args.c, args.limit, args.concurrency))


if __name__ == "__main__":
    main()
