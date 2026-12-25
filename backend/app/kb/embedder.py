"""知识库嵌入模型：bge-base-zh-v1.5 的加载与向量编码。

运行设备跟随 config.toml 的 [local_models.knowledge] device，语义同
[local_models.ocr] 的 device：auto 探测空闲显存、达标走 GPU 否则 CPU；
gpu 显式要求但显存不足或没有 CUDA 时记为不可用；cpu 固定。加载排在
OCR 与语音之后，探测到的是两者常驻后的剩余显存。

模型文件在 backend/vendor/models/ 下（不入库）。不可用（配置错误、
设备不满足、权重缺失、加载失败）时检索退回只用词面包含度，不影响
服务启动与解题；环境变量 GAUSS_EMBED=0 可显式停用，供测试使用。
"""

from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# 权重目录与 MeloTTS 的 BERT 同级，backend/vendor/models/ 已被 .gitignore 排除
_MODEL_DIR = Path(__file__).resolve().parents[2] / "vendor" / "models" / "bge-base-zh-v1.5"
# auto 模式上 GPU 的空闲显存门槛(GB)：权重约 0.4 GB 加推理占用
_GPU_MIN_FREE_GB = 1.0

# 关于官方查询前缀：bge 官方建议查询侧加「为这个句子生成表示以用于
# 检索相关文章：」，实测在本系统的同题检索上是负收益（同为题目形态
# 的对称检索，加前缀把查询带偏，同题分 0.78 → 0.66），故不加。
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kb-embed")
_TOKENIZER = None
_MODEL = None
_DEVICE = "cpu"
# 不可用原因；空串表示可用（或尚未尝试加载）
_UNAVAILABLE = ""


def unavailable_reason() -> str:
    """嵌入模型不可用的原因，空串表示可用。"""
    return _UNAVAILABLE


def _plan_device() -> tuple[str, str]:
    """按配置与显存余量决定设备，返回 (设备, 不可用原因)。

    原因只在硬性不可用时给出（配置错误、gpu 模式显存不足或没有
    CUDA）；auto 模式回落 CPU 属正常路径，只记日志。
    """
    from app.config import settings

    if settings.knowledge_config_error:
        return "cpu", settings.knowledge_config_error
    import torch

    device = settings.knowledge_device
    if not torch.cuda.is_available():
        if device == "gpu":
            return "cpu", "[knowledge] device=gpu 但当前环境没有 CUDA"
        return "cpu", ""
    try:
        free, _total = torch.cuda.mem_get_info()
    except Exception as exc:  # noqa: BLE001 探测失败按显存不足处理
        if device == "gpu":
            return "cpu", f"[knowledge] GPU 显存探测失败：{exc}"
        return "cpu", ""
    free_gb = free / 2**30
    if free_gb >= _GPU_MIN_FREE_GB:
        return "gpu", ""
    if device == "gpu":
        return "cpu", f"[knowledge] GPU 空闲显存 {free_gb:.1f} GB 不足 {_GPU_MIN_FREE_GB} GB"
    print(
        f"[knowledge] auto 探测空闲显存 {free_gb:.1f} GB 不足 {_GPU_MIN_FREE_GB} GB，嵌入模型走 CPU",
        flush=True,
    )
    return "cpu", ""


def _load() -> None:
    """加载模型与分词器；任何失败都置为不可用而不抛错。"""
    global _TOKENIZER, _MODEL, _DEVICE, _UNAVAILABLE
    if _MODEL is not None or _UNAVAILABLE:
        return
    if os.environ.get("GAUSS_EMBED", "1") == "0":
        _UNAVAILABLE = "嵌入模型已通过 GAUSS_EMBED=0 停用"
        return
    if not _MODEL_DIR.is_dir():
        _UNAVAILABLE = f"嵌入模型权重缺失（{_MODEL_DIR.name}），检索只用词面匹配"
        return
    try:
        device, reason = _plan_device()
    except Exception as exc:  # noqa: BLE001 设备判定失败按不可用处理
        _UNAVAILABLE = f"[knowledge] 设备判定失败：{exc}"
        return
    if reason:
        _UNAVAILABLE = reason
        return
    try:
        from transformers import AutoModel, AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(str(_MODEL_DIR))
        # torch 的设备名是 cuda 而不是 gpu（配置面向用户写作 gpu）
        torch_device = "cuda" if device == "gpu" else "cpu"
        model = AutoModel.from_pretrained(str(_MODEL_DIR)).eval().to(torch_device)
        _TOKENIZER, _MODEL, _DEVICE = tokenizer, model, torch_device
    except Exception as exc:  # noqa: BLE001 加载失败检索退回词面匹配
        _UNAVAILABLE = f"嵌入模型加载失败：{exc}"


def _encode(texts: list[str]) -> list:
    """一批文本的归一化向量（torch 张量，CPU 上）列表。"""
    import torch

    encoded = _TOKENIZER(texts, padding=True, truncation=True, max_length=512, return_tensors="pt")
    encoded = {key: value.to(_DEVICE) for key, value in encoded.items()}
    with torch.no_grad():
        hidden = _MODEL(**encoded).last_hidden_state[:, 0]
    vectors = torch.nn.functional.normalize(hidden, dim=-1).cpu()
    return [vectors[i] for i in range(len(texts))]


async def embed_texts(texts: list[str]) -> list | None:
    """批量编码；返回与输入等长的向量列表，不可用时返回 None。

    查询与文档同形态（都是题目或段落文本），对称编码，不加任何
    前缀；超长文本由分词器截断到 512 token。运行中编码失败同样
    整体退回 None。
    """
    if not texts:
        return []
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_EXECUTOR, _load)
    if _MODEL is None:
        return None
    try:
        return await loop.run_in_executor(_EXECUTOR, _encode, list(texts))
    except Exception as exc:  # noqa: BLE001 编码失败退回词面匹配
        global _UNAVAILABLE
        _UNAVAILABLE = f"嵌入模型编码失败：{exc}"
        print(f"[knowledge] {_UNAVAILABLE}", flush=True)
        return None


async def warmup() -> None:
    """启动期预热：加载模型常驻内存。失败只记日志，不阻塞启动。"""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_EXECUTOR, _load)
    if _MODEL is not None:
        print(f"[knowledge] 嵌入模型已加载（{_DEVICE}）", flush=True)
    elif _UNAVAILABLE:
        print(f"[knowledge] 嵌入模型不可用：{_UNAVAILABLE}", flush=True)
