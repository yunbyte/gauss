"""SymPy 工具集：供解题智能体调用的确定性数学工具。

工具返回 (给模型的完整输出, 给前端的摘要) 二元组；参数无法解析时抛
ToolError，由调用方转成模型可读的失败信息，模型可修正参数后重试。
所有函数都是同步纯计算，调用方负责超时与线程隔离。
"""

from __future__ import annotations

from sympy import Eq, Integer, Rational, simplify, solve, sympify

EXPLAIN = "解析失败，请检查写法：乘号用 *，幂用 ^ 或 **，方程用 lhs=rhs 形式"


class ToolError(Exception):
    """工具参数无法解析或计算失败。"""


def _parse_side(text: str):
    try:
        return sympify(text.strip(), rational=True)
    except Exception as exc:
        raise ToolError(f"「{text.strip()}」{EXPLAIN}") from exc


def _parse_equation(equation: str) -> tuple:
    """「lhs=rhs」拆成 (lhs, rhs) 表达式对。"""
    sides = equation.split("=")
    if len(sides) != 2:
        raise ToolError(f"「{equation.strip()}」不是 lhs=rhs 形式的等式")
    return _parse_side(sides[0]), _parse_side(sides[1])


def _parse_subs(substitutions: str) -> dict:
    """「x=4」或「x=4, y=2」解析为 {符号: 值}。"""
    subs: dict = {}
    for part in substitutions.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        name, _, value = part.partition("=")
        if not _:
            raise ToolError(f"「{part}」不是 var=value 形式的代入项")
        subs[sympify(name.strip())] = _parse_side(value)
    if not subs:
        raise ToolError("代入项为空")
    return subs


def calculator(expression: str) -> tuple[str, str]:
    """精确计算数学表达式，整数与分数给精确值，其余附小数近似。"""
    expr = _parse_side(expression)
    result = simplify(expr)
    text = str(result)
    if result.is_number and not isinstance(result, (Integer, Rational)):
        text += f" ≈ {result.evalf(10)}"
    summary = f"{expression.strip()} = {result}"
    return f"计算结果：{text}", summary


def solve_equation(equations: list[str], variables: str = "x") -> tuple[str, str]:
    """解方程或方程组，返回全部解；无解与无穷多解也明确报告。"""
    if not equations:
        raise ToolError("方程列表为空")
    eqs = []
    for item in equations:
        lhs, rhs = _parse_equation(item)
        eqs.append(Eq(lhs, rhs))
    symbols = [sympify(v.strip()) for v in variables.replace("，", ",").split(",") if v.strip()]
    solutions = solve(eqs, symbols, dict=True)
    if not solutions:
        output, summary = "方程组无解", "无解"
    elif solutions == [{}]:
        output, summary = "方程组有无穷多组解", "无穷多组解"
    else:
        lines = []
        for sol in solutions:
            lines.append("，".join(f"{sym} = {sol.get(sym, sym)}" for sym in symbols))
        output = "解得：" + "；或 ".join(lines)
        summary = "；".join(lines)
    return f"方程求解完成。{output}", summary


def verify_substitution(equation: str, substitutions: str) -> tuple[str, str]:
    """把解代回方程做回代检验，报告等式是否成立。"""
    lhs, rhs = _parse_equation(equation)
    subs = _parse_subs(substitutions)
    left = simplify(lhs.subs(subs))
    right = simplify(rhs.subs(subs))
    ok = simplify(left - right) == 0
    if ok:
        detail = f"左边 = {left}，右边 = {right}，等式成立"
        summary = f"代入 {substitutions.strip()}：成立"
    else:
        diff = simplify(left - right)
        detail = f"左边 = {left}，右边 = {right}，等式不成立（两边相差 {diff}），请检查求解过程"
        summary = f"代入 {substitutions.strip()}：不成立"
    return f"回代检验：{detail}", summary
