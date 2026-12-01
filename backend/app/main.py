"""问答助手后端入口：只做应用装配。

接口实现按功能模块放在 app/api/，数据访问在 app/db/，请求/响应模型在 app/schemas/。
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import auth, db
from .agent import start_runner, stop_runner
from .api import (
    admin_router,
    agent_router,
    auth_router,
    conversations_router,
    feedback_router,
    health_router,
    kb_router,
    messages_router,
    statistics_router,
    usage_router,
)

# backend/.env 的加载在 app/__init__.py，确保所有模块级 os.getenv 都能读到配置

_DEV_CORS_DEFAULT = (
    "http://localhost:5173,"
    "http://127.0.0.1:5173,"
    "http://localhost:8080,"
    "http://127.0.0.1:8080"
)


def _cors_origins() -> list[str]:
    """解析 CORS 白名单：生产必须显式配置 CORS_ORIGINS。"""
    raw = os.getenv("CORS_ORIGINS", "").strip()
    if raw:
        return [o.strip() for o in raw.split(",") if o.strip()]
    if auth.APP_ENV in ("production", "prod"):
        raise RuntimeError(
            "生产环境必须配置 CORS_ORIGINS（逗号分隔的前端源，例如 "
            "https://app.example.com），禁止使用通配符"
        )
    return [o.strip() for o in _DEV_CORS_DEFAULT.split(",") if o.strip()]


@asynccontextmanager
async def lifespan(_: FastAPI):
    auth.ensure_secret_configured()  # 生产环境用弱/默认密钥时直接拒绝启动
    db.init_db()
    auth.seed_admin()  # 确保管理员账户存在（密码见 ADMIN_PASSWORD）
    start_runner()
    try:
        yield
    finally:
        stop_runner()


app = FastAPI(title="llm-web 问答助手", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router)
app.include_router(auth_router)
app.include_router(messages_router)
app.include_router(agent_router)
app.include_router(conversations_router)
app.include_router(feedback_router)
app.include_router(kb_router)
app.include_router(usage_router)
app.include_router(statistics_router)
app.include_router(admin_router)
