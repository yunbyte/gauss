# Gauss 开发与部署命令。
# 部署目标服务器的地址不在仓库中留存,通过环境或命令行传入:
#   make deploy-sync SERVER=<服务器别名或IP>
SERVER ?= s-t1
SERVER_USER ?= $(USER)
APP_DIR ?= ~/workspace/apps/gauss
UV ?= $(HOME)/.local/bin/uv

.PHONY: help install dev backend frontend build check test clean \
        deploy-sync deploy-models deploy-tools deploy-restart deploy-logs

help:
	@grep -E "^## " $(MAKEFILE_LIST) | sed "s/^## /  /"

## 安装前后端依赖(按 uv.lock 精确版本)
install:
	cd backend && $(UV) sync --frozen
	cd frontend && npm install

## 本地一键开发:后端 :8000 + 前端 :5173,Ctrl-C 同时退出
dev:
	bash scripts/dev.sh

## 仅启动后端 :8000
backend:
	cd backend && $(UV) run uvicorn app.main:app --host 0.0.0.0 --port 8000

## 仅启动前端 :5173
frontend:
	cd frontend && npm run dev

## 构建前端产物到 frontend/dist
build:
	cd frontend && npm run build

## 前端类型检查与 lint
check:
	cd frontend && npm run type-check && npm run lint

## 后端测试
test:
	cd backend && $(UV) run pytest -q

## 清理构建产物
clean:
	rm -rf frontend/dist
	find . -name "__pycache__" -type d -prune -exec rm -rf {} +

## 同步运行所需文件到服务器(自动先构建前端;后端代码/前端产物/配置/密钥)
deploy-sync: build
	ssh $(SERVER) "mkdir -p $(APP_DIR)/backend $(APP_DIR)/dist $(APP_DIR)/config \
	  $(APP_DIR)/bin $(APP_DIR)/log $(APP_DIR)/data $(APP_DIR)/models"
	rsync -az --delete \
	  --exclude .venv --exclude tests --exclude scripts \
	  --exclude .pytest_cache \
	  --exclude __pycache__ --exclude "*.pyc" \
	  backend/ $(SERVER):$(APP_DIR)/backend/
	rsync -az --delete frontend/dist/ $(SERVER):$(APP_DIR)/dist/
	rsync -az --ignore-existing deploy/config.toml $(SERVER):$(APP_DIR)/config/config.toml
	rsync -az deploy/secrets.json $(SERVER):$(APP_DIR)/config/secrets.json
	ssh $(SERVER) "chmod 600 $(APP_DIR)/config/secrets.json"

## 同步模型缓存到服务器部署目录的 models/ 子目录(HuggingFace + PaddleX + NLTK)
deploy-models:
	ssh $(SERVER) "mkdir -p $(APP_DIR)/models/huggingface $(APP_DIR)/models/paddlex $(APP_DIR)/models/nltk_data"
	rsync -az $(HOME)/.cache/huggingface/ $(SERVER):$(APP_DIR)/models/huggingface/
	rsync -az $(HOME)/.paddlex/ $(SERVER):$(APP_DIR)/models/paddlex/
	rsync -az $(HOME)/nltk_data/ $(SERVER):$(APP_DIR)/models/nltk_data/

## 同步 uv 命令到服务器部署目录的 bin/ 子目录
deploy-tools:
	ssh $(SERVER) "mkdir -p $(APP_DIR)/bin"
	rsync -az $(UV) $(SERVER):$(APP_DIR)/bin/uv

## 重启服务器上的 gauss 服务(sudo 需要交互输密码)
deploy-restart:
	ssh -t $(SERVER) "sudo systemctl restart gauss.service \
	  && systemctl is-active gauss.service"

## 跟踪服务器上的服务日志
deploy-logs:
	ssh $(SERVER) "tail -n 100 -f $(APP_DIR)/log/gauss.log"

## 首次安装:替换占位符后安装 systemd 单元与 nginx 站点(需交互输入 sudo 密码)
deploy-install:
	sed -e "s/__USER__/$$USER/g" deploy/gauss.service > /tmp/gauss.service
	sed -e "s/__USER__/$$USER/g" deploy/nginx-gauss.conf > /tmp/nginx-gauss.conf
	scp -q /tmp/gauss.service /tmp/nginx-gauss.conf $(SERVER):/tmp/
	ssh -t $(SERVER) "sudo sh -c 'cp /tmp/gauss.service /etc/systemd/system/gauss.service \
	  && cp /tmp/nginx-gauss.conf /etc/nginx/sites-available/gauss.conf \
	  && ln -sf /etc/nginx/sites-available/gauss.conf /etc/nginx/sites-enabled/gauss.conf \
	  && rm -f /etc/nginx/sites-enabled/default /etc/systemd/system/gauss@.service \
	  && systemctl daemon-reload && systemctl enable gauss.service \
	  && systemctl enable --now nginx && nginx -t && systemctl reload nginx' \
	  && echo 服务与网关已就位"
