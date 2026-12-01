"""LangGraph Agent 状态定义。"""

from __future__ import annotations

from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    task_id: str
    kb_ids: list[int]
    plan: list[dict[str, Any]]
    plan_source: str
    messages: list[dict[str, Any]]
    pending_calls: list[dict[str, Any]]
    call_index: int
    collected_sources: list[dict[str, Any]]
    observations: list[str]
    total_usage: dict[str, int]
    replan_round: int
    answer: str
    answer_streamed: bool
    tool_fail_count: int
    tool_call_count: int
    seen_signatures: list[str]
    tools_used: list[str]
    repeated_tool: bool
    # 控制流
    stop: bool  # 预算/取消/超时
    finished: bool
    need_replan: bool
    replan_reason: str
