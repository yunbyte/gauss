# gauss

基于多模态大模型与 OCR 的中学数学题解答智能体系统。

用户通过聊天窗口输入文字、图片或屏幕截图提交中学数学题，系统先用 OCR 把图片中的文字与公式转成 Markdown 与 LaTeX，再连同原图一起交给多模态大模型，在工具调用与答案自检循环中完成求解，输出解题思路、步骤与答案，并支持生成语音讲解与 Manim 动画视频。

## 目录结构

- `backend/`：后端服务，Python 3.12 + FastAPI
- `frontend/`：前端应用，Vue 3 + TypeScript + Vite
- `docs/`：项目文档
- `data/samples/`：测试样例图片
- `data/media/`、`data/db/`：运行时生成的媒体文件与数据库，不入库
