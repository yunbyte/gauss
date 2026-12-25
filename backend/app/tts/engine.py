"""语音合成引擎：讲题视频的逐段配音。

MeloTTS 中文模型，推理设备跟随 [local_models.speech] 配置（auto 由模型自选，有
CUDA 用 GPU，否则回落 CPU）；懒加载并钉在单线程执行器上（与 OCR
同款模式，模型加载与推理都不允许跨线程并发）。调用方接口是
synthesize_one：一段旁白合成一个 wav，返回实测时长（秒）。旁白送
模型前先经 reading.spoken 规整读法。
"""

from __future__ import annotations

import asyncio
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.config import settings
from app.tts import quality, reading

# 裁剪版 MeloTTS 包体在 vendor 目录，见 vendor/MeloTTS/PATCHES.md。
# 路径常驻 sys.path：melo 内部存在绝对式包内导入，仅导入瞬间挂载不够。
_VENDOR_DIR = Path(__file__).resolve().parents[2] / "vendor" / "MeloTTS"
if str(_VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(_VENDOR_DIR))

# 混合路径的 BERT 权重用本地副本（vendor/models/，不入库），下载与放置
# 方式见 PATCHES.md；目录存在才指向，避免覆盖外部部署的真实配置
_BERT_MIX_DIR = Path(__file__).resolve().parents[2] / "vendor" / "models" / "bert-base-multilingual-uncased"
if _BERT_MIX_DIR.is_dir():
    os.environ.setdefault("GAUSS_BERT_MIX", str(_BERT_MIX_DIR))

# TTS 文本前端的 g2p_en 在导入时无条件联网下载 nltk 数据，且只认 zip 包
# 形态，与 NLTK_DATA 缓存里的解压目录对不上；离线部署下只会白等到连接
# 超时并拖住预热。真实数据已随部署预置在缓存中，这里在导入 MeloTTS 链
# 之前关掉下载入口，数据实际由 nltk.data.find 按目录加载
import nltk  # noqa: E402

nltk.download = lambda *args, **kwargs: False  # noqa: E402

# MeloTTS 首次加载会向 HuggingFace Hub 做版本校验（etag），该请求经
# requests 默认信任环境代理，办公代理偶发挂起时会把模型加载拖死；
# 模型本体已在本地缓存，校验限时 5 秒，超时自动回退缓存，不影响
# 首次下载与真实版本检查
os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "5")  # noqa: E402

_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts-engine")
_MODEL = None


def _get_model():
    """懒加载 MeloTTS 中文模型。首次调用触发 HuggingFace 模型下载。

    设备跟随 config.toml 的 [local_models.speech] device：auto 由 MeloTTS 自选(有
    CUDA 用 GPU，无 GPU 回落 CPU)；gpu 显式指定，CUDA 不可用时报错
    不降级；cpu 固定 CPU。torch 无显存池参数，无需上限配置。
    """
    global _MODEL
    if _MODEL is None:
        if settings.speech_config_error:
            raise RuntimeError(settings.speech_config_error)
        device = settings.speech_device
        if device == "gpu":
            try:
                import torch

                assert torch.cuda.is_available()
            except Exception as exc:
                raise RuntimeError(
                    "[local_models.speech] 显式 gpu 但 CUDA 不可用，不降级，请调整该配置"
                ) from exc
            melo_device = "cuda:0"
        elif device == "cpu":
            melo_device = "cpu"
        else:
            melo_device = "auto"
        from melo.api import TTS

        _MODEL = TTS(language="ZH", device=melo_device)
    return _MODEL


def _pick_speaker(model) -> int:
    """中文模型的说话人 ID，缺省取第一个。spk2id 是 HParams，只有 keys/values 没有 get。"""
    spk2id = model.hps.data.spk2id
    if "ZH" in spk2id.keys():
        return spk2id["ZH"]
    return next(iter(spk2id.values()), 0)


def _synthesize_sync(text: str, out_path: Path) -> float:
    """合成一段旁白并返回实测时长，在专用线程上执行。"""
    model = _get_model()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    model.tts_to_file(reading.spoken(text), _pick_speaker(model), str(out_path), speed=1.0, quiet=True)
    return quality.duration(out_path)


async def synthesize_one(text: str, out_path: Path) -> float:
    """单段文本合成 wav 并返回实测时长（秒），在专用线程上执行。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_EXECUTOR, _synthesize_sync, text, out_path)


async def warmup() -> None:
    """启动期预加载 MeloTTS 模型（CPU 上约十秒），请求不再承担。"""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_EXECUTOR, _get_model)
