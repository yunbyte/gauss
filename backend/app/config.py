"""配置加载。

配置分两个文件，均位于仓库 deploy/ 目录：

- config.toml 存放非机密内容：默认模型、模型清单、各提供商的 base_url、
  本地模型（OCR/语音/知识库嵌入）的设备与显存策略
- secrets.json 存放各提供商的 API Key 与代理地址（proxy_url），部署时单独提供，不入库

提供商可在 config.toml 用 use_proxy = true 标记经代理访问（仅 OpenAI 系需要），
其余提供商一律直连；请求路径不读环境变量里的代理设置，开发机与服务器行为一致。

两个文件的路径可用环境变量 GAUSS_CONFIG 与 GAUSS_SECRETS 覆盖，
默认模型可用环境变量 GAUSS_MODEL 覆盖，便于实验时在命令行切换模型。

接口风格分 chat 与 responses 两种，均走 OpenAI 兼容生态：chat 是
传统的对话补全接口，responses 是新一代接口，推理模型带工具调用
（如 gpt-6.3-astra）只能走它。风格在提供商上声明，模型条目可用
api_style 覆盖；params 是附加到每次请求的额外参数（如
reasoning_effort）。
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

# 仓库根目录，即 backend/ 的上一级
ROOT_DIR = Path(__file__).resolve().parents[2]

# paddle 显存池上限的最低值(MB)，也是缺省值。实测依据：表格识别开启的
# 全产线池峰值约 7.3 GB，关闭后约 3.4 GB，各加余量取整
_OCR_POOL_MIN_TABLE_ON = 10000
_OCR_POOL_MIN_TABLE_OFF = 4000


@dataclass(frozen=True)
class Provider:
    """一个模型提供商的连接信息。"""

    name: str
    base_url: str
    api_key: str = ""
    api_style: str = "chat"
    # true 表示该提供商的请求经代理访问，代理地址取 secrets.json 的 proxy_url
    use_proxy: bool = False


@dataclass(frozen=True)
class ModelEntry:
    """模型别名到提供商与真实模型名的映射。"""

    alias: str
    provider: str
    model: str
    # 空串表示随提供商的 api_style
    api_style: str = ""
    # 附加到每次请求的额外参数，如 reasoning_effort
    params: dict = field(default_factory=dict)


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
        # 代理地址与各提供商的密钥同住 secrets.json，属不入库的私密信息
        self.proxy_url = str(secrets.get("proxy_url", "") or "")
        # 本地模型（OCR/语音/知识库嵌入）的设备策略，见 config.toml 的
        # [local_models] 节说明。配置取值不合法(设备名未知、池上限低于
        # 最低值)不在加载期抛错，记入 *_config_error 由引擎以功能级错误
        # 暴露，不影响服务启动，文字解题等不依赖该引擎的功能照常可用
        local_models = config.get("local_models", {})
        ocr = local_models.get("ocr", {})
        self.ocr_device = str(ocr.get("device", "auto"))
        self.ocr_table_recognition = bool(ocr.get("table_recognition", True))
        limit = ocr.get("gpu_memory_limit_mb")
        self.ocr_config_error = self._check_ocr_config(limit)
        minimum = (
            _OCR_POOL_MIN_TABLE_ON if self.ocr_table_recognition else _OCR_POOL_MIN_TABLE_OFF
        )
        self.ocr_gpu_memory_limit_mb = int(limit) if limit is not None else minimum
        speech = local_models.get("speech", {})
        self.speech_device = str(speech.get("device", "auto"))
        if self.speech_device not in ("auto", "gpu", "cpu"):
            self.speech_config_error = (
                f"[local_models.speech] device 取值 {self.speech_device!r} 无效，"
                "应为 auto/gpu/cpu"
            )
        else:
            self.speech_config_error = None
        # 知识库嵌入模型的设备策略，语义同 [local_models.ocr] 的 device。
        # 配置取值错误同样不抛错，记入 knowledge_config_error 由功能级
        # 错误暴露
        knowledge = local_models.get("knowledge", {})
        self.knowledge_device = str(knowledge.get("device", "auto"))
        if self.knowledge_device not in ("auto", "gpu", "cpu"):
            self.knowledge_config_error = (
                f"[local_models.knowledge] device 取值 {self.knowledge_device!r} 无效，"
                "应为 auto/gpu/cpu"
            )
        else:
            self.knowledge_config_error = None
        self.models: dict[str, ModelEntry] = {
            alias: ModelEntry(
                alias,
                item["provider"],
                item["model"],
                api_style=item.get("api_style", ""),
                params=item.get("params", {}),
            )
            for alias, item in config["models"].items()
        }
        self.providers: dict[str, Provider] = {
            name: Provider(
                name,
                item["base_url"],
                api_key=secrets.get(name, {}).get("api_key", ""),
                api_style=item.get("api_style", "chat"),
                use_proxy=item.get("use_proxy", False),
            )
            for name, item in config["providers"].items()
        }

    def _check_ocr_config(self, limit) -> str | None:
        """校验 [local_models.ocr] 取值，返回错误说明或 None。cpu 形态不用显存池，跳过下限校验。"""
        if self.ocr_device not in ("auto", "gpu", "cpu"):
            return (
                f"[local_models.ocr] device 取值 {self.ocr_device!r} 无效，应为 auto/gpu/cpu"
            )
        if self.ocr_device != "cpu" and limit is not None:
            minimum = (
                _OCR_POOL_MIN_TABLE_ON if self.ocr_table_recognition else _OCR_POOL_MIN_TABLE_OFF
            )
            if int(limit) < minimum:
                state = "开启" if self.ocr_table_recognition else "关闭"
                return (
                    f"[local_models.ocr] gpu_memory_limit_mb={limit} 低于{state}表格识别时的"
                    f"最低值 {minimum}，请调大上限或关闭表格识别"
                )
        return None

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

    def route(self, alias: str | None = None) -> tuple[str, dict]:
        """按别名解析接口风格与附加参数，别名未知时按 chat 空参数兜底。

        与 resolve 不同，这里不因缺密钥等配置问题抛错，调用方紧跟着
        的取客户端动作自会报出真正的原因。
        """
        name = alias or self.default_model
        entry = self.models.get(name)
        if entry is None:
            return "chat", {}
        provider = self.providers.get(entry.provider)
        if provider is None:
            return "chat", {}
        style = entry.api_style or provider.api_style
        return style, dict(entry.params)

    def provider_status(self) -> dict[str, bool]:
        """各提供商的密钥配置状态，供健康检查展示。"""
        return {name: bool(p.api_key) for name, p in self.providers.items()}


def load_settings() -> Settings:
    """按环境变量指定的路径加载配置，缺省路径在仓库根目录。"""
    config_path = Path(os.environ.get("GAUSS_CONFIG") or ROOT_DIR / "deploy" / "config.toml")
    secrets_path = Path(os.environ.get("GAUSS_SECRETS") or ROOT_DIR / "deploy" / "secrets.json")
    return Settings(config_path, secrets_path)


settings = load_settings()
