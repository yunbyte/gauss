"""FastAPI 入口。"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes_anim import router as anim_router
from app.api.routes_kb import router as kb_router
from app.api.routes_ocr import router as ocr_router
from app.api.routes_sessions import router as sessions_router
from app.api.routes_solve import router as solve_router
from app.api.routes_speech import router as speech_router
from app.config import settings
from app.ocr import engine as ocr_engine
from app.store import db
from app.tts import engine as tts_engine


@asynccontextmanager
async def lifespan(_: FastAPI):
    """启动时清账遗留任务，并在后台预热 OCR 与 TTS 模型。"""
    db.mark_interrupted_tasks()
    db.mark_interrupted_kb_documents()

    async def warm_engines():
        # 顺序预热避免两个模型加载抢核；失败绝不影响服务启动
        for warm in (ocr_engine.warmup, tts_engine.warmup):
            try:
                await warm()
            except Exception:  # noqa: BLE001 预热是尽力而为
                pass

    asyncio.create_task(warm_engines())
    yield


app = FastAPI(title="gauss", lifespan=lifespan)

app.include_router(ocr_router)
app.include_router(sessions_router)
app.include_router(solve_router)
app.include_router(speech_router)
app.include_router(anim_router)
app.include_router(kb_router)


@app.get("/healthz")
async def healthz() -> dict:
    """健康检查，同时展示当前默认模型与各提供商的密钥配置状态。"""
    return {
        "status": "ok",
        "default_model": settings.default_model,
        "providers": settings.provider_status(),
    }
