"""FastAPI 入口。"""

from fastapi import FastAPI

from app.api.routes_ocr import router as ocr_router
from app.api.routes_sessions import router as sessions_router
from app.api.routes_solve import router as solve_router
from app.api.routes_speech import router as speech_router
from app.config import settings

app = FastAPI(title="gauss")

app.include_router(ocr_router)
app.include_router(sessions_router)
app.include_router(solve_router)
app.include_router(speech_router)


@app.get("/healthz")
async def healthz() -> dict:
    """健康检查，同时展示当前默认模型与各提供商的密钥配置状态。"""
    return {
        "status": "ok",
        "default_model": settings.default_model,
        "providers": settings.provider_status(),
    }
