"""测试环境准备：数据目录指到一次性临时目录，配置换成内置合成配置。

必须在任何 app.* 导入之前执行：store.db 在导入时读取 GAUSS_DATA，
config.settings 在 app 模块导入链上被首次绑定。合成配置让测试与仓库
deploy/config.toml 解耦——真实配置调整默认模型或接口风格时，测试不受影响。
"""

import json
import os
import tempfile
from pathlib import Path

os.environ.setdefault("GAUSS_DATA", tempfile.mkdtemp(prefix="gauss-test-data-"))
# 测试默认不加载真实嵌入模型（权重不在测试环境保证存在）；需要向量
# 的用例自行 monkeypatch embedder 或直接给 db.search_kb_chunks 传向量
os.environ.setdefault("GAUSS_EMBED", "0")

_cfg_dir = Path(tempfile.mkdtemp(prefix="gauss-test-cfg-"))
(_cfg_dir / "config.toml").write_text(
    'default_model = "test-chat"\n'
    '\n'
    '[models."test-chat"]\n'
    'provider = "test-provider"\n'
    'model = "test-model"\n'
    '\n'
    '[providers.test-provider]\n'
    'base_url = "https://test.example/v1"\n',
    encoding="utf-8",
)
(_cfg_dir / "secrets.json").write_text(
    json.dumps({"test-provider": {"api_key": "test-key"}}), encoding="utf-8"
)

import app.config as _app_config

_app_config.settings = _app_config.Settings(
    _cfg_dir / "config.toml", _cfg_dir / "secrets.json"
)
