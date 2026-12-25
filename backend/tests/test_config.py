"""配置加载测试。"""

import json

from app.config import Settings


def _write_config(path):
    path.write_text(
        """\
default_model = "m1"

[models.m1]
provider = "p1"
model = "real-m1"

[models.m2]
provider = "p2"
model = "real-m2"

[providers.p1]
base_url = "https://p1.example/v1"

[providers.p2]
base_url = "https://p2.example/v1"
use_proxy = true

[local_models.ocr]
table_recognition = true
""",
        encoding="utf-8",
    )


def _write_secrets(path):
    path.write_text(
        json.dumps({"p1": {"api_key": "key-p1"}, "proxy_url": "http://proxy.example:7890"}),
        encoding="utf-8",
    )


def test_secrets_merge_and_env_override(tmp_path, monkeypatch):
    config_path = tmp_path / "config.toml"
    secrets_path = tmp_path / "secrets.json"
    _write_config(config_path)
    _write_secrets(secrets_path)

    monkeypatch.setenv("GAUSS_MODEL", "m2")
    settings = Settings(config_path, secrets_path)

    # 环境变量覆盖默认模型
    assert settings.default_model == "m2"
    # 密钥来自 secrets.json 并与提供商正确关联
    provider, model = settings.resolve("m1")
    assert (provider.name, provider.api_key, model) == ("p1", "key-p1", "real-m1")
    # 代理地址来自 secrets.json，use_proxy 标记只在打了标记的提供商上生效
    assert settings.proxy_url == "http://proxy.example:7890"
    assert (settings.providers["p1"].use_proxy, settings.providers["p2"].use_proxy) == (False, True)
    # OCR 表格开关与设备策略来自 [local_models.ocr] 节;池上限缺省取表格开的最低值
    assert (settings.ocr_device, settings.ocr_table_recognition) == ("auto", True)
    assert settings.ocr_gpu_memory_limit_mb == 10000
    assert settings.ocr_config_error is None
    assert settings.speech_device == "auto"
    # 未配置密钥的提供商在解析时报出明确错误
    try:
        settings.resolve("m2")
        raise AssertionError("应当抛出缺少密钥的错误")
    except ValueError as exc:
        assert "API Key" in str(exc)


def test_ocr_speech_device_validation(tmp_path):
    """设备与池上限的取值校验:错误记入 *_config_error 而非加载期抛错。"""
    _write_config(tmp_path / "bad.toml")
    (tmp_path / "bad.toml").write_text(
        (tmp_path / "bad.toml").read_text(encoding="utf-8").replace(
            '[local_models.ocr]\ntable_recognition = true',
            '[local_models.ocr]\ndevice = "gpu"\ntable_recognition = true\ngpu_memory_limit_mb = 3000',
        ).replace(
            '[providers.p1]\nbase_url = "https://p1.example/v1"',
            '[providers.p1]\nbase_url = "https://p1.example/v1"'
            '\n\n[local_models.speech]\ndevice = "cuda"',
        ),
        encoding="utf-8",
    )
    bad = Settings(tmp_path / "bad.toml", tmp_path / "missing-secrets.json")
    assert "gpu_memory_limit_mb" in bad.ocr_config_error and "最低值" in bad.ocr_config_error
    assert "device" in bad.speech_config_error
    # [local_models.knowledge] 未配置时默认 auto，取值错误同样记入 knowledge_config_error
    assert bad.knowledge_device == "auto" and bad.knowledge_config_error is None
    (tmp_path / "bad.toml").write_text(
        (tmp_path / "bad.toml").read_text(encoding="utf-8").replace(
            '[local_models.speech]\ndevice = "cuda"',
            '[local_models.speech]\ndevice = "cuda"\n\n[local_models.knowledge]\ndevice = "npu"',
        ),
        encoding="utf-8",
    )
    bad_kb = Settings(tmp_path / "bad.toml", tmp_path / "missing-secrets.json")
    assert "device" in bad_kb.knowledge_config_error
    assert "[local_models.knowledge]" in bad_kb.knowledge_config_error

    _write_config(tmp_path / "cpu.toml")
    (tmp_path / "cpu.toml").write_text(
        (tmp_path / "cpu.toml").read_text(encoding="utf-8").replace(
            '[local_models.ocr]\ntable_recognition = true',
            '[local_models.ocr]\ndevice = "cpu"\ntable_recognition = true\ngpu_memory_limit_mb = 100',
        ),
        encoding="utf-8",
    )
    cpu = Settings(tmp_path / "cpu.toml", tmp_path / "missing-secrets.json")
    # cpu 形态不用显存池,低上限被忽略不算配置错误
    assert cpu.ocr_config_error is None
    assert cpu.ocr_gpu_memory_limit_mb == 100
