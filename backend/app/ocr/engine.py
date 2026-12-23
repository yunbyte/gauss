"""OCR 引擎封装：图片转 Markdown 与 LaTeX。

使用 PaddleOCR 的 PP-StructureV3 产线。该产线一个模型组合完成
版面分析、文字识别、公式识别与表格还原，输出 Markdown，公式为 LaTeX 源码。

paddle 的预测器不是线程安全的：跨线程调用同一实例会触发不可恢复的
std::exception。因此这里用单线程执行器把全部推理钉在同一个线程上，
同时顺带把并发请求串行化，避免多个推理互相抢占 CPU。

识别结果按图片字节哈希做精确缓存（SQLite），重复上传同一张图
直接命中，不再进模型；缓存对全部调用方透明。
"""

from __future__ import annotations

import asyncio
import io
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image

from app.store import db

_ENGINE = None
# 全部 OCR 推理固定走这一个线程
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr-engine")


def _get_engine():
    """懒加载引擎。首次调用会加载模型，之后复用同一实例。

    文档方向分类与弯曲矫正两个预处理模型关闭：输入来自前端，
    压缩阶段已按 EXIF 摆正方向，且这两个模型在部分图片上会触发
    推理崩溃，关闭后也省去两次模型前向。

    设备不在这里指定，交给 paddlex 按默认规则选择，装的是 CPU 版
    paddle 就走 CPU，换装 GPU 版即自动走 GPU，代码无需区分。
    """
    global _ENGINE
    if _ENGINE is None:
        from paddleocr import PPStructureV3

        _ENGINE = PPStructureV3(
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
        )
    return _ENGINE


def _recognize_sync(image_bytes: bytes) -> str:
    global _ENGINE
    engine = _get_engine()
    image = Image.open(io.BytesIO(image_bytes))
    if image.mode != "RGB":
        image = image.convert("RGB")
    # PaddleX 的图像输入约定为 BGR 通道序；np.array 产生可写副本，
    # 管线内部会对数组原地写入，只读视图会触发赋值错误
    array = np.array(image)[:, :, ::-1]
    try:
        results = engine.predict(array)
    except Exception:
        # 推理异常后 paddle 预测器内部状态不可用，置空让下次调用重建引擎
        _ENGINE = None
        raise
    # paddleocr 3.8 中 markdown 属性是字典，正文在 markdown_texts 键下
    return results[0].markdown["markdown_texts"]


async def recognize(image_bytes: bytes) -> str:
    """图片字节转 Markdown 文本，在专用线程上执行推理。

    哈希缓存在异步层完成：命中直接返回，未命中进模型并回写。
    """
    cached = db.get_ocr_cache(image_bytes)
    if cached is not None:
        return cached
    loop = asyncio.get_running_loop()
    markdown = await loop.run_in_executor(_EXECUTOR, _recognize_sync, image_bytes)
    db.put_ocr_cache(image_bytes, markdown)
    return markdown


async def warmup() -> None:
    """启动期预加载模型，让首次请求不再承担加载耗时。"""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_EXECUTOR, _get_engine)
