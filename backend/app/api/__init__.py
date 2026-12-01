"""接口层：按功能模块拆分的路由，由 main.py 统一挂载。"""

from .admin import router as admin_router
from .agent import router as agent_router
from .auth import router as auth_router
from .conversations import router as conversations_router
from .feedback import router as feedback_router
from .health import router as health_router
from .kb import router as kb_router
from .messages import router as messages_router
from .statistics import router as statistics_router
from .usage import router as usage_router

__all__ = [
    "admin_router",
    "agent_router",
    "auth_router",
    "conversations_router",
    "feedback_router",
    "health_router",
    "kb_router",
    "messages_router",
    "statistics_router",
    "usage_router",
]
