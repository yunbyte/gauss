"""知识文档清洗：把 OCR 输出的 Markdown 规整成切块器吃的页面文本。

三件事：

- 删 HTML 标签。只删合乎语法的标签（标签名后直接闭合，或跟空白与
  属性），这样不等式里的 <、>（如 -2<x<3、a<b）不会被当成标签吃掉，
  这是取证实验里两种直观写法都踩过的坑；
- 图片占位转文字：表格占位（img_in_table_box）换「（表格未识别）」，
  其余图片占位换「（图）」。前者是核对界面的可疑标记依据，后者提示
  该题有图但图未入库；
- 页注释「<!-- 第 N 页 -->」转成页面边界，正文按页组织，页码进块。

标题行的 # 记号不在这里删：讲义切块按标题行分块，要靠它们；试卷
切块不认标题，由 chunker 在匹配题号时自行剥掉。
"""

from __future__ import annotations

import re

# paddle 对未转成 Markdown 的表格区域输出的 img 占位
_TABLE_IMG = re.compile(r"<img[^<>]*img_in_table_box[^<>]*>", re.IGNORECASE)
# 其余图片占位
_IMG = re.compile(r"<img[^<>]*>", re.IGNORECASE)
# 合乎 HTML 语法的标签：标签名后要么直接闭合，要么跟空白与属性
_TAG = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*)?/?>")
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# parse_document 的分页注释，整行才算页边界
_PAGE_MARK = re.compile(r"^[ \t]*<!--[ \t]*第[ \t]*(\d+)[ \t]*页[ \t]*-->[ \t]*$", re.MULTILINE)


def clean_text(text: str) -> str:
    """清洗单页文本：图片占位转文字、删标签与注释。"""
    text = _TABLE_IMG.sub("（表格未识别）", text)
    text = _IMG.sub("（图）", text)
    text = _TAG.sub("", text)
    text = _COMMENT.sub("", text)
    return text


def clean_pages(markdown: str) -> list[tuple[int | None, str]]:
    """按页注释把整篇 Markdown 拆成 (页码, 清洗后文本) 列表。

    没有页注释的文本（TXT/Markdown 上传）整体作为一页，页码为 None。
    """
    parts = _PAGE_MARK.split(markdown)
    pages: list[tuple[int | None, str]] = []
    if parts[0].strip():
        pages.append((None, clean_text(parts[0])))
    rest = parts[1:]
    for number, text in zip(rest[0::2], rest[1::2]):
        cleaned = clean_text(text)
        if cleaned.strip() or not pages:
            pages.append((int(number), cleaned))
    return pages
