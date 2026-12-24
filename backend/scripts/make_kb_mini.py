"""生成知识库功能测试用的迷你试卷与答案（图片型 PDF）+ 讲义 Markdown。

用法（backend/ 目录下）：
    uv run python -m scripts.make_kb_mini

输出到 data/samples/kb-mini/：mini-paper.pdf（2 页 5 题）、
mini-answer.pdf（1 页：答案表占位 + 第 4/5 题解析）、notes-gougou.md。
场景覆盖：跨页题、带图题、含 < 的不等式、答案表（识别后成为表格
占位）、相邻题粘连的排查素材。内容自编，无版权问题。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[2] / "data" / "samples" / "kb-mini"
FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
WIDTH, HEIGHT = 1240, 1754  # A4 @150dpi
MARGIN = 90
LINE = 52

PAPER_PAGE1 = [
    "迷你测试卷",
    "",
    "一、选择题（每小题 4 分，共 8 分）",
    "1. 计算：(-2)² + 3 × (-1) =",
    "   A. 7    B. 1    C. -1    D. -7",
    "2. 下列图形中，是轴对称图形的为",
    "   [图：三个小图形]   答案填在横线上 ______",
    "二、填空题（每小题 4 分，共 8 分）",
    "3. 分解因式：x² - 9 = ________",
    "4. 解不等式：-2 < x + 1 < 3，则 x 的取值范围是 ________",
]
PAPER_PAGE2 = [
    "（第 5 题从这里开始，条件承接上一页：x + 1 的整体）",
    "",
    "三、解答题（每小题 7 分，共 14 分）",
    "5. 解不等式组：3(x + 1) > x - 1 且 (x + 9)/2 > 2x，",
    "   写出解集，并把解集在数轴 [图：数轴示意] 上表示出来。",
    "6. 如图，在平面直角坐标系中，直线 y = 2x + 4 与 x 轴交于点 A，",
    "   与 y 轴交于点 B。（1）求 A、B 两点的坐标；",
    "   （2）求 △AOB 的面积。",
]
ANSWER_PAGE = [
    "迷你测试卷 参考答案",
    "",
    "一、选择题",
    "1. B    2. 轴对称图形判定",
    "二、填空题",
    "3. (x + 3)(x - 3)",
    "4. -3 < x < 2",
    "三、解答题",
    "5. 解：由 3(x + 1) > x - 1 得 3x + 3 > x - 1，即 2x > -4，x > -2；",
    "   由 (x + 9)/2 > 2x 得 x + 9 > 4x，即 3x < 9，x < 3。",
    "   所以不等式组的解集为 -2 < x < 3。",
    "6. 解：（1）令 y = 0 得 x = -2，故 A(-2, 0)；令 x = 0 得 y = 4，故 B(0, 4)。",
    "   （2）OA = 2，OB = 4，△AOB 的面积 = 1/2 × 2 × 4 = 4。",
]

NOTES_MD = """# 勾股定理讲义

勾股定理：直角三角形两直角边的平方和等于斜边的平方。若两直角边为 a、b，斜边为 c，则 a² + b² = c²。

## 常见勾股数

3、4、5；5、12、13；6、8、10；7、24、25。解题时可直接代入检验。

## 勾股定理的逆定理

若三角形三边 a、b、c 满足 a² + b² = c²，则该三角形是直角三角形，c 所对的角是直角。判断三角形形状时常用。

## 应用要点

先确定直角或最长的边（斜边），再把两条直角边平方相加开方；立体图形中的最短路径问题通常要先把侧面展开成平面图形再使用勾股定理。
"""


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT, size)


def _page(lines: list[str], draw_figure: bool = False) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), "white")
    draw = ImageDraw.Draw(image)
    font = _font(34)
    y = MARGIN
    for line in lines:
        draw.text((MARGIN, y), line, fill="black", font=font)
        y += LINE
    if draw_figure:
        # 页脚画一个简单数轴，给第 4 题当"图"
        base_y = HEIGHT - 200
        draw.line((MARGIN, base_y, WIDTH - MARGIN, base_y), fill="black", width=3)
        for value in range(-4, 5):
            x = MARGIN + 120 * (value + 4)
            draw.line((x, base_y - 14, x, base_y + 14), fill="black", width=3)
            draw.text((x - 8, base_y + 22), str(value), fill="black", font=_font(28))
    return image


def _save_pdf(pages: list[Image.Image], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pages[0].save(path, format="PDF", save_all=True, append_images=pages[1:])
    print(f"生成 {path}")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    page1 = _page(PAPER_PAGE1)
    page2 = _page(PAPER_PAGE2, draw_figure=True)
    _save_pdf([page1, page2], OUT / "mini-paper.pdf")
    _save_pdf([_page(ANSWER_PAGE)], OUT / "mini-answer.pdf")
    # 页面 PNG 供图片输入评测走 OCR（图片输入用例）
    page1.save(OUT / "paper-p1.png")
    page2.save(OUT / "paper-p2.png")
    print(f"生成 {OUT / 'paper-p1.png'}、{OUT / 'paper-p2.png'}")
    notes = OUT / "notes-gougou.md"
    notes.write_text(NOTES_MD, encoding="utf-8")
    print(f"生成 {notes}")


if __name__ == "__main__":
    main()
