"""语音合成引擎：口播稿分段转单个 wav 文件。

MeloTTS 中文模型，CPU 推理，懒加载并钉在单线程执行器上（与 OCR
同款模式，模型加载与推理都不允许跨线程并发）。分段音频按序拼接，
段间插 0.4 秒静音，产物是单个 wav。
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.store.db import MEDIA_DIR
from app.store.similarity import content_hash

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

# 生成音频的输出目录，文件名即幂等键（{答案内容哈希}.wav）
SPEECH_DIR = MEDIA_DIR / "speech"
SEGMENT_PAUSE_SECONDS = 0.4


def speech_file_for(text: str) -> tuple[Path, str]:
    """按答案文本的内容哈希定位音频文件，返回 (路径, 访问地址)。"""
    digest = content_hash(text)
    return SPEECH_DIR / f"{digest}.wav", f"/api/media/speech/{digest}.wav"

_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts-engine")
_MODEL = None


def _get_model():
    """懒加载 MeloTTS 中文模型。首次调用触发 HuggingFace 模型下载。"""
    global _MODEL
    if _MODEL is None:
        from melo.api import TTS

        _MODEL = TTS(language="ZH", device="cpu")
    return _MODEL


def _pick_speaker(model) -> int:
    """中文模型的说话人 ID，缺省取第一个。spk2id 是 HParams，只有 keys/values 没有 get。"""
    spk2id = model.hps.data.spk2id
    if "ZH" in spk2id.keys():
        return spk2id["ZH"]
    return next(iter(spk2id.values()), 0)


def _concat_wav(parts: list[Path], out_path: Path) -> None:
    """等参数 wav 拼接，段间插静音。"""
    silence_frames = 0
    with wave.open(str(parts[0]), "rb") as first:
        params = first.getparams()
        silence_frames = int(params.framerate * SEGMENT_PAUSE_SECONDS)
    silence = b"\x00" * (silence_frames * params.sampwidth * params.nchannels)
    with wave.open(str(out_path), "wb") as out:
        out.setparams(params)
        for index, part in enumerate(parts):
            if index > 0:
                out.writeframes(silence)
            with wave.open(str(part), "rb") as src:
                out.writeframes(src.readframes(src.getnframes()))


def _synthesize_sync(segments: list[str], out_path: Path) -> None:
    model = _get_model()
    speaker = _pick_speaker(model)
    SPEECH_DIR.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="gauss-tts-") as tmp:
        for index, segment in enumerate(segments):
            if not segment.strip():
                continue
            part_path = Path(tmp) / f"{index}.wav"
            model.tts_to_file(segment, speaker, str(part_path), speed=1.0)
            parts.append(part_path)
        if not parts:
            raise ValueError("没有可合成的口播段落")
        _concat_wav(parts, out_path)


async def synthesize(segments: list[str], out_path: Path) -> None:
    """口播稿分段合成并拼接为一个 wav，在专用线程上执行。"""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_EXECUTOR, _synthesize_sync, segments, out_path)


async def warmup() -> None:
    """启动期预加载 MeloTTS 模型（首次加载约 30 秒），请求不再承担。"""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_EXECUTOR, _get_model)
