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
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image

from app.config import settings
from app.store import db

class EngineInitError(RuntimeError):
    """OCR 引擎初始化失败(配置或显存原因)。

    属功能级错误：文字解题、语音等不依赖图片识别的功能不受影响，
    带图求解、图片与 PDF 知识文档解析会收到明确的错误信息。
    """


_ENGINE = None
# 引擎实际形态 (设备, 表格识别)，OOM 后的处理按设备区分
_ENGINE_MODE: tuple[str, bool] | None = None
# auto 模式运行中显存耗尽后的钉住标记：重建固定走 CPU，进程重启后恢复探测。
# gpu 模式不降级，不使用此标记
_AUTO_CPU_STICKY = False
# 全部 OCR 推理固定走这一个线程
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr-engine")

# GPU 形态的空闲显存门槛(GB)。实测依据：表格识别开启的全产线池峰值约
# 7.3 GB、关闭后约 3.4 GB，另加语音模型常驻约 0.5 GB
_NEED_GB_TABLE_ON = 7.8
_NEED_GB_TABLE_OFF = 3.9


def _is_oom(exc: Exception) -> bool:
    """判定是否显存不足类异常(框架的 GPU 池被挤占或物理显存耗尽)。"""
    text = str(exc)
    return "Out of memory" in text or "ResourceExhausted" in text


def _release_gpu_cache() -> None:
    """尽力释放本进程持有的 GPU 显存池,失败不影响降级流程。"""
    try:
        import gc

        gc.collect()
        import paddle

        paddle.device.cuda.empty_cache()
    except Exception:
        pass


def _gpu_free_gb() -> float:
    """查询 GPU 全局空闲显存(GB)。

    借语音引擎同装的 torch 查询；无 GPU 或查询失败抛 EngineInitError，
    由调用方按设备语义决定报错还是回落。
    """
    try:
        import torch

        free, _total = torch.cuda.mem_get_info()
        return free / 2**30
    except Exception as exc:
        raise EngineInitError(f"GPU 显存探测失败：{exc}") from exc


def _plan_mode() -> tuple[str, bool]:
    """决定引擎形态，返回 (设备, 表格识别)。

    cpu 固定走 CPU；gpu 显式要求空闲显存达标，不足抛错不降级；
    auto 探测达标走 GPU、不足回落 CPU，运行中 OOM 过则钉住 CPU 直到
    进程重启。表格识别跟随配置，仅 CPU 形态不受显存门槛约束。
    """
    if settings.ocr_config_error:
        raise EngineInitError(settings.ocr_config_error)
    device, table = settings.ocr_device, settings.ocr_table_recognition
    if device == "cpu" or (device == "auto" and _AUTO_CPU_STICKY):
        return "cpu", table
    need = _NEED_GB_TABLE_ON if table else _NEED_GB_TABLE_OFF
    try:
        free = _gpu_free_gb()
    except EngineInitError:
        if device == "gpu":
            raise
        return "cpu", table
    if free >= need:
        return "gpu", table
    if device == "gpu":
        raise EngineInitError(
            f"GPU 空闲显存 {free:.1f} GB 不足：表格识别{'开' if table else '关'}"
            f"需要 {need} GB。显式 gpu 模式不降级，请释放显存或调整 [local_models.ocr] 配置"
        )
    print(f"[ocr] auto 探测空闲显存 {free:.1f} GB 低于 {need} GB，回落 CPU", flush=True)
    return "cpu", table


def _get_engine():
    """懒加载引擎。首次调用会加载模型，之后复用同一实例。

    文档方向分类、弯曲矫正与印章识别和中学数学题无关，固定关闭；
    表格识别与设备由 config.toml 的 [local_models.ocr] 节决定，语义见 _plan_mode。
    paddle 的显存池上限经环境变量注入，须在首次 GPU 分配前设置，
    值来自配置文件，服务单元不再单独设置。
    """
    global _ENGINE, _ENGINE_MODE, _AUTO_CPU_STICKY
    if _ENGINE is None:
        os.environ["FLAGS_gpu_memory_limit_mb"] = str(settings.ocr_gpu_memory_limit_mb)
        from paddleocr import PPStructureV3

        device, table = _plan_mode()
        kwargs = dict(
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_seal_recognition=False,
            use_table_recognition=table,
        )
        if device == "cpu":
            kwargs["device"] = "cpu"
        print(
            f"[ocr] 引擎形态 {device}，表格识别{'开' if table else '关'}，"
            f"池上限 {settings.ocr_gpu_memory_limit_mb} MB",
            flush=True,
        )
        try:
            _ENGINE = PPStructureV3(**kwargs)
        except Exception as exc:
            if _is_oom(exc):
                if device == "gpu":
                    raise EngineInitError(
                        f"OCR 模型加载显存不足(表格识别{'开' if table else '关'}，"
                        f"池上限 {settings.ocr_gpu_memory_limit_mb} MB)。"
                        "显式 gpu 模式不降级，请调整 [local_models.ocr] 配置或释放显存"
                    ) from exc
                _AUTO_CPU_STICKY = True
                _release_gpu_cache()
                raise EngineInitError(
                    "OCR 模型加载显存不足，auto 模式已转 CPU，下一次请求起可用；"
                    "进程重启后恢复探测"
                ) from exc
            raise
        _ENGINE_MODE = (device, table)
    return _ENGINE


def _recognize_sync(image_bytes: bytes) -> str:
    global _ENGINE, _AUTO_CPU_STICKY
    engine = _get_engine()
    image = Image.open(io.BytesIO(image_bytes))
    if image.mode != "RGB":
        image = image.convert("RGB")
    # PaddleX 的图像输入约定为 BGR 通道序；np.array 产生可写副本，
    # 管线内部会对数组原地写入，只读视图会触发赋值错误
    array = np.array(image)[:, :, ::-1]
    try:
        results = engine.predict(array)
    except Exception as exc:
        # 推理异常后 paddle 预测器内部状态不可用，置空让下次调用重建引擎。
        # 显存耗尽时：gpu 模式不降级，重建仍走 GPU，资源未释放前每张图
        # 都报同样的错；auto 模式钉住 CPU 待重建，进程重启后恢复探测
        _ENGINE = None
        if _is_oom(exc):
            if settings.ocr_device == "auto":
                _AUTO_CPU_STICKY = True
                _release_gpu_cache()
                print(
                    "[ocr] 运行中显存耗尽，auto 模式已转 CPU，进程重启后恢复探测",
                    flush=True,
                )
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
    """启动期预加载模型，让首次请求不再承担加载耗时。

    初始化失败(配置或显存原因)只记日志，不阻塞服务启动；带图类请求
    会收到 EngineInitError 的明确说明，文字解题不受影响。
    """
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(_EXECUTOR, _get_engine)
    except Exception as exc:
        print(f"[ocr] 预热失败：{exc}", flush=True)
