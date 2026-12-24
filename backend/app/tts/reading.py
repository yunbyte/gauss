"""配音文本的读法规整：旁白送合成前换成 MeloTTS 读得对的样子，只作用于朗读，字幕仍显示原文。

MeloTTS 的中英混读前端把连续的拉丁字母当成一个英文单词去查读音（角BAC
会读成 back），26 个字母里只有 A 查到的是冠词的读音（会读成「呃」）；它只
认少数标点，其余符号（百分号、加减号、乘方、下标、比较号等）会被丢掉
不出声。这里把字母串拆成逐个读、独立的 A 换成读音相同的 ay，并把数学
符号换成中文读法。
"""

from __future__ import annotations

import re

# 整体读、不拆成单个字母的英文词：三角函数、对数等函数名
_WORDS = frozenset({"sin", "cos", "tan", "cot", "sec", "csc", "lg", "log", "ln", "max", "min"})
_LETTERS = re.compile(r"[A-Za-z]{2,}")
_LONE_A = re.compile(r"(?<![A-Za-z])[Aa](?![A-Za-z])")

# 百分号读在数字前面：10% 读「百分之 10」
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")

# 上标是乘方、下标照读数字：x² 读「x 的平方」，x₁ 读「x 一」
_POWER = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]+|ⁿ")
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_SUBSCRIPT = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")

# 带圈序号 ①~⑳ 读成数字
_NUMERALS = "一 二 三 四 五 六 七 八 九 十 十一 十二 十三 十四 十五 十六 十七 十八 十九 二十".split()
_CIRCLED = {chr(0x2460 + offset): numeral for offset, numeral in enumerate(_NUMERALS)}

# 加减号在前后都是运算项时读「加/减」，跟在括号、逗号、等号后面时读「正/负」
_SIGNS = {"+": ("加", "正"), "＋": ("加", "正"), "-": ("减", "负"), "−": ("减", "负"), "－": ("减", "负")}
_SIGN = re.compile("[" + re.escape("".join(_SIGNS)) + "]")
_OPERAND_END = re.compile(r"[\dA-Za-z)）\]】]$")

_SYMBOLS = {
    "=": "等于",
    "≠": "不等于",
    "≈": "约等于",
    "<": "小于",
    "＜": "小于",
    ">": "大于",
    "＞": "大于",
    "≤": "小于等于",
    "≥": "大于等于",
    "×": "乘",
    "÷": "除以",
    "±": "正负",
    "√": "根号",
    "π": "派",
    "°": "度",
    "∠": "角",
    "△": "三角形",
    "⊥": "垂直于",
    "∥": "平行于",
    "∵": "因为",
    "∴": "所以",
    "∽": "相似于",
}
_SYMBOL = re.compile("[" + re.escape("".join(_SYMBOLS)) + "]")


def _spell(match: re.Match) -> str:
    run = match.group(0)
    return run if run.lower() in _WORDS else " ".join(run)


def _read_power(match: re.Match) -> str:
    digits = "n" if match.group(0) == "ⁿ" else match.group(0).translate(_SUPERSCRIPT)
    if digits == "2":
        return " 的平方 "
    if digits == "3":
        return " 的立方 "
    return f" 的 {digits} 次方 "


def _read_sign(match: re.Match) -> str:
    binary, unary = _SIGNS[match.group(0)]
    before = match.string[: match.start()].rstrip()
    return f" {binary if _OPERAND_END.search(before) else unary} "


def spoken(text: str) -> str:
    """把旁白换成送去合成的朗读文本。"""
    text = _PERCENT.sub(r" 百分之 \1", text)
    text = _POWER.sub(_read_power, text)
    text = text.translate(_SUBSCRIPT)
    text = "".join(_CIRCLED.get(char, char) for char in text)
    text = _SIGN.sub(_read_sign, text)
    text = _SYMBOL.sub(lambda match: f" {_SYMBOLS[match.group(0)]} ", text)
    text = _LETTERS.sub(_spell, text)
    text = _LONE_A.sub("ay", text)
    return re.sub(r" {2,}", " ", text).strip()
