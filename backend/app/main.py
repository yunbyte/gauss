"""FastAPI 入口。"""

from fastapi import FastAPI

from app.config import settings

app = FastAPI(title="gauss")


@app.get("/healthz")
async def healthz() -> dict:
    """健康检查，同时展示当前默认模型与各提供商的密钥配置状态。"""
    return {
        "status": "ok",
        "default_model": settings.default_model,
        "providers": settings.provider_status(),
    }
