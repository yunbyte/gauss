"""解题正确率评测：题目 JSONL 逐题跑智能体，SymPy 判等出正确率。

用法（backend/ 目录下）：
    uv run python -m scripts.eval_accuracy -c gpt-4o --limit 30

题目文件每行一个 JSON：{"question": 题目, "answer": 期望答案}。
报告落 data/experiments/，含逐题的模型答案与判定依据，便于人工复核。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from datetime import date
from pathlib import Path

from sympy import simplify, sympify

from app.agent.loop import agent_events
from app.agent.prompts import SOLVE_SYSTEM_PROMPT
from app.agent.solver import build_user_content
from app.llm.client import get_client, route_options
from app.ocr.engine import recognize

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROBLEMS = ROOT / "data" / "problems-m3.jsonl"
EXPERIMENT_DIR = ROOT / "data" / "experiments"

# 输入方式（实验二对比维度）：双通道 / 纯 OCR 文本 / 纯原图 / 纯文字
MODES = ("dual", "ocr_only", "image_only", "text")


def extract_answer_section(text: str) -> str:
    """取「## 答案」小节之后的内容，小节缺失时退回全文。"""
    marker = "## 答案"
    index = text.rfind(marker)
    return text[index + len(marker) :].strip() if index >= 0 else text.strip()


_LATEX_DELIMS = re.compile(r"\\[()\[\]]")
_FRACTION = re.compile(r"\\frac\{([^{}]+)\}\{([^{}]+)\}")
_FUNC_PREFIX = re.compile(r"[A-Za-z]\w*\s*\([^()]*\)\s*=")
_CJK = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff01-\uff5e\u2014\u2026\u00b7]")


def clean(text: str) -> str:
    """答案清洗：剥掉叙述性文字与 LaTeX 记号，只留数学内容。

    中文与全角符号替换为空格而不是直接删除，避免相邻数字粘连成
    一个数；运算符与标点两侧的空格随后吞掉，使 x = 4 与 x=4 同形。
    """
    text = text.replace("\\left", "").replace("\\right", "")
    text = text.replace("\\geq", ">=").replace("\\leq", "<=").replace("\\neq", "!=")
    # 短形关系宏须在长形之后替换,否则 \geq 会被 \ge 抢先截断
    text = text.replace("\\ge", ">=").replace("\\le", "<=")
    text = _FRACTION.sub(r"(\1)/(\2)", text)
    text = _LATEX_DELIMS.sub("", text)
    text = _FUNC_PREFIX.sub("", text)
    text = text.replace("$", "").replace("\\", "")
    # 解的多写法 x_1/x_2 与 x 同义,剥掉下标归一为同一变量
    text = re.sub(r"([A-Za-z])_\d+", r"\1", text)
    text = text.replace("×", "*").replace("÷", "/")
    # 千米/小时类单位斜杠紧跟中文,先于中文清除处理,避免留下悬空的 13/
    text = re.sub(r"([\u4e00-\u9fff])\s*/\s*([\u4e00-\u9fff])", r"\1\2", text)
    text = _CJK.sub(" ", text)
    text = re.sub(r"\s*([=+\-*/^<>(),;])\s*", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    # 中文语境省略等号的「k 6」补回 k=6；前面是字母才补，不碰纯数字串
    text = re.sub(r"([A-Za-z]\w*) (?=[0-9(])", r"\1=", text)
    return text.strip(",;+*/ ")


def extract_pairs(text: str) -> list[tuple[str, str, str]]:
    """提取 (变量, 关系符, 取值) 三元组，如 x=4、x>=2。

    关系符单独成组是因为 x>=2 中变量后并非裸等号；值只取数字与
    运算符，避免把下一项并进来。
    """
    return sorted(re.findall(r"([A-Za-z]\w*)(>=|<=|!=|=)([0-9.+\-()/]+)", text))


def pairs_equal(left: list, right: list) -> bool:
    if len(left) != len(right):
        return False
    for (var_l, op_l, val_l), (var_r, op_r, val_r) in zip(left, right):
        if var_l != var_r or op_l != op_r or (val_l != val_r and not sympy_equal(val_l, val_r)):
            return False
    return True


def pairs_match(expected: list, actual: list) -> bool:
    """期望的每个变量在实得中都有取值,且该变量的全部取值都与期望一致。

    模型会在答案节重述同一取值(如分数后再写小数、解集形式复述),实得
    三元组因此多于期望;这里按变量聚合比对,重述等价即对,额外取值即错。
    """
    from collections import defaultdict

    grouped: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for var, op, val in actual:
        grouped[var].append((op, val))
    for var, op, val in expected:
        items = grouped.get(var)
        if not items:
            return False
        for actual_op, actual_val in items:
            if actual_op != op or (actual_val != val and not sympy_equal(actual_val, val)):
                return False
    return True


def extract_tuples(text: str) -> set[str]:
    """提取括号元组，如 (3,0)。"""
    return {item for item in re.findall(r"\(([^()]+)\)", text)}


def extract_numbers(text: str) -> list:
    """提取全部数字（含分数与小数），归一为 Fraction 便于比较。"""
    from fractions import Fraction

    values = []
    for item in re.findall(r"\d+/\d+|\d+\.\d+|\d+", text):
        try:
            values.append(Fraction(item))
        except ZeroDivisionError:
            continue
    return sorted(values)


def sympy_equal(left: str, right: str) -> bool:
    """两侧都能解析成表达式时用 SymPy 判等；解析失败返回 False。"""
    try:
        diff = simplify(sympify(left, rational=True) - sympify(right, rational=True))
        return diff == 0
    except Exception:
        return False


def grade(expected: str, actual: str) -> tuple[str, str]:
    """返回 (判定, 依据)：ok 正确，suspect 数字一致但格式存疑（转人工复核），wrong 不一致。"""
    left, right = clean(expected), clean(actual)
    if left == right:
        return "ok", "字面一致"
    pairs_left, pairs_right = extract_pairs(left), extract_pairs(right)
    if pairs_left and pairs_right and pairs_equal(pairs_left, pairs_right):
        return "ok", "变量取值一致"
    if pairs_left and pairs_right and pairs_match(pairs_left, pairs_right):
        return "ok", "变量取值一致(实得含重述)"
    tuples_left, tuples_right = extract_tuples(left), extract_tuples(right)
    if tuples_left and tuples_right and tuples_left == tuples_right:
        return "ok", "坐标一致"
    if sympy_equal(left, right):
        return "ok", "SymPy 判等"
    parts_left = sorted(filter(None, re.split(r"[;,\s]+", left)))
    parts_right = sorted(filter(None, re.split(r"[;,\s]+", right)))
    if parts_left and parts_right and parts_left == parts_right:
        return "ok", "字面一致（顺序无关）"
    if "=" in right and "=" not in left:
        # 期望是纯值、实得是等式：比对等号右侧的值
        rights = [part.split("=")[-1] for part in re.split(r"[;,]", right) if part]
        if any(r == left or sympy_equal(r, left) for r in rights):
            return "ok", "等式右值一致"
    if pairs_left and pairs_right and len(pairs_left) == len(pairs_right):
        # 变量对得上但值不等：明确不一致，不再走宽松策略
        return "wrong", f"变量取值不一致：{pairs_left} vs {pairs_right}"
    numbers_left, numbers_right = extract_numbers(left), extract_numbers(right)
    if numbers_left and numbers_right and numbers_left == numbers_right:
        return "suspect", "数字一致（单位与表述未核，转人工复核）"
    if numbers_left and numbers_right and set(numbers_left) <= set(numbers_right):
        return "suspect", "期望值出现于实得（实得多含中间量，转人工复核）"
    return "wrong", "不一致"


async def solve_one(
    question: str,
    alias: str | None,
    image_path: str | None = None,
    mode: str = "text",
) -> tuple[str, list[str], float]:
    """跑单题，返回 (最终答案文本, 工具调用摘要列表, 耗时秒)。

    mode 决定双通道的取舍：dual 同时给 OCR 文本与原图，ocr_only 只给
    识别文本，image_only 只给原图，text 纯文字。办公代理偶发瞬断，
    这里重试至多 3 次。
    """
    client, model = get_client(alias)
    style, extra_params = route_options(alias)
    ocr_markdown = None
    image_data_url = None
    if image_path:
        image_bytes = (ROOT / image_path).read_bytes()
        if mode in ("dual", "ocr_only"):
            ocr_markdown = await recognize(image_bytes)
        if mode in ("dual", "image_only"):
            image_data_url = "data:image/png;base64," + __import__("base64").b64encode(image_bytes).decode("ascii")
    last_error: Exception | None = None
    for attempt in range(3):
        messages = [
            {"role": "system", "content": SOLVE_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": build_user_content(question, ocr_markdown, image_data_url),
            },
        ]
        buffer = ""
        tools: list[str] = []
        started = time.monotonic()
        try:
            async for ev in agent_events(client, model, messages, style=style, params=extra_params):
                if ev["event"] == "tool":
                    buffer = ""
                    tools.append(f'{ev["data"]["label"]}：{ev["data"]["summary"]}')
                elif ev["event"] == "delta":
                    buffer += ev["data"]["text"]
            return buffer, tools, time.monotonic() - started
        except Exception as exc:  # noqa: BLE001 网络类失败重试
            last_error = exc
            await asyncio.sleep(2 * (attempt + 1))
    raise last_error  # type: ignore[misc]


async def run(problems_path: Path, alias: str | None, limit: int | None, mode: str) -> None:
    items = [json.loads(line) for line in problems_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if limit:
        items = items[:limit]
    results = []
    counts = {"ok": 0, "suspect": 0, "wrong": 0}
    for index, item in enumerate(items, 1):
        try:
            answer_text, tools, seconds = await solve_one(
                item["question"], alias, item.get("image_path"), mode
            )
            answer = extract_answer_section(answer_text)
            verdict, basis = grade(item["answer"], answer)
        except Exception as exc:  # noqa: BLE001 单题失败不影响整体
            answer, tools, seconds, verdict, basis = "", [], 0.0, "wrong", f"调用失败：{exc}"
        counts[verdict] += 1
        results.append(
            {
                "question": item["question"],
                "expected": item["answer"],
                "actual": answer,
                "verdict": verdict,
                "basis": basis,
                "seconds": round(seconds, 1),
                "tools": tools,
            }
        )
        mark = {"ok": "√", "suspect": "?", "wrong": "×"}[verdict]
        print(f"[{index:>2}/{len(items)}] {mark} {seconds:>5.1f}s 工具x{len(tools)} 期望={item['answer']!r} 实得={answer[:60]!r}")

    total = len(items)
    accuracy = counts["ok"] / total if total else 0.0
    report = {
        "model": alias or "default",
        "mode": mode,
        "date": date.today().isoformat(),
        "problems_file": str(problems_path.relative_to(ROOT)),
        "total": total,
        "correct": counts["ok"],
        "suspect": counts["suspect"],
        "wrong": counts["wrong"],
        "accuracy": round(accuracy, 4),
        "items": results,
    }
    EXPERIMENT_DIR.mkdir(parents=True, exist_ok=True)
    mode_tag = "" if mode == "text" else f"-{mode}"
    report_path = EXPERIMENT_DIR / f"m3-accuracy-{report['model']}{mode_tag}-{report['date']}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\n正确 {counts['ok']}/{total}（{accuracy:.1%}），存疑 {counts['suspect']}，错误 {counts['wrong']}"
        f"；报告已写入 {report_path}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="解题正确率评测")
    parser.add_argument("-c", "--config", default=None, help="模型别名，缺省用 config.toml 的默认模型")
    parser.add_argument("--file", type=Path, default=DEFAULT_PROBLEMS, help="题目 JSONL 路径")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 题")
    parser.add_argument(
        "--mode",
        choices=MODES,
        default="text",
        help="输入方式：text 纯文字，dual 双通道，ocr_only 纯 OCR 文本，image_only 纯原图（后三种需要题目带 image_path）",
    )
    args = parser.parse_args()
    asyncio.run(run(args.file, args.config, args.limit, args.mode))


if __name__ == "__main__":
    main()
