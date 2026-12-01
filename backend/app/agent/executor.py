"""Agent 执行适配层：委托 LangGraph 内核（保留模块路径兼容）。"""

from __future__ import annotations

import logging
from typing import Any

from .graph import resume_task_graph, run_task_graph

logger = logging.getLogger(__name__)


class AgentExecutor:
    """TaskRunner 混入：任务执行与审批恢复（LangGraph）。"""

    def _run_agent_graph(self, task_id: str) -> None:
        run_task_graph(task_id)

    def _resume_after_approval(
        self, task_id: str, task: Any, checkpoint: dict[str, Any]
    ) -> None:
        del task  # 由 graph 内按 task_id 重新加载
        resume_task_graph(task_id, checkpoint)
