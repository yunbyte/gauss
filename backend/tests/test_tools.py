"""SymPy 工具的单元测试。"""

import pytest

from app.tools.sympy_tools import (
    ToolError,
    calculator,
    solve_equation,
    verify_substitution,
)


def test_calculator_integer_and_rational():
    output, _ = calculator("36287*4529")
    assert "164343823" in output
    output, _ = calculator("1/3 + 1/6")
    assert "1/2" in output


def test_calculator_decimal_and_radical():
    output, _ = calculator("sqrt(2)")
    assert "≈" in output
    output, _ = calculator("(1+2)*3")
    assert "9" in output


def test_calculator_bad_expression():
    with pytest.raises(ToolError):
        calculator("2x++3=")


def test_solve_single_equation():
    output, _ = solve_equation(["2*x+3=11"])
    assert "x = 4" in output


def test_solve_system_and_quadratic():
    output, _ = solve_equation(["x+y=7", "x-y=3"], "x,y")
    assert "x = 5" in output and "y = 2" in output
    output, _ = solve_equation(["x^2-5*x+6=0"])
    assert "x = 2" in output and "x = 3" in output


def test_solve_no_solution():
    output, _ = solve_equation(["x+1=x"])
    assert "无解" in output


def test_solve_bad_equation_form():
    with pytest.raises(ToolError):
        solve_equation(["2x+3"])


def test_verify_ok_and_failed():
    output, _ = verify_substitution("2*x+3=11", "x=4")
    assert "成立" in output and "不成立" not in output
    output, _ = verify_substitution("2*x+3=11", "x=5")
    assert "不成立" in output


def test_verify_system_with_multiple_subs():
    output, _ = verify_substitution("x+y=7", "x=5, y=2")
    assert "成立" in output


def test_verify_bad_subs_form():
    with pytest.raises(ToolError):
        verify_substitution("x+1=2", "x")
