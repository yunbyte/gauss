"""配音质量检测与合成引擎的测试：失真判据、错位检出与单段合成。

不调真实模型：wav 用合成波形构造，模型用按调用写文件的桩替换。
"""

import asyncio
import math
import struct
import wave
from types import SimpleNamespace

import pytest

from app.tts import engine, quality, reading

RATE = 22050


def _write(path, seconds, tone=None, noise=None):
    """构造测试 wav。tone 为 (频率, 幅度, 每秒通断次数)，noise 为白噪幅度。"""
    samples = []
    for i in range(int(seconds * RATE)):
        value = 0.0
        if tone:
            freq, amp, bursts = tone
            gate = 1.0 if (i * bursts // RATE) % 2 == 0 else 0.0
            value += amp * gate * math.sin(2 * math.pi * freq * i / RATE)
        if noise:
            value += noise * (1 - 2 * (((i * 1103515245 + 12345) >> 16) & 0x7FFF) / 0x7FFF)
        samples.append(max(-32768, min(32767, int(value * 32767))))
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(RATE)
        audio.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return path


def speech(path, seconds=3.0):
    """正常语音的替身：低频、有停顿、响度适中。"""
    return _write(path, seconds, tone=(180, 0.25, 3))


def loud_noise(path, seconds=3.0):
    """满幅宽频噪音。"""
    return _write(path, seconds, noise=0.95)


# ---------- 质量检测 ----------


def test_speech_has_no_distortion(tmp_path):
    assert quality.noisy_spans(speech(tmp_path / "a.wav")) == []


def test_loud_noise_detected(tmp_path):
    spans = quality.noisy_spans(loud_noise(tmp_path / "n.wav"))
    assert spans and spans[0][0] == 0.0 and spans[-1][1] == pytest.approx(3.0)


def test_quiet_hiss_is_not_distortion(tmp_path):
    """低响度的高频成分不判失真：静音与停顿带呼吸的窗都在地板以下。

    回归用例：真实语音里停顿带呼吸的半秒窗响度 0.05~0.07、高频占比
    可到 0.85，高频判据的地板定低了会把它们误判成失真。
    """
    assert quality.noisy_spans(_write(tmp_path / "h0.wav", 2.0, noise=0.002)) == []
    assert quality.noisy_spans(_write(tmp_path / "h1.wav", 2.0, noise=0.10)) == []
    assert quality.noisy_spans(_write(tmp_path / "h2.wav", 2.0, noise=0.20)) == []


def test_moderate_high_frequency_noise_detected(tmp_path):
    """响度未到响度判据、但已比较响且高频占主导的输出同样判失真。"""
    assert quality.noisy_spans(_write(tmp_path / "m.wav", 2.0, noise=0.28))


def test_misaligned_samples_detected(tmp_path):
    """样本错位半个字节的语音等同满幅噪音，必须被判失真。

    回归用例：主音轨拼装曾因补静音少一个字节，自某段起每个样本都
    错开半个字节，听感是持续到结尾的满幅噪音。
    """
    path = speech(tmp_path / "s.wav")
    with wave.open(str(path), "rb") as audio:
        params = audio.getparams()
        raw = audio.readframes(audio.getnframes())
    # 整体后移一个字节，末尾丢掉不满一帧的尾巴
    with wave.open(str(path), "wb") as audio:
        audio.setparams(params)
        audio.writeframes(b"\x00" + raw[: len(raw) - 2])
    # 丢帧后最后一个半秒窗不满，不参与判定
    assert quality.noisy_spans(path) == [(0.0, 2.5)]


# ---------- 合成引擎 ----------


class FakeModel:
    """按文本长度写定长 wav 的模型桩，并记录调用参数。"""

    def __init__(self):
        self.calls = []
        self.hps = SimpleNamespace(data=SimpleNamespace(spk2id={"EN": 0, "ZH": 1}))

    def tts_to_file(self, text, speaker, path, speed, quiet):
        self.calls.append((text, speaker, speed))
        _write(path, 1.0 + 0.1 * len(text), tone=(180, 0.25, 3))


def test_synthesize_one_writes_wav(monkeypatch, tmp_path):
    """一段文本合成一个 wav：取中文说话人、原速，返回实测时长。"""
    model = FakeModel()
    monkeypatch.setattr(engine, "_MODEL", model)
    out = tmp_path / "seg.wav"
    duration = asyncio.run(engine.synthesize_one("十个字的测试文本", out))
    assert model.calls == [("十个字的测试文本", 1, 1.0)]
    assert duration == pytest.approx(1.8, abs=1 / RATE)
    assert quality.noisy_spans(out) == []


def test_synthesize_reads_labels_letter_by_letter(monkeypatch, tmp_path):
    """送去合成的是规整后的朗读文本：字母逐个读，独立的 A 读字母音。"""
    model = FakeModel()
    monkeypatch.setattr(engine, "_MODEL", model)
    asyncio.run(engine.synthesize_one("过顶点 A 作直线 DE", tmp_path / "seg.wav"))
    assert model.calls[0][0] == "过顶点 ay 作直线 D E"


# ---------- 朗读文本规整 ----------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # 名称里的字母逐个读，独立的 A 读字母音
        ("角 BAC 和角 ABC", "角 B ay C 和角 ay B C"),
        ("三角形 ABC，直线 DE 平行于 BC", "三角形 ay B C，直线 D E 平行于 B C"),
        ("过顶点 A 作直线，点 a 在 x 轴上", "过顶点 ay 作直线，点 ay 在 x 轴上"),
        # 连写的乘积同样拆开，函数名整体读
        ("a 方减 2ab 加 b 方", "ay 方减 2ay b 加 b 方"),
        ("y 等于 kx 加 4", "y 等于 k x 加 4"),
        ("sin A 加 cos x", "sin ay 加 cos x"),
        # 合成前端会丢掉不出声的符号换成中文读法
        ("2x + 3 等于 -12x", "2x 加 3 等于 负 12x"),
        ("过点 (3, -1)，2(t - 1) + 3", "过点 (3, 负 1)，2(t 减 1) 加 3"),
        ("涨价 10%，现价是原价的 80%", "涨价 百分之 10，现价是原价的 百分之 80"),
        ("4x² 减 12x，a 的 n 次方写成 aⁿ", "4x 的平方 减 12x，ay 的 n 次方写成 ay 的 n 次方"),
        ("x₁ 等于 x₂，方程 ① 加方程 ②", "x1 等于 x2，方程 一 加方程 二"),
        ("x ≥ 2，且 3 × 4 ≠ 11", "x 大于等于 2，且 3 乘 4 不等于 11"),
        ("∠BAC=∠ABC，DE∥BC", "角 B ay C 等于 角 ay B C，D E 平行于 B C"),
        # 小数点前端不出声，换成中文读法：整数按数值、小数逐位
        ("解得 x=3.1", "解得 x 等于 三点一"),
        ("答案是 0.5", "答案是 零点五"),
        ("圆周率约 3.14", "圆周率约 三点一四"),
        ("身高 12.25 米", "身高 十二点二五 米"),
        ("3.10 保留一位小数是 3.1", "三点一零 保留一位小数是 三点一"),
        # 百分号与小数组合
        ("增长了 3.5%", "增长了 百分之 三点五"),
        # 负号与小数组合
        ("气温是 -0.5 度", "气温是 负 零点五 度"),
        # 整数与小数点无关，保持原样
        ("一共 320 人", "一共 320 人"),
    ],
)
def test_reading_spoken(text, expected):
    assert reading.spoken(text) == expected
