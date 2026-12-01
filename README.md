# llm-web 问答助手

基于 **Vue 3 + FastAPI** 的前后端分离问答助手。支持多轮对话、知识库 RAG、任务型 Agent（规划 / 工具调用 / HITL）、管理后台（用户 / 知识库 / Token 与 Agent 统计）。

## 功能概览

| 能力 | 说明 |
|---|---|
| 对话问答 | 流式 / 非流式；会话列表、改名、软删除、赞踩反馈 |
| 知识库 RAG | 上传 txt/md/pdf/docx → 切块 Embedding → 向量召回 + Rerank；聊天可选绑定知识库 |
| 任务型 Agent | `auto` / `agent` / `chat` 模式；规划、工具循环、预算熔断、取消、人工审批、审计导出 |
| 用户与权限 | 注册登录（JWT）、管理员用户 CRUD、资源按归属隔离 |
| 管理后台 | Token 用量统计、Agent 任务统计、知识库管理、用户管理 |

详细能力见 [backend/docs/功能清单.md](backend/docs/功能清单.md)；HTTP 约定见 [backend/docs/接口文档.md](backend/docs/接口文档.md)；Agent 设计与落地阶段见 [backend/docs/Agent改造设计文档.md](backend/docs/Agent改造设计文档.md)。

## 技术栈

| 分层 | 选型 |
|---|---|
| 前端 | Vue 3、Vue Router 5、Pinia 4、Vite 8、TypeScript、Element Plus |
| 后端 | Python ≥ 3.13、FastAPI、Uvicorn、SQLAlchemy 2.x、LangChain |
| 数据 | PostgreSQL + pgvector |
| 大模型 | OpenAI 兼容接口（聊天 / Embedding / Rerank） |
| 部署 | Docker Compose（backend + frontend；复用外部 Postgres 网络） |
| 前端测试 | Vitest（单测）、Playwright（E2E） |
| 代码质量 | ESLint + oxlint + oxfmt |
| 后端环境 | uv（`pyproject.toml` + `uv.lock`） |

## 目录结构

```
llm-web/
├─ docker-compose.yml          # 前后端编排（复用外部网络 llmnet 上的 Postgres）
├─ backend/                    # FastAPI 后端
│  ├─ app/
│  │  ├─ main.py               # 应用装配、CORS、lifespan（DB / JWT / Agent Worker）
│  │  ├─ auth.py               # bcrypt + JWT
│  │  ├─ llm.py                # Chat / Embedding / Rerank / 工具调用
│  │  ├─ rag.py                # 向量召回 + Rerank
│  │  ├─ documents.py          # 文档解析与切块
│  │  ├─ api/                  # 路由：auth / chat / agent / kb / conversations / admin / statistics …
│  │  ├─ agent/                # Router / Planner / Runtime / Tools
│  │  ├─ db/                   # SQLAlchemy 模型与数据访问
│  │  └─ schemas/              # Pydantic 请求/响应
│  ├─ docs/                    # 功能清单、接口文档、Agent 设计
│  ├─ .env.example             # 环境变量模板
│  ├─ Dockerfile
│  └─ pyproject.toml
└─ frontend/                   # Vue 前端
   ├─ src/
   │  ├─ api/                  # HTTP / SSE 封装
   │  ├─ views/                # ChatView / LoginView / AdminView
   │  ├─ components/           # Markdown / 知识库 / 用户 / Token 统计
   │  └─ router/               # 路由与鉴权守卫
   ├─ Dockerfile / nginx.conf  # 生产静态资源 + /api 反代
   └─ vite.config.ts           # 开发代理 /api → 8000
```

> 说明：`pinia` 已在入口挂载，业务状态目前主要写在视图组件与 `localStorage`，尚未拆独立 store 目录。

## 环境要求

- Node.js `^22.18.0 || >=24.12.0`
- Python `>=3.13`
- PostgreSQL（需启用 `vector` 扩展；后端启动时会尝试创建）
- [uv](https://docs.astral.sh/uv/)

## 快速开始

### 1. 准备数据库

确保本机或 Docker 中有可连的 PostgreSQL，并创建数据库（例如 `llm_db`）。若用 Compose 复用已有容器，见下文「Docker 部署」。

### 2. 配置后端

```sh
cd backend
copy .env.example .env    # Windows；Linux/macOS 用 cp
```

编辑 `.env`，至少配置：

```ini
LLM_API_KEY=sk-xxx
LLM_BASE_URL=https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1
LLM_MODEL=qwen3.7-plus
LLM_TEMPERATURE=0.7

DATABASE_URL=postgresql+psycopg://postgres:你的密码@127.0.0.1:5432/llm_db
JWT_SECRET=请替换为随机字符串
APP_ENV=development
```

知识库 / Agent 相关项（Embedding、Rerank、`AGENT_*`、`TOOLS_ENABLED`、`TAVILY_API_KEY` 等）见 `.env.example` 注释。

> 不配置 `LLM_API_KEY` 时后端返回 mock 回答，前端仍可联调。

### 3. 启动后端

```sh
cd backend
uv sync
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

- 接口文档：<http://127.0.0.1:8000/docs>
- 默认管理员种子：用户名 `admin`；开发未配 `ADMIN_PASSWORD` 时口令为 `admin`（会告警）；生产必须配置 `ADMIN_PASSWORD`

### 4. 启动前端

```sh
cd frontend
npm install
npm run dev
```

访问 <http://localhost:5173>，`/api` 由 Vite 代理到后端 `8000`。

## Docker 部署

```sh
# 一次性：把已有 postgres 容器接入同名网络
docker network create llmnet
docker network connect llmnet postgres

# 编排前后端（DATABASE_URL 在 compose 中指向容器名 postgres）
docker compose up -d --build
```

- 前端：<http://localhost:8080>
- 后端：<http://localhost:8000>

密钥通过 `backend/.env`（compose `env_file`）在运行时注入，**不会打进镜像**。生产请设置 `APP_ENV=production`、`JWT_SECRET`、`ADMIN_PASSWORD`、`CORS_ORIGINS`。

## 前端常用命令（在 `frontend/` 下）

```sh
npm run dev          # 开发（热重载）
npm run build        # 类型检查 + 生产构建
npm run preview      # 预览构建产物
npm run test:unit    # Vitest 单元测试
npm run lint         # ESLint + oxlint
npm run format       # oxfmt 格式化
npm run test:e2e     # Playwright（首次需 npx playwright install）
```

## 后端常用命令（在 `backend/` 下）

```sh
uv sync                  # 按 uv.lock 安装/对齐环境
uv add <包名>            # 新增依赖
uv remove <包名>         # 移除依赖
uv lock                  # 重新锁定
```

## 分支约定

- `dev`：日常开发；功能完成后合并回 `main`
- `main`：稳定分支

```sh
git switch dev && git pull
git switch -c feature/xxx
```

## 推荐 IDE 设置

- VS Code + [Vue (Official)](https://marketplace.visualstudio.com/items?itemName=Vue.volar)（禁用 Vetur）
- 本项目使用 [typescript-native-bridge](https://github.com/johnsoncodehk/typescript-native-bridge)；在 VS Code 中选择 **Use Workspace Version**
- `.vue` 类型检查依赖 Volar；命令行使用 `vue-tsc`

## 相关文档

- [功能清单](backend/docs/功能清单.md)
- [接口文档](backend/docs/接口文档.md)
- [Agent 改造设计文档](backend/docs/Agent改造设计文档.md)
- [Vite 配置参考](https://vite.dev/config/)
- [FastAPI 文档](https://fastapi.tiangolo.com/zh/)
- [uv 文档](https://docs.astral.sh/uv/)
