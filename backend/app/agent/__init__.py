"""任务型 Agent：规划、工具调用与同进程执行。"""

from .intent import IntentResult, classify_by_keywords, classify_by_llm, resolve_intent
from .router import (
    auto_kb_ids_for_user,
    needs_agent,
    needs_knowledge,
    resolve_mode,
    resolve_route,
)
from .runtime import (
    get_runner,
    make_deadline,
    resolve_approval,
    resolve_clarification,
    start_runner,
    stop_runner,
    submit_task,
)

__all__ = [
    "IntentResult",
    "auto_kb_ids_for_user",
    "classify_by_keywords",
    "classify_by_llm",
    "get_runner",
    "make_deadline",
    "needs_agent",
    "needs_knowledge",
    "resolve_approval",
    "resolve_clarification",
    "resolve_intent",
    "resolve_mode",
    "resolve_route",
    "start_runner",
    "stop_runner",
    "submit_task",
]
