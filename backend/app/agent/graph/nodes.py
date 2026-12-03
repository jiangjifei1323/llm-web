"""LangGraph 节点：plan / model / tools / replan / finalize。"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from ... import db
from ...llm import chat_with_tools_stream
from ..planner import build_plan_llm, replan_llm
from ..streaming import SYSTEM_PROMPT, DeltaCoalescer, dedupe_sources
from ..tools import (
    ToolContext,
    enabled_tools,
    get_tool,
    needs_approval,
    needs_user_input,
)
from . import ops
from .state import AgentState

logger = logging.getLogger(__name__)


def plan_node(state: AgentState) -> dict[str, Any]:
    task_id = state["task_id"]
    task = db.get_task(task_id)
    if task is None or ops.should_stop(task_id):
        return {"stop": True}

    kb_ids = list(state.get("kb_ids") or [])
    plan_usage: dict[str, Any] = {}
    plan, plan_source = build_plan_llm(task.input, kb_ids, usage_out=plan_usage)
    ops.account_plan_llm(task_id, task, plan_usage)
    ops.persist_plan(task_id, plan, source=plan_source, revised=False)
    usage = ops.merge_usage(ops.empty_usage(), plan_usage)
    return {
        "plan": plan,
        "plan_source": plan_source,
        "total_usage": usage,
        "messages": [],
        "pending_calls": [],
        "call_index": 0,
        "collected_sources": [],
        "observations": [],
        "replan_round": 0,
        "answer": "",
        "answer_streamed": False,
        "tool_fail_count": 0,
        "tool_call_count": 0,
        "seen_signatures": [],
        "tools_used": [],
        "repeated_tool": False,
        "stop": False,
        "finished": False,
        "need_replan": False,
        "replan_reason": "",
    }


def model_node(state: AgentState) -> dict[str, Any]:
    task_id = state["task_id"]
    task = db.get_task(task_id)
    if task is None or ops.should_stop(task_id):
        return {"stop": True, "pending_calls": [], "answer": state.get("answer") or ""}

    plan = list(state.get("plan") or [])
    kb_ids = list(state.get("kb_ids") or [])
    tools = enabled_tools()
    tool_schemas = [t.as_openai_tool() for t in tools]

    messages = list(state.get("messages") or [])
    if not messages:
        history = db.load_conversation_messages(task.conversation_id)[-20:]
        plan_hint = "；".join(f"{s.get('id')}:{s.get('title')}" for s in plan)
        messages = [
            {
                "role": "system",
                "content": SYSTEM_PROMPT + f"\n当前计划：{plan_hint}",
            },
            *history,
            {"role": "user", "content": task.input},
        ]
        for step in plan:
            if step.get("kind") == "tool":
                ops.emit_step(task_id, step, "running")

    delta_buf = DeltaCoalescer(task_id)
    result = chat_with_tools_stream(
        messages,
        tool_schemas,
        on_delta=delta_buf.push,
        should_stop=lambda: ops.should_stop(task_id),
    )

    snap = db.get_task(task_id)
    db.update_task(
        task_id,
        used_llm_calls=(snap.used_llm_calls if snap else 0) + 1,
        used_tokens=(snap.used_tokens if snap else 0) + result.usage.total_tokens,
    )
    db.log_llm_call(
        task.conversation_id,
        task.user_id,
        result.model,
        messages,
        result.answer
        or json.dumps(
            [c.__dict__ for c in result.tool_calls], ensure_ascii=False
        ),
        result.usage.input_tokens,
        result.usage.output_tokens,
        result.usage.total_tokens,
        result.latency_ms,
        success=True,
        task_id=task_id,
    )

    usage = ops.merge_usage(
        dict(state.get("total_usage") or ops.empty_usage()),
        {
            "input_tokens": result.usage.input_tokens,
            "output_tokens": result.usage.output_tokens,
            "total_tokens": result.usage.total_tokens,
        },
    )

    if result.tool_calls:
        if delta_buf.emitted:
            db.append_event(task_id, "message.reset", {})
        delta_buf.discard()
        call_dicts = [
            {
                "id": c.id or f"call_{i}",
                "name": c.name,
                "args": c.args,
            }
            for i, c in enumerate(result.tool_calls)
        ]
        messages.append(
            {
                "role": "assistant",
                "content": result.answer or "",
                "tool_calls": [{**c, "type": "tool_call"} for c in call_dicts],
            }
        )
        return {
            "messages": messages,
            "pending_calls": call_dicts,
            "call_index": 0,
            "total_usage": usage,
            "answer": "",
            "answer_streamed": False,
            "stop": False,
        }

    delta_buf.flush()
    final_answer = (result.answer or "").strip()
    answer_streamed = delta_buf.emitted
    if final_answer and not answer_streamed:
        db.append_event(task_id, "message.delta", {"delta": final_answer})
        answer_streamed = True
    if not final_answer:
        final_answer = "未能生成回答。"

    tools_used = set(state.get("tools_used") or [])
    ops.mark_plan_tool_steps(
        task_id,
        plan,
        tools_used,
        int(state.get("tool_fail_count") or 0),
    )

    return {
        "messages": messages,
        "pending_calls": [],
        "call_index": 0,
        "total_usage": usage,
        "answer": final_answer,
        "answer_streamed": answer_streamed,
        "stop": False,
    }


def tools_node(state: AgentState) -> dict[str, Any]:
    from langgraph.types import interrupt

    task_id = state["task_id"]
    task = db.get_task(task_id)
    if task is None or ops.should_stop(task_id):
        return {"stop": True}

    pending = list(state.get("pending_calls") or [])
    idx = int(state.get("call_index") or 0)
    if idx >= len(pending):
        return {"pending_calls": [], "call_index": 0, "stop": False}

    call = pending[idx]
    name = str(call.get("name") or "")
    args = dict(call.get("args") or {})
    call_id = str(call.get("id") or f"call_{idx}")
    plan = list(state.get("plan") or [])
    kb_ids = list(state.get("kb_ids") or [])
    user = db.get_user_by_id(task.user_id)
    ctx = ToolContext(
        user_id=task.user_id,
        task_id=task_id,
        conversation_id=task.conversation_id,
        kb_ids=kb_ids,
        is_admin=bool(user.is_admin) if user else False,
    )

    messages = list(state.get("messages") or [])
    observations = list(state.get("observations") or [])
    collected_sources = list(state.get("collected_sources") or [])
    tool_fail_count = int(state.get("tool_fail_count") or 0)
    tool_call_count = int(state.get("tool_call_count") or 0)
    seen_signatures = list(state.get("seen_signatures") or [])
    tools_used = list(state.get("tools_used") or [])
    repeated_tool = bool(state.get("repeated_tool"))

    def _finish_call(applied: dict[str, Any], *, fail: bool = False) -> dict[str, Any]:
        nonlocal tool_fail_count, tool_call_count, repeated_tool
        tool_call_count += 1
        if name not in tools_used:
            tools_used.append(name)
        if fail or not applied.get("ok", True):
            tool_fail_count += 1
        observations.append(applied["summary"])
        messages.append(applied["message"])
        collected_sources.extend(applied.get("sources") or [])
        next_idx = idx + 1
        done = next_idx >= len(pending)
        return {
            "messages": messages,
            "observations": observations,
            "collected_sources": collected_sources,
            "tool_fail_count": tool_fail_count,
            "tool_call_count": tool_call_count,
            "seen_signatures": seen_signatures,
            "tools_used": tools_used,
            "repeated_tool": repeated_tool,
            "call_index": 0 if done else next_idx,
            "pending_calls": [] if done else pending,
            "stop": False,
        }

    # 向用户追问：interrupt 后把答复写成 tool observation
    if needs_user_input(name):
        question = str(args.get("question") or "").strip() or "请补充完成任务所需的信息"
        options = args.get("options") if isinstance(args.get("options"), list) else []
        resolution = interrupt(
            {
                "kind": "clarification",
                "tool": name,
                "name": name,
                "question": question,
                "options": options,
                "context": args.get("context"),
                "args": args,
                "tool_call_id": call_id,
                "id": call_id,
                "remaining_calls": pending[idx + 1 :],
            }
        )
        if not isinstance(resolution, dict):
            resolution = {}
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
            return _finish_call(applied, fail=True)
        applied = ops.apply_ask_user_reply(
            task_id=task_id,
            plan=plan,
            call={"id": call_id, "name": name, "args": args},
            question=question,
            answer=answer,
        )
        sig = f"{name}:{json.dumps(args, ensure_ascii=False, sort_keys=True)}"
        if sig not in seen_signatures:
            seen_signatures.append(sig)
        return _finish_call(applied)

    approved = False
    if needs_approval(name):
        tool = get_tool(name)
        risk = tool.risk if tool else "external"
        resolution = interrupt(
            {
                "kind": "approval",
                "tool": name,
                "name": name,
                "args": args,
                "tool_call_id": call_id,
                "id": call_id,
                "risk": risk,
                "remaining_calls": pending[idx + 1 :],
            }
        )
        if not isinstance(resolution, dict):
            resolution = {"action": "reject", "reason": "无效审批结果"}
        action = str(resolution.get("action") or "reject").lower()
        if action == "edit":
            edited = resolution.get("args")
            if isinstance(edited, dict):
                args = edited
            approved = True
        elif action == "approve":
            approved = True
        else:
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
            return _finish_call(applied, fail=True)

    sig = f"{name}:{json.dumps(args, ensure_ascii=False, sort_keys=True)}"
    if sig in seen_signatures:
        repeated_tool = True
    if sig not in seen_signatures:
        seen_signatures.append(sig)

    applied = ops.apply_single_tool(
        task_id=task_id,
        task=task,
        plan=plan,
        call={"id": call_id, "name": name, "args": args},
        args=args,
        approved=approved,
        ctx=ctx,
    )
    return _finish_call(applied)


def replan_gate_node(state: AgentState) -> dict[str, Any]:
    """根据本轮结果决定是否重规划；顺带处理预算耗尽兜底文案。"""
    task_id = state["task_id"]
    answer = (state.get("answer") or "").strip()
    if not answer and ops.should_stop(task_id):
        answer = "任务未在预算内完成，请缩小问题范围后重试。"
    if not answer:
        answer = "未能生成回答。"

    need, reason = ops.should_replan(
        tool_fail_count=int(state.get("tool_fail_count") or 0),
        tool_call_count=int(state.get("tool_call_count") or 0),
        repeated_tool=bool(state.get("repeated_tool")),
        answer=answer,
        replan_round=int(state.get("replan_round") or 0),
    )
    return {
        "answer": answer,
        "need_replan": need,
        "replan_reason": reason,
        "stop": False,
    }


def replan_node(state: AgentState) -> dict[str, Any]:
    task_id = state["task_id"]
    task = db.get_task(task_id)
    if task is None or ops.should_stop(task_id):
        return {"stop": True, "need_replan": False}

    if state.get("answer_streamed"):
        db.append_event(task_id, "message.reset", {})

    replan_round = int(state.get("replan_round") or 0) + 1
    snap = db.get_task(task_id)
    db.update_task(
        task_id,
        replan_count=(getattr(snap, "replan_count", 0) or 0) + 1,
    )
    replan_usage: dict[str, Any] = {}
    plan, plan_source = replan_llm(
        task.input,
        list(state.get("kb_ids") or []),
        list(state.get("plan") or []),
        state.get("replan_reason") or "",
        list(state.get("observations") or []),
        usage_out=replan_usage,
    )
    ops.account_plan_llm(task_id, task, replan_usage)
    usage = ops.merge_usage(
        dict(state.get("total_usage") or ops.empty_usage()), replan_usage
    )
    ops.persist_plan(
        task_id,
        plan,
        source=plan_source,
        revised=True,
        reason=state.get("replan_reason"),
    )
    return {
        "plan": plan,
        "plan_source": plan_source,
        "replan_round": replan_round,
        "total_usage": usage,
        "messages": [],
        "pending_calls": [],
        "call_index": 0,
        "answer": "",
        "answer_streamed": False,
        "tool_fail_count": 0,
        "tool_call_count": 0,
        "seen_signatures": [],
        "tools_used": [],
        "repeated_tool": False,
        "need_replan": False,
        "replan_reason": "",
        "stop": False,
    }


def finalize_node(state: AgentState) -> dict[str, Any]:
    task_id = state["task_id"]
    task = db.get_task(task_id)
    if task is None:
        return {"finished": True}
    if state.get("stop"):
        ops.fail_or_cancel(task_id)
        return {"finished": True}

    ops.complete_task(
        task_id,
        task,
        list(state.get("plan") or []),
        state.get("answer") or "",
        dedupe_sources(list(state.get("collected_sources") or []))[:8],
        dict(state.get("total_usage") or ops.empty_usage()),
        answer_streamed=bool(state.get("answer_streamed")),
    )
    return {"finished": True}


def route_after_plan(state: AgentState) -> Literal["model", "finalize"]:
    if state.get("stop"):
        return "finalize"
    return "model"


def route_after_model(state: AgentState) -> Literal["tools", "replan_gate", "finalize"]:
    if state.get("stop"):
        return "finalize"
    if state.get("pending_calls"):
        return "tools"
    return "replan_gate"


def route_after_tools(state: AgentState) -> Literal["tools", "model", "finalize"]:
    if state.get("stop"):
        return "finalize"
    pending = list(state.get("pending_calls") or [])
    idx = int(state.get("call_index") or 0)
    if idx < len(pending):
        return "tools"
    # 工具批处理结束，回到 model 继续 tool loop
    if ops.should_stop(state["task_id"]):
        return "finalize"
    # 清空 pending，下一轮 model
    return "model"


def route_after_replan_gate(
    state: AgentState,
) -> Literal["replan", "finalize"]:
    if state.get("stop"):
        return "finalize"
    if state.get("need_replan"):
        return "replan"
    return "finalize"


def route_after_replan(state: AgentState) -> Literal["model", "finalize"]:
    if state.get("stop"):
        return "finalize"
    return "model"
