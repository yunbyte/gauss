"""知识文档解析：按类型把上传文件转成 Markdown 文本。

- TXT / Markdown 直接读文本，UTF-8 优先、GBK 兜底
- 图片走既有 OCR 通道（单线程执行器内串行）
- PDF 用 pypdfium2 逐页渲染成位图后逐页 OCR，页数有上限
"""

from __future__ import annotations
import io
from pathlib import Path

SUPPORTED_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".txt", ".md"}
TEXT_EXTS = {".txt", ".md"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg"}
PDF_MAX_PAGES = 30


def file_type_of(filename: str) -> str:
    """按扩展名归类文件类型；不认识的扩展名直接拒绝。"""
    ext = Path(filename).suffix.lower()
    if ext in TEXT_EXTS:
        return "text"
    if ext in IMAGE_EXTS:
        return "image"
    if ext == ".pdf":
        return "pdf"
    raise ValueError(f"仅支持 {', '.join(sorted(SUPPORTED_EXTS))} 格式")


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


async def parse_document(filename: str, data: bytes) -> str:
    """把上传文件解析为 Markdown 文本；OCR 走既有单线程通道。"""
    from app.ocr import engine as ocr_engine

    ftype = file_type_of(filename)
    if ftype == "text":
        return _decode_text(data)
    if ftype == "image":
        return await ocr_engine.recognize(data)

    # PDF：逐页渲染成位图后逐页 OCR，页与页之间用注释分隔
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(io.BytesIO(data))
    try:
        pages = len(doc)
        if pages > PDF_MAX_PAGES:
            raise ValueError(f"PDF 页数超过上限 {PDF_MAX_PAGES} 页")
        parts: list[str] = []
        for index in range(pages):
            bitmap = doc[index].render(scale=2.0)
            buffer = io.BytesIO()
            bitmap.to_pil().save(buffer, format="PNG")
            markdown = await ocr_engine.recognize(buffer.getvalue())
            parts.append(f"<!-- 第 {index + 1} 页 -->\n\n{markdown}")
        return "\n\n".join(parts)
    finally:
        doc.close()
