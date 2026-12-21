"""配置加载测试。"""

import json

from app.config import Settings


def _write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_secrets_merge_and_env_override(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    secrets_path = tmp_path / "secrets.json"
    _write(
        config_path,
        {
            "default_model": "m1",
            "models": {
                "m1": {"provider": "p1", "model": "real-m1"},
                "m2": {"provider": "p2", "model": "real-m2"},
            },
            "providers": {
                "p1": {"base_url": "https://p1.example/v1"},
                "p2": {"base_url": "https://p2.example/v1"},
            },
        },
    )
    _write(secrets_path, {"p1": {"api_key": "key-p1"}})

    monkeypatch.setenv("GAUSS_MODEL", "m2")
    settings = Settings(config_path, secrets_path)

    # 环境变量覆盖默认模型
    assert settings.default_model == "m2"
    # 密钥来自 secrets.json 并与提供商正确关联
    provider, model = settings.resolve("m1")
    assert (provider.name, provider.api_key, model) == ("p1", "key-p1", "real-m1")
    # 未配置密钥的提供商在解析时报出明确错误
    try:
        settings.resolve("m2")
        raise AssertionError("应当抛出缺少密钥的错误")
    except ValueError as exc:
        assert "API Key" in str(exc)
