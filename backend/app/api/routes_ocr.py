"""OCR 路由。"""

from fastapi import APIRouter, File, HTTPException, UploadFile

from app.ocr.engine import recognize

router = APIRouter(prefix="/api", tags=["ocr"])


@router.post("/ocr")
async def ocr(file: UploadFile = File(...)) -> dict:
    """上传图片，返回识别出的 Markdown 与 LaTeX 文本。"""
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传的图片为空")
    try:
        markdown = await recognize(content)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"识别失败：{exc}") from exc
    return {"markdown": markdown}
