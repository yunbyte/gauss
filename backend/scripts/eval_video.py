"""讲题视频批量验证：题目 JSONL 逐题出片，统计出片率与耗时。

用法（backend/ 目录下）：
    uv run python -m scripts.eval_video -c deepseek-flash --limit 30

走完整产物链（模板渲染、失败自动幻灯片保底、字幕烧录），与生产
任务同一条路径。分镜与配音并发、渲染经执行器自然串行（重活不互相
抢核）。V4 验收口径：出片率 ≥90%；报告落 data/experiments/，逐题
附分镜与耗时分布，供人工抽检音画同步与字幕。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import date
from pathlib import Path

from app.video.pipeline import produce_full_video

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROBLEMS = ROOT / "data" / "problems-m3.jsonl"
OUT_DIR = ROOT / "data" / "experiments" / "video-batch"


async def eval_one(no: int, total: int, item: dict, alias: str | None) -> dict:
    content = f"题目：{item['question']}\n参考答案：{item['answer']}"
    workdir = OUT_DIR / f"{no:02d}"
    started = time.monotonic()
    try:
        result = await produce_full_video(content, workdir, alias)
        elapsed = time.monotonic() - started
        audio_total = sum(scene["duration"] for scene in result.scene_times)
        print(
            f"[{no:>2}/{total}] √ {elapsed:>6.1f}s "
            f"{'保底' if result.fallback else '模板'} {len(result.scene_times)}段 {audio_total:.1f}s "
            f"{result.storyboard['title']}",
            flush=True,
        )
        return {
            "question": item["question"],
            "ok": True,
            "seconds": round(elapsed, 1),
            "fallback": result.fallback,
            "scene_count": len(result.scene_times),
            "audio_seconds": round(audio_total, 1),
            "title": result.storyboard["title"],
            "storyboard": result.storyboard,
        }
    except Exception as exc:  # noqa: BLE001 单题失败不影响整体
        elapsed = time.monotonic() - started
        message = str(exc)[:400]
        print(f"[{no:>2}/{total}] × {elapsed:>6.1f}s {message[:90]}", flush=True)
        return {"question": item["question"], "ok": False, "seconds": round(elapsed, 1), "error": message}


async def run(problems_path: Path, alias: str | None, limit: int | None) -> None:
    items = [
        json.loads(line)
        for line in problems_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if limit:
        items = items[:limit]
    started = time.monotonic()
    results = await asyncio.gather(*(eval_one(no, len(items), item, alias) for no, item in enumerate(items, 1)))

    passed = sum(1 for item in results if item["ok"])
    fallbacks = sum(1 for item in results if item.get("fallback"))
    seconds = [item["seconds"] for item in results]
    report = {
        "model": alias or "default",
        "date": date.today().isoformat(),
        "problems_file": str(problems_path.relative_to(ROOT)),
        "total": len(items),
        "produced": passed,
        "failed": len(items) - passed,
        "rate": round(passed / len(items), 4) if items else 0.0,
        "fallback_used": fallbacks,
        "seconds_avg": round(sum(seconds) / len(seconds), 1) if seconds else 0.0,
        "wall_seconds": round(time.monotonic() - started, 1),
        "items": results,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = OUT_DIR / f"report-{report['model']}-{report['date']}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\n出片 {passed}/{len(items)}（{report['rate']:.1%}），保底 {fallbacks} 次，"
        f"单题平均 {report['seconds_avg']}s，总墙钟 {report['wall_seconds']}s；报告已写入 {report_path}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="讲题视频批量验证")
    parser.add_argument("-c", default=None, help="模型别名，缺省用 default_model")
    parser.add_argument("--problems", type=Path, default=DEFAULT_PROBLEMS)
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 题")
    args = parser.parse_args()
    asyncio.run(run(args.problems, args.c, args.limit))


if __name__ == "__main__":
    main()
