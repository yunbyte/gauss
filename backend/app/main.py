"""FastAPI 入口。"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes_kb import router as kb_router
from app.api.routes_ocr import router as ocr_router
from app.api.routes_sessions import router as sessions_router
from app.api.routes_solve import router as solve_router
from app.api.routes_video import router as video_router
from app.config import settings
from app.kb import embedder
from app.ocr import engine as ocr_engine
from app.store import db
from app.tts import engine as tts_engine


@asynccontextmanager
async def lifespan(_: FastAPI):
    """启动时清账遗留任务，并在后台预热 OCR、TTS 与嵌入模型。"""
    db.mark_interrupted_videos()
    db.mark_interrupted_kb_documents()

    async def warm_engines():
        # 顺序预热避免多个模型加载抢核；嵌入模型排在最后，探测到的
        # 是 OCR 与语音常驻之后的剩余显存。失败绝不影响服务启动
        for warm in (ocr_engine.warmup, tts_engine.warmup, embedder.warmup):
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
app.include_router(video_router)
app.include_router(kb_router)


@app.get("/healthz")
async def healthz() -> dict:
    """健康检查，同时展示当前默认模型与各提供商的密钥配置状态。"""
    return {
        "status": "ok",
        "default_model": settings.default_model,
        "providers": settings.provider_status(),
    }
