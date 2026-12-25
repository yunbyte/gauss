# Gauss 生产部署（GPU 服务器）

目标：一台带 NVIDIA GPU 的 Linux 服务器。部署根目录为服务器用户的
`~/workspace/apps/gauss`（服务器地址与用户名经 Makefile 变量传入，
不在仓库中留存，见根目录 Makefile 的 `SERVER` / `SERVER_USER` / `APP_DIR`）。

## 拓扑

```
浏览器 ──> nginx :8666
             ├── /      前端静态产物 frontend/dist
             └── /api/  反代 127.0.0.1:8668（uvicorn，systemd 托管）
```

后端以 systemd 服务运行（`gauss.service`），开机自启、崩溃自动重启。
部署目录结构：

```
~/workspace/apps/gauss/
├── backend/        后端代码与虚拟环境(.venv 由 uv sync 生成)
├── dist/           前端构建产物(nginx 托管)
├── bin/uv          uv 命令(服务启动入口)
├── config/
│   ├── config.toml  模型与服务配置
│   └── secrets.json 密钥与代理地址(600,不入库)
├── data/           运行数据(数据库/媒体/知识库)
├── models/         本地模型缓存(huggingface/ paddlex/ nltk_data/)
└── log/            服务日志(gauss.log)
```

## 模型的部署与运行方式

本系统有三类**本地模型**：OCR(PaddleOCR PP-StructureV3,约 1.1G)、
语音(MeloTTS 中文模型)与知识库嵌入模型(bge-base-zh-v1.5,约 0.4G)，
它们都是**权重文件，不是独立服务**：

- **部署**=把权重文件同步到部署目录(`make deploy-models` 完成于 models/
  子目录；嵌入模型权重在 backend/vendor/models/ 下，`deploy-sync` 随
  代码同步，开发机上没有时用
  `uv run python -m scripts.fetch_embedding_model` 下载)，并经 systemd
  单元中的 `HF_HOME` 与 `PADDLE_PDX_CACHE_HOME` 环境变量告知后端缓存
  位置，此外没有任何注册或配置动作
- **启动**=没有单独的模型进程。`gauss.service` 拉起 uvicorn 后端进程后，
  后端在启动预热阶段把三组权重加载进本进程内存常驻（嵌入模型排在
  OCR 与语音之后），此后每次请求直接在进程内推理(各经单线程执行器
  串行执行)。嵌入模型的设备由 `config.toml` 的 `[local_models.knowledge] device` 决定：
  auto=加载时探测空闲显存，够就走 GPU、不足回落 CPU；显存紧张的
  机器可设为 `cpu`（检索单次查询只差十几毫秒）
- **大模型(解题用)**不在本机，走 OpenAI/GLM/通义的云端 API，服务器上
  只有调用代码，没有任何模型权重

因此服务器上只有 `gauss.service` 一个服务、`8668` 一个后端端口；
不需要 vLLM/Ollama 之类的模型服务框架，也就没有对应的拉起与扩容问题。
模型「换新」即重新执行 `make deploy-models` 并重启服务。

## 一次性准备

以下命令在开发机执行（`SERVER` 等变量在 Makefile 顶部，可按需覆盖）。
密钥与代理地址（`deploy/secrets.json`）会由 `make deploy-sync` 同步到服务器
`config/` 目录（文件权限自动收缩为 600），无需单独传输。

```bash
# 1. 服务器上没有 uv 且 GitHub 不通,从开发机拷贝单文件二进制到部署目录
make deploy-tools

# 2. 模型缓存(约 2.7G):服务器访问不了 HuggingFace,直接同步开发机缓存
make deploy-models
```

## 每次发布

开发机上一条命令完成「构建前端 + 同步运行文件 + 重启服务」：

```bash
make deploy-sync        # 构建前端并同步后端代码、dist、config/(密钥)
make deploy-restart     # 重启服务(需要交互输入 sudo 密码)
```

同步内容只包含运行所需文件（后端代码、前端产物、密钥），
开发文件（文档、测试、脚本、部署配置）不进入服务器部署目录。
config.toml 属于「首装模板」：deploy-sync 只在服务器上没有它时才
同步（--ignore-existing），此后的真实环境数值直接在服务器上维护，
不会被发布覆盖；新版本引入新配置节时，代码均以默认值兜底，需要
调整时手动合并进服务器的 config.toml。

## 服务安装(仅首次)

单元与网关配置中的 `__USER__` 占位符由安装命令实时替换为服务器上的部署用户名。
先在开发机把替换后的单元写入本地临时文件并传到服务器：

```bash
sed "s/__USER__/$USER/g" deploy/gauss.service > /tmp/gauss.service
scp /tmp/gauss.service $(SERVER):/tmp/gauss.service
```

然后执行下面这条（会要求输入一次 sudo 密码；安装 libcairo2-dev 供 manim
依赖 pycairo 源码编译使用，nginx 若已装则跳过安装步骤）：

```bash
ssh -t $(SERVER) 'sudo sh -c "apt update && apt install -y libcairo2-dev nginx \
  && cp /tmp/gauss.service /etc/systemd/system/gauss.service \
  && systemctl daemon-reload && systemctl enable gauss.service \
  && cp /tmp/nginx-gauss.conf /etc/nginx/sites-available/gauss.conf \
  && ln -sf /etc/nginx/sites-available/gauss.conf /etc/nginx/sites-enabled/gauss.conf \
  && rm -f /etc/nginx/sites-enabled/default \
  && systemctl enable --now nginx && nginx -t && systemctl reload nginx" \
  && echo 服务与网关已就位'
```

注意：`sed` 与 `ssh -t` 不能直接用管道相连（管道内容会与 tty 输入冲突），
所以先落到本地临时文件再 scp。

后端依赖首次在服务器上安装：`make deploy-sync` 之后在服务器上执行
`cd ~/workspace/apps/gauss/backend && ~/workspace/apps/gauss/bin/uv sync --frozen`
（PyPI 可达，GPU 版 PaddlePaddle 的覆盖安装见下文 GPU 加速节）。

依赖安装完成后启动服务（需要 sudo 密码）：

```bash
ssh -t $(SERVER) "sudo systemctl start gauss.service"
```

## 验证清单

```bash
# API 通:应返回模型清单 JSON
curl -s http://$(SERVER 地址):8666/api/models | head -c 200
# 页面通:应返回 index.html
curl -sI http://$(SERVER 地址):8666/ | head -3
```

浏览器打开 `http://<服务器IP>:8666`，完整走一遍：上传知识文档 → 解题（确认
打字机流式、工具轨迹、引用标记）→ 讲解视频（带语音与字幕成片）。

## 运维命令

```bash
make deploy-logs        # 跟踪部署目录 log/gauss.log
make deploy-restart     # 重启服务
```

服务状态说明：启动时后端会自动预热 OCR 与语音模型（GPU 上约数秒），
预热失败不阻塞启动；重启遗留的渲染任务会被自动标记失败，属预期行为。

## GPU 加速(可选增强)

`uv sync` 按 lock 装的是 CPU 版 PaddlePaddle 与 CPU 版 torch(开发机无 GPU)。
两类本地模型的 GPU 构建各自覆盖安装即可,代码内设备自适应,无需改配置:

```bash
ssh $(SERVER)
cd ~/workspace/apps/gauss/backend
# 语音( torch,PyPI 的 Linux 轮子自带 CUDA,显存约 0.5 GB )
bin/uv pip install "torch==2.15.0" "torchaudio==2.11.1"
# 识别( Paddle,官方 cu126 源;OCR 全产线需约 3 GB 独占显存 )
bin/uv pip uninstall paddlepaddle
bin/uv pip install "paddlepaddle-gpu==3.2.2" \
  --index-url https://www.paddlepaddle.org.cn/packages/stable/cu126/
sudo systemctl restart gauss.service
```

注意三点。其一,服务单元 ExecStart 带 `--no-sync`,启动时不回写环境,
否则 uv 会按 lock 把覆盖安装的 GPU 构建清回 CPU 版;回退 CPU 重新执行
`uv sync --frozen` 即可。其二,设备与显存策略集中在 `deploy/config.toml`
的 `[local_models.ocr]`/`[local_models.speech]` 节:`device` 支持 auto(探测空闲显存,不足回落 CPU,
运行中显存耗尽自动转 CPU)/gpu(显式要求,不足报错不降级)/cpu 三态;
`table_recognition` 开启需空闲显存约 7.8 GB,8 GB 卡建议关闭;
`gpu_memory_limit_mb` 是 paddle 显存池上限,默认值即最低值(表格开
10000/关 4000)。其三,验证用 `nvidia-smi` 观察服务进程的显存占用;
语音在 GPU 上合成速度约翻倍,识别在独占显存下由约 94 秒/张(真题卷)
降至约 3 秒/张。

## 已知约束

- 服务器根分区若空间紧张，服务与模型全部位于 /home 下，不要迁回根分区
- HuggingFace 从服务器不可达，模型只能走缓存同步或 hf-mirror.com
- 端口以实际占用为准：网关 8666、后端 8668（部署前 `ss -tln` 复核）
