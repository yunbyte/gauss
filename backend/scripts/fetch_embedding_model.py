"""知识库嵌入模型权重下载：bge-base-zh-v1.5 落到 backend/vendor/models/。

用法（backend/ 目录下）：
    uv run python -m scripts.fetch_embedding_model

默认走 hf-mirror.com 公益镜像（国内直连可达），不走系统代理；目标目录
已被 .gitignore 排除，权重约 409MB。目录已存在且含权重文件时跳过。
"""

from __future__ import annotations

from pathlib import Path

# repo id 与目录名一致；只取推理需要的 5 个文件
REPO_ID = "BAAI/bge-base-zh-v1.5"
ALLOW = ["config.json", "pytorch_model.bin", "special_tokens_map.json", "tokenizer_config.json", "vocab.txt"]
TARGET = Path(__file__).resolve().parents[2] / "vendor" / "models" / "bge-base-zh-v1.5"
MIRROR = "https://hf-mirror.com"


def main() -> None:
    marker = TARGET / "pytorch_model.bin"
    if marker.exists() and marker.stat().st_size > 300_000_000:
        print(f"权重已存在，跳过：{TARGET}")
        return
    TARGET.mkdir(parents=True, exist_ok=True)
    # 直连镜像：本机若配了全局代理，hf-mirror 走代理反而挂死
    import os

    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        os.environ.pop(var, None)
    from huggingface_hub import hf_hub_download

    for filename in ALLOW:
        print(f"下载 {filename} ……", flush=True)
        path = hf_hub_download(REPO_ID, filename, endpoint=MIRROR)
        dest = TARGET / filename
        if Path(path).resolve() != dest.resolve():
            dest.write_bytes(Path(path).read_bytes())
        print(f"  → {dest}")
    print("完成。")


if __name__ == "__main__":
    main()
