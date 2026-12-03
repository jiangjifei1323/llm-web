"""编译 LangGraph 并提供 invoke / resume 入口。"""

from __future__ import annotations

import logging
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from ... import db
from ...llm import get_model_name
from ..streaming import parse_kb_ids
from . import nodes, ops
from .state import AgentState

logger = logging.getLogger(__name__)

_checkpointer = MemorySaver()
_compiled = None


def build_graph():
    g = StateGraph(AgentState)
    g.add_node("plan", nodes.plan_node)
    g.add_node("model", nodes.model_node)
    g.add_node("tools", nodes.tools_node)
    g.add_node("replan_gate", nodes.replan_gate_node)
    g.add_node("replan", nodes.replan_node)
    g.add_node("finalize", nodes.finalize_node)

    g.add_edge(START, "plan")
    g.add_conditional_edges(
        "plan",
        nodes.route_after_plan,
        {"model": "model", "finalize": "finalize"},
    )
    g.add_conditional_edges(
        "model",
        nodes.route_after_model,
        {
            "tools": "tools",
            "replan_gate": "replan_gate",
            "finalize": "finalize",
        },
    )
    g.add_conditional_edges(
        "tools",
        nodes.route_after_tools,
        {
            "tools": "tools",
            "model": "model",
            "finalize": "finalize",
        },
    )
    g.add_conditional_edges(
        "replan_gate",
        nodes.route_after_replan_gate,
        {"replan": "replan", "finalize": "finalize"},
    )
    g.add_conditional_edges(
        "replan",
        nodes.route_after_replan,
        {"model": "model", "finalize": "finalize"},
    )
    g.add_edge("finalize", END)
    return g.compile(checkpointer=_checkpointer)


def get_compiled():
    global _compiled
    if _compiled is None:
        _compiled = build_graph()
    return _compiled


def _config(task_id: str) -> dict[str, Any]:
    from .. import config as agent_config

    # 预留足够步数：规划 + 多轮 model/tools + replan
    limit = max(
        50,
        (agent_config.AGENT_MAX_LLM_CALLS + agent_config.AGENT_MAX_REPLANS + 2)
        * (agent_config.AGENT_MAX_TOOL_CALLS + 3),
    )
    return {
        "configurable": {"thread_id": task_id},
        "recursion_limit": limit,
    }


def _handle_result(task_id: str, result: dict[str, Any]) -> str:
    """返回 paused | finished | running。"""
    interrupts = result.get("__interrupt__")
    if interrupts:
        values = get_compiled().get_state(_config(task_id)).values
        raw = interrupts[0]
        payload = raw.value if hasattr(raw, "value") else raw
        if not isinstance(payload, dict):
            payload = {"tool": "unknown", "args": {}, "remaining_calls": []}
        ops.persist_pause(task_id, dict(values), payload)
        return "paused"
    if result.get("finished") or result.get("stop"):
        _cleanup_thread(task_id)
        return "finished"
    # 正常跑完 finalize 后 finished=True；若无则也清理
    task = db.get_task(task_id)
    paused_statuses = ("awaiting_approval", "awaiting_clarification")
    if task and task.status in (
        "succeeded",
        "failed",
        "cancelled",
        *paused_statuses,
    ):
        if task.status not in paused_statuses:
            _cleanup_thread(task_id)
        return "paused" if task.status in paused_statuses else "finished"
    _cleanup_thread(task_id)
    return "finished"


def _cleanup_thread(task_id: str) -> None:
    try:
        _checkpointer.delete_thread(task_id)
    except Exception:  # noqa: BLE001
        logger.debug("清理 LangGraph thread 失败：%s", task_id, exc_info=True)


def _has_pending_interrupt(task_id: str) -> bool:
    try:
        snap = get_compiled().get_state(_config(task_id))
    except Exception:  # noqa: BLE001
        return False
    return bool(snap and snap.next)


def run_task_graph(task_id: str) -> str:
    """从零启动任务图。返回 paused | finished。"""
    task = db.get_task(task_id)
    if task is None:
        return "finished"

    kb_ids = parse_kb_ids(task.kb_ids_json)
    db.set_checkpoint(task_id, None)
    db.set_pending_approval(task_id, None)
    _cleanup_thread(task_id)

    initial: AgentState = {
        "task_id": task_id,
        "kb_ids": kb_ids,
    }
    result = get_compiled().invoke(initial, _config(task_id))
    return _handle_result(task_id, result)


def resume_task_graph(task_id: str, checkpoint: dict[str, Any]) -> str:
    """审批后恢复。优先 Command(resume)；MemorySaver 丢失则 DB 冷恢复。"""
    resolution = dict(checkpoint.get("approval_resolution") or {})
    # 避免 worker 重入时重复消费同一审批结果
    cleared = dict(checkpoint)
    cleared["approval_resolution"] = None
    db.set_checkpoint(task_id, cleared)

    if _has_pending_interrupt(task_id):
        result = get_compiled().invoke(
            Command(resume=resolution), _config(task_id)
        )
        return _handle_result(task_id, result)

    logger.warning(
        "任务 %s 无内存 interrupt，使用 DB checkpoint 冷恢复", task_id
    )
    return _cold_resume_from_db(task_id, cleared, resolution)


def _cold_resume_from_db(
    task_id: str,
    checkpoint: dict[str, Any],
    resolution: dict[str, Any],
) -> str:
    """进程重启后 MemorySaver 为空：把审批结果写回 messages，从 tools/model 续跑。"""
    from ..tools import ToolContext

    task = db.get_task(task_id)
    if task is None:
        return "finished"

    action = str(resolution.get("action") or "reject").lower()
    current = dict(checkpoint.get("current_call") or {})
    remaining = list(checkpoint.get("remaining_calls") or [])
    messages = list(checkpoint.get("messages") or [])
    plan = list(checkpoint.get("plan") or [])
    kb_ids = list(checkpoint.get("kb_ids") or [])
    observations = list(checkpoint.get("observations") or [])
    collected_sources = list(checkpoint.get("collected_sources") or [])
    tool_fail_count = int(checkpoint.get("tool_fail_count") or 0)
    tool_call_count = int(checkpoint.get("tool_call_count") or 0)
    seen_signatures = list(checkpoint.get("seen_signatures") or [])
    tools_used = list(checkpoint.get("tools_used") or [])
    repeated_tool = bool(checkpoint.get("repeated_tool"))
    total_usage = dict(checkpoint.get("total_usage") or ops.empty_usage())
    replan_round = int(checkpoint.get("replan_round") or 0)

    name = str(current.get("name") or "")
    call_id = str(current.get("id") or "call_0")
    args = (
        resolution.get("args")
        if action == "edit"
        else current.get("args")
    )
    if not isinstance(args, dict):
        args = dict(current.get("args") or {})

    user = db.get_user_by_id(task.user_id)
    ctx = ToolContext(
        user_id=task.user_id,
        task_id=task_id,
        conversation_id=task.conversation_id,
        kb_ids=kb_ids,
        is_admin=bool(user.is_admin) if user else False,
    )

    if action in ("clarify", "reply"):
        question = str(
            args.get("question")
            or resolution.get("question")
            or "请补充完成任务所需的信息"
        )
        answer = str(resolution.get("answer") or "").strip()
        if not answer:
            applied = ops.apply_single_tool(
                task_id=task_id,
                task=task,
                plan=plan,
                call={"id": call_id, "name": name, "args": args},
                args=args,
                approved=False,
                rejected=True,
                reject_reason=resolution.get("reason") or "用户未提供补充信息",
                ctx=ctx,
            )
            tool_fail_count += 1
        else:
            applied = ops.apply_ask_user_reply(
                task_id=task_id,
                plan=plan,
                call={"id": call_id, "name": name, "args": args},
                question=question,
                answer=answer,
            )
            if name not in tools_used:
                tools_used.append(name)
    elif action == "reject":
        applied = ops.apply_single_tool(
            task_id=task_id,
            task=task,
            plan=plan,
            call={"id": call_id, "name": name, "args": args},
            args=args,
            approved=False,
            rejected=True,
            reject_reason=resolution.get("reason"),
            ctx=ctx,
        )
        tool_fail_count += 1
    else:
        applied = ops.apply_single_tool(
            task_id=task_id,
            task=task,
            plan=plan,
            call={"id": call_id, "name": name, "args": args},
            args=args,
            approved=True,
            ctx=ctx,
        )
        if name not in tools_used:
            tools_used.append(name)
        if not applied["ok"]:
            tool_fail_count += 1
        collected_sources.extend(applied["sources"])
    tool_call_count += 1
    observations.append(applied["summary"])
    messages.append(applied["message"])

    # 剩余工具作为 pending，从 tools 节点继续；用 update_state 注入后 invoke
    pending_calls = [
        {
            "id": str(c.get("id") or f"call_r_{i}"),
            "name": str(c.get("name") or ""),
            "args": dict(c.get("args") or {}),
        }
        for i, c in enumerate(remaining)
    ]

    seed: AgentState = {
        "task_id": task_id,
        "kb_ids": kb_ids,
        "plan": plan,
        "messages": messages,
        "pending_calls": pending_calls,
        "call_index": 0,
        "collected_sources": collected_sources,
        "observations": observations,
        "total_usage": total_usage,
        "replan_round": replan_round,
        "answer": "",
        "answer_streamed": False,
        "tool_fail_count": tool_fail_count,
        "tool_call_count": tool_call_count,
        "seen_signatures": seen_signatures,
        "tools_used": tools_used,
        "repeated_tool": repeated_tool,
        "stop": False,
        "finished": False,
        "need_replan": False,
        "replan_reason": "",
    }

    compiled = get_compiled()
    cfg = _config(task_id)
    _cleanup_thread(task_id)

    # 从 tools 或 model 切入：有剩余则 tools，否则 model
    if pending_calls:
        compiled.update_state(cfg, seed, as_node="model")
        result = compiled.invoke(None, cfg)
    else:
        compiled.update_state(cfg, seed, as_node="tools")
        result = compiled.invoke(None, cfg)
    return _handle_result(task_id, result)


def emit_task_started(task_id: str, task: Any) -> None:
    db.update_task(task_id, status="running")
    db.append_event(
        task_id,
        "task.started",
        {
            "model": get_model_name(),
            "retry_count": getattr(task, "retry_count", 0) or 0,
            "engine": "langgraph",
        },
    )
