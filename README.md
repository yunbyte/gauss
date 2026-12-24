# gauss

基于多模态大模型与 OCR 的中学数学题解答智能体系统。

用户通过聊天窗口输入文字、图片或屏幕截图提交中学数学题，系统先用 OCR 把图片中的文字与公式转成 Markdown 与 LaTeX，再连同原图一起交给多模态大模型，在工具调用与答案自检循环中完成求解，输出解题思路、步骤与答案，并支持一键生成带语音与字幕的讲题视频。

## 目录结构

- `backend/`：后端服务，Python 3.12 + FastAPI
- `frontend/`：前端应用，Vue 3 + TypeScript + Vite
- `docs/`：项目文档
- `data/samples/`：测试样例图片与中考试卷样例（`papers/` 下 9 套试卷及答案，来源见该目录 README）
- `data/media/`、`data/db/`：运行时生成的媒体文件与数据库，不入库

## 开发启动

一键启动前后端（首次使用先在 backend/ 执行 uv sync、frontend/ 执行 npm install）：

```bash
bash scripts/dev.sh
```

也可分别启动。后端（Python 3.12，依赖由 uv 管理，在 backend/ 目录执行）：

```bash
uv sync                                          # 首次或依赖变更后
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

前端（在 frontend/ 目录执行）：

```bash
npm install     # 首次
npm run dev -- --host 0.0.0.0 --port 5173
```

`--host 0.0.0.0` 让服务监听全部网卡，局域网内可用 http://<机器IP>:5173 访问；只在机器本机使用时可省略该参数。

健康检查（本机配置了 HTTP 代理，访问本机服务需要 --noproxy）：

```bash
curl --noproxy '*' http://127.0.0.1:8000/healthz
```

## 模型配置

deploy/config.toml 定义默认模型、模型别名与各提供商 base_url；密钥与代理地址在部署时经 deploy/secrets.json 单独提供，模板见 deploy/secrets.example.json。环境变量 GAUSS_MODEL 可临时覆盖默认模型。连通性验证在 backend/ 目录执行 `uv run python -m scripts.llm_ping`。

## 功能与评测

- 对话按会话组织：侧栏切换历史会话，刷新页面自动恢复最近会话；数据在 data/db/，消息图片与讲解音频在 data/media/（均不入库）
- 解题智能体挂载三个 SymPy 工具（计算器、方程求解、回代验算），数值计算与解的验算经工具完成，调用轨迹在气泡内可见
- 解答支持一键生成讲题视频：分镜（旁白/板书/图形三层）→ 逐段 MeloTTS 配音（实测时长即音频时钟）→ Manim 固定模板渲染 → 字幕烧录 → ffmpeg 嵌音合成（854×480@15fps）；模板失败自动降级幻灯片保底，永远出片；依赖系统 ffmpeg 与中文字体
- 正确率评测在 backend/ 目录执行 `uv run python -m scripts.eval_accuracy -c <模型别名>`，题目集为 data/problems-m3.jsonl，报告落 data/experiments/
