"""配置加载。

配置分两个文件，均位于仓库根目录：

- config.toml 存放非机密内容：默认模型、模型清单、各提供商的 base_url
- secrets.json 存放各提供商的 API Key，部署时单独提供，不入库

两个文件的路径可用环境变量 GAUSS_CONFIG 与 GAUSS_SECRETS 覆盖，
默认模型可用环境变量 GAUSS_MODEL 覆盖，便于实验时在命令行切换模型。
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

# 仓库根目录，即 backend/ 的上一级
ROOT_DIR = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Provider:
    """一个模型提供商的连接信息。"""

    name: str
    base_url: str
    api_key: str = ""


@dataclass(frozen=True)
class ModelEntry:
    """模型别名到提供商与真实模型名的映射。"""

    alias: str
    provider: str
    model: str


class Settings:
    """全局配置。模块级单例 settings 持有唯一实例，测试时可直接构造新实例。"""

    def __init__(self, config_path: Path, secrets_path: Path):
        self.config_path = config_path
        self.secrets_path = secrets_path
        with config_path.open("rb") as f:
            config = tomllib.load(f)
        secrets = {}
        if secrets_path.exists():
            secrets = json.loads(secrets_path.read_text(encoding="utf-8"))

        self.default_model = os.environ.get("GAUSS_MODEL", config["default_model"])
        self.models: dict[str, ModelEntry] = {
            alias: ModelEntry(alias, item["provider"], item["model"])
            for alias, item in config["models"].items()
        }
        self.providers: dict[str, Provider] = {
            name: Provider(
                name,
                item["base_url"],
                api_key=secrets.get(name, {}).get("api_key", ""),
            )
            for name, item in config["providers"].items()
        }

    def resolve(self, alias: str | None = None) -> tuple[Provider, str]:
        """按别名解析出提供商与真实模型名，别名缺省时使用默认模型。"""
        name = alias or self.default_model
        entry = self.models.get(name)
        if entry is None:
            raise ValueError(f"未定义的模型别名 {name}，请在 config.toml 的 models 中配置")
        provider = self.providers.get(entry.provider)
        if provider is None:
            raise ValueError(
                f"模型 {entry.alias} 引用的提供商 {entry.provider} 未在 config.toml 中定义"
            )
        if not provider.api_key:
            raise ValueError(f"提供商 {provider.name} 缺少 API Key，请在 secrets.json 中配置")
        return provider, entry.model

    def provider_status(self) -> dict[str, bool]:
        """各提供商的密钥配置状态，供健康检查展示。"""
        return {name: bool(p.api_key) for name, p in self.providers.items()}


def load_settings() -> Settings:
    """按环境变量指定的路径加载配置，缺省路径在仓库根目录。"""
    config_path = Path(os.environ.get("GAUSS_CONFIG") or ROOT_DIR / "config.toml")
    secrets_path = Path(os.environ.get("GAUSS_SECRETS") or ROOT_DIR / "secrets.json")
    return Settings(config_path, secrets_path)


settings = load_settings()
