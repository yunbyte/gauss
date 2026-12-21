# gauss

基于多模态大模型与 OCR 的中学数学题解答智能体系统。

用户通过聊天窗口输入文字、图片或屏幕截图提交中学数学题，系统先用 OCR 把图片中的文字与公式转成 Markdown 与 LaTeX，再连同原图一起交给多模态大模型，在工具调用与答案自检循环中完成求解，输出解题思路、步骤与答案，并支持生成语音讲解与 Manim 动画视频。

## 目录结构

- `backend/`：后端服务，Python 3.12 + FastAPI
- `frontend/`：前端应用，Vue 3 + TypeScript + Vite
- `docs/`：项目文档
- `data/samples/`：测试样例图片
- `data/media/`、`data/db/`：运行时生成的媒体文件与数据库，不入库

## 开发启动

后端（Python 3.12，依赖由 uv 管理，在 backend/ 目录执行）：

```bash
uv sync                                 # 首次或依赖变更后
uv run uvicorn app.main:app --reload
```

前端（在 frontend/ 目录执行）：

```bash
npm install     # 首次
npm run dev
```

健康检查（本机配置了 HTTP 代理，访问本机服务需要 --noproxy）：

```bash
curl --noproxy '*' http://127.0.0.1:8000/healthz
```

## 模型配置

根目录 config.json 定义默认模型、模型别名与各提供商 base_url；密钥在部署时经根目录 secrets.json 单独提供，模板见 secrets.example.json。环境变量 GAUSS_MODEL 可临时覆盖默认模型。连通性验证在 backend/ 目录执行 `uv run python -m scripts.llm_ping`。
