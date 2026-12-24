"""配音质量检测：识别满幅宽频的失真信号，用于主音轨出片前的把关。

正常语音的能量九成五在 1kHz 以下、窗级响度有上限；失真信号（样本
错位、削波失控）响度高出数倍且近半能量落在 3kHz 以上。检测只看落盘
的 wav，不依赖模型：按 0.5 秒窗算响度与高频能量占比。

判据有两条。响度判据是主力；高频判据只对已经比较响的窗生效，
因为停顿带呼吸的窗响度虽低、高频占比却可以很高（实测响度
0.05~0.07 的停顿窗高频占比到 0.85），地板定低了会把它们当成失真。

阈值按实测标定。干净语音共约九千个非静音窗：响度最大 0.145，响度
不低于 0.12 的窗高频占比最大 0.05。失真样本共五百余个响窗（均为
样本错位的音频）：响度最小 0.25、高频占比中位 0.83。两条判据各自
与干净语音之间都有明显间隔。
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

WINDOW_SECONDS = 0.5
# 响度判据：达到即为失真
LOUD_RMS = 0.20
# 高频判据：窗响度与高频占比同时达到
HF_FLOOR_RMS = 0.15
HF_RATIO = 0.5
HF_CUTOFF_HZ = 3000.0


def read_wav(path: Path):
    """读 16 位 PCM wav，返回 (参数, 归一化单声道样本)。"""
    with wave.open(str(path), "rb") as audio:
        params = audio.getparams()
        raw = audio.readframes(audio.getnframes())
    if params.sampwidth != 2:
        raise ValueError(f"仅支持 16 位 PCM，实际每样本 {params.sampwidth} 字节")
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768
    if params.nchannels > 1:
        samples = samples.reshape(-1, params.nchannels).mean(axis=1)
    return params, samples


def _frame_stats(frames: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray]:
    """逐窗响度与 3kHz 以上能量占比。"""
    rms = np.sqrt((frames**2).mean(axis=1))
    spectrum = np.abs(np.fft.rfft(frames * np.hanning(frames.shape[1]), axis=1)) ** 2
    high = np.fft.rfftfreq(frames.shape[1], 1 / rate) >= HF_CUTOFF_HZ
    ratio = spectrum[:, high].sum(axis=1) / (spectrum.sum(axis=1) + 1e-12)
    return rms, ratio


def noisy_spans(path: Path) -> list[tuple[float, float]]:
    """检出失真时间段 [(起, 止), ...]，按秒，相邻窗合并。无失真返回空表。"""
    params, samples = read_wav(path)
    size = int(params.framerate * WINDOW_SECONDS)
    if len(samples) < size:
        return []
    count = len(samples) // size
    rms, ratio = _frame_stats(samples[: count * size].reshape(count, size), params.framerate)
    noisy = (rms >= LOUD_RMS) | ((rms >= HF_FLOOR_RMS) & (ratio >= HF_RATIO))
    spans: list[tuple[float, float]] = []
    for index in np.flatnonzero(noisy):
        start = index * WINDOW_SECONDS
        if spans and abs(spans[-1][1] - start) < 1e-6:
            spans[-1] = (spans[-1][0], start + WINDOW_SECONDS)
        else:
            spans.append((start, start + WINDOW_SECONDS))
    return spans


def duration(path: Path) -> float:
    """wav 时长（帧数/采样率）。"""
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() / audio.getframerate()
