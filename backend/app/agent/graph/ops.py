"""图节点共用的落库 / 熔断 / 审批持久化。"""

from __future__ import annotations

import json
import logging
from typing import Any

from ... import db
from ...db.base import _now
from ...llm import get_model_name
from .. import config
from ..streaming import dedupe_sources, match_step_key
from ..tools import digest, get_tool

logger = logging.getLogger(__name__)


def empty_usage() -> dict[str, int]:
    return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}


def merge_usage(dst: dict[str, int], src: dict[str, Any]) -> dict[str, int]:
    out = dict(dst)
    out["input_tokens"] = int(out.get("input_tokens") or 0) + int(
        src.get("input_tokens") or 0
    )
    out["output_tokens"] = int(out.get("output_tokens") or 0) + int(
        src.get("output_tokens") or 0
    )
    out["total_tokens"] = int(out.get("total_tokens") or 0) + int(
        src.get("total_tokens")
        or (
            int(src.get("input_tokens") or 0) + int(src.get("output_tokens") or 0)
        )
    )
    return out


def should_stop(task_id: str) -> bool:
    task = db.get_task(task_id)
    if task is None:
        return True
    if task.cancel_requested or task.status == "cancelled":
        return True
    if task.deadline_at and _now() >= task.deadline_at:
        db.update_task(task_id, status="failed", error="任务超过截止时间")
        db.append_event(task_id, "task.failed", {"error": "任务超过截止时间"})
        return True
    if task.used_llm_calls >= config.AGENT_MAX_LLM_CALLS:
        return True
    if task.used_tool_calls >= config.AGENT_MAX_TOOL_CALLS:
        return True
    if task.used_tokens >= config.AGENT_MAX_TOKENS:
        return True
    if task.used_steps >= config.AGENT_MAX_STEPS + 4:
        return True
    return False


def fail_or_cancel(task_id: str) -> None:
    task = db.get_task(task_id)
    if task is None:
        return
    if task.cancel_requested or task.status == "cancelled":
        db.mark_cancelled(task_id)
        db.set_pending_approval(task_id, None)
        db.append_event(task_id, "task.cancelled", {"reason": "user_cancel"})
        return
    if task.status in ("succeeded", "failed", "cancelled"):
        return
    reason = "超出执行预算"
    if task.used_llm_calls >= config.AGENT_MAX_LLM_CALLS:
        reason = f"模型调用达到上限 {config.AGENT_MAX_LLM_CALLS}"
    elif task.used_tool_calls >= config.AGENT_MAX_TOOL_CALLS:
        reason = f"工具调用达到上限 {config.AGENT_MAX_TOOL_CALLS}"
    elif task.used_tokens >= config.AGENT_MAX_TOKENS:
        reason = f"Token 用量达到上限 {config.AGENT_MAX_TOKENS}"
    db.update_task(task_id, status="failed", error=reason)
    db.append_event(task_id, "task.failed", {"error": reason})


def should_replan(
    *,
    tool_fail_count: int,
    tool_call_count: int,
    repeated_tool: bool,
    answer: str,
    replan_round: int,
) -> tuple[bool, str]:
    if replan_round >= config.AGENT_MAX_REPLANS:
        return False, ""
    weak = (
        (not answer)
        or answer.startswith("任务未在预算内")
        or answer == "未能生成回答。"
    )
    if repeated_tool:
        return True, "检测到重复无效的工具调用，需要调整计划"
    if tool_fail_count >= 2:
        return True, f"连续/多次工具失败（{tool_fail_count} 次），需要重规划"
    if tool_fail_count >= 1 and weak:
        return True, "工具调用失败且未得到有效最终回答"
    if tool_call_count == 0 and weak:
        return True, "未调用工具且回答不足，尝试更明确的计划"
    return False, ""


def emit_step(
    task_id: str,
    step: dict,
    status: str,
    output_summary: str | None = None,
    input_summary: str | None = None,
) -> None:
    step_key = str(step.get("id") or "step")
    title = str(step.get("title") or step_key)
    db.upsert_step(
        task_id=task_id,
        step_key=step_key,
        title=title,
        status=status,
        input_summary=input_summary,
        output_summary=output_summary,
        mark_started=status == "running",
        mark_finished=status in ("succeeded", "failed", "skipped"),
    )
    if status == "pending":
        return
    event = "step.started" if status == "running" else "step.finished"
    payload: dict[str, Any] = {
        "step_id": step_key,
        "title": title,
        "status": status,
    }
    if output_summary:
        payload["summary"] = output_summary
    db.append_event(task_id, event, payload)
    if status == "running":
        snap = db.get_task(task_id)
        db.update_task(task_id, used_steps=(snap.used_steps if snap else 0) + 1)


def persist_plan(
    task_id: str,
    plan: list[dict],
    *,
    source: str,
    revised: bool,
    reason: str | None = None,
) -> None:
    db.update_task(task_id, plan_json=json.dumps(plan, ensure_ascii=False))
    payload: dict[str, Any] = {
        "plan": plan,
        "source": source,
        "revised": revised,
    }
    if reason:
        payload["reason"] = reason
    db.append_event(task_id, "plan.updated", payload)
    for step in plan:
        emit_step(task_id, step, "pending")


def account_plan_llm(task_id: str, task: Any, usage: dict[str, Any]) -> None:
    if not usage:
        return
    inp = int(usage.get("input_tokens") or 0)
    out = int(usage.get("output_tokens") or 0)
    total = int(usage.get("total_tokens") or (inp + out))
    snap = db.get_task(task_id)
    db.update_task(
        task_id,
        used_llm_calls=(snap.used_llm_calls if snap else 0) + 1,
        used_tokens=(snap.used_tokens if snap else 0) + total,
    )
    db.log_llm_call(
        task.conversation_id,
        task.user_id,
        str(usage.get("model") or get_model_name()),
        [
            {"role": "system", "content": "planner"},
            {"role": "user", "content": task.input},
        ],
        str(usage.get("raw") or ""),
        inp,
        out,
        total,
        usage.get("latency_ms"),
        success=True,
        task_id=task_id,
    )


def complete_task(
    task_id: str,
    task: Any,
    plan: list[dict],
    answer: str,
    collected_sources: list[dict],
    total_usage: dict[str, int],
    *,
    answer_streamed: bool = False,
) -> None:
    db.set_checkpoint(task_id, None)
    db.set_pending_approval(task_id, None)
    if answer and not answer_streamed:
        db.append_event(task_id, "message.delta", {"delta": answer})
    unique_sources = dedupe_sources(collected_sources)
    message_id = db.save_chat_round_with_id(
        task.conversation_id,
        task.input,
        answer,
        get_model_name(),
        user_id=task.user_id,
        input_tokens=total_usage["input_tokens"],
        output_tokens=total_usage["output_tokens"],
        total_tokens=total_usage["total_tokens"],
        sources=unique_sources if unique_sources else None,
    )
    snap = db.get_task(task_id)
    db.update_task(
        task_id,
        status="succeeded",
        result_message_id=message_id,
        used_tokens=total_usage["total_tokens"],
    )
    db.append_event(
        task_id,
        "task.completed",
        {
            "message_id": message_id,
            "input_tokens": total_usage["input_tokens"],
            "output_tokens": total_usage["output_tokens"],
            "total_tokens": total_usage["total_tokens"],
            "replan_count": getattr(snap, "replan_count", 0) if snap else 0,
            "sources": unique_sources,
        },
    )
    for step in plan:
        if step.get("kind") == "final":
            emit_step(
                task_id,
                step,
                "succeeded",
                output_summary=digest(answer or "", 200),
            )


def build_checkpoint_from_state(
    state: dict[str, Any],
    *,
    current_call: dict[str, Any],
    remaining_calls: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "plan": list(state.get("plan") or []),
        "messages": list(state.get("messages") or []),
        "kb_ids": list(state.get("kb_ids") or []),
        "current_call": current_call,
        "remaining_calls": remaining_calls,
        "collected_sources": list(state.get("collected_sources") or []),
        "observations": list(state.get("observations") or []),
        "total_usage": dict(state.get("total_usage") or empty_usage()),
        "replan_round": int(state.get("replan_round") or 0),
        "tool_fail_count": int(state.get("tool_fail_count") or 0),
        "tool_call_count": int(state.get("tool_call_count") or 0),
        "seen_signatures": list(state.get("seen_signatures") or []),
        "tools_used": list(state.get("tools_used") or []),
        "pending_calls": list(state.get("pending_calls") or []),
        "call_index": int(state.get("call_index") or 0),
        "answer": state.get("answer") or "",
        "answer_streamed": bool(state.get("answer_streamed")),
        "repeated_tool": bool(state.get("repeated_tool")),
        "approval_resolution": None,
        "engine": "langgraph",
    }


def persist_pause(
    task_id: str,
    state: dict[str, Any],
    interrupt_value: dict[str, Any],
) -> None:
    """将 LangGraph interrupt 载荷同步到现有 DB/SSE 契约。"""
    kind = str(interrupt_value.get("kind") or "approval")
    current_call = {
        "id": interrupt_value.get("tool_call_id") or interrupt_value.get("id"),
        "name": interrupt_value.get("tool") or interrupt_value.get("name"),
        "args": interrupt_value.get("args") or {},
    }
    remaining = list(interrupt_value.get("remaining_calls") or [])
    tool = get_tool(str(current_call.get("name") or ""))
    risk = interrupt_value.get("risk") or (tool.risk if tool else "external")
    requested_at = _now().strftime("%Y-%m-%d %H:%M:%S")
    if kind == "clarification":
        question = str(
            interrupt_value.get("question")
            or (current_call.get("args") or {}).get("question")
            or "请补充完成任务所需的信息"
        )
        options = interrupt_value.get("options")
        if not isinstance(options, list):
            options = (current_call.get("args") or {}).get("options") or []
        pending = {
            "kind": "clarification",
            "tool": current_call.get("name") or "ask_user",
            "question": question,
            "options": options,
            "context": interrupt_value.get("context")
            or (current_call.get("args") or {}).get("context"),
            "args": current_call.get("args") or {},
            "tool_call_id": current_call.get("id"),
            "requested_at": requested_at,
        }
        status = "awaiting_clarification"
        event = "clarification.required"
    else:
        pending = {
            "kind": "approval",
            "tool": current_call.get("name"),
            "args": current_call.get("args") or {},
            "tool_call_id": current_call.get("id"),
            "risk": risk,
            "requested_at": requested_at,
        }
        status = "awaiting_approval"
        event = "approval.required"
    checkpoint = build_checkpoint_from_state(
        state, current_call=current_call, remaining_calls=remaining
    )
    checkpoint["pause_kind"] = kind
    db.set_checkpoint(task_id, checkpoint)
    db.set_pending_approval(task_id, pending)
    db.update_task(task_id, status=status)
    db.append_event(task_id, event, pending)


def apply_ask_user_reply(
    *,
    task_id: str,
    plan: list[dict],
    call: dict[str, Any],
    question: str,
    answer: str,
) -> dict[str, Any]:
    """把用户补充写入工具观察，供模型继续推理。"""
    name = str(call.get("name") or "ask_user")
    call_id = str(call.get("id") or "call_0")
    step_key = match_step_key(plan, name)
    obs = json.dumps(
        {
            "question": question,
            "user_answer": answer,
            "message": "用户已补充信息，请据此继续完成任务",
        },
        ensure_ascii=False,
    )
    db.log_tool_call(
        task_id=task_id,
        tool_name=name,
        args={"question": question},
        observation=obs,
        ok=True,
        risk="read",
        latency_ms=0,
        step_key=step_key,
    )
    snap = db.get_task(task_id)
    db.update_task(
        task_id,
        used_tool_calls=(snap.used_tool_calls if snap else 0) + 1,
    )
    summary = digest(f"用户答复：{answer}")
    db.append_event(
        task_id,
        "tool.started",
        {
            "tool": name,
            "args": {"question": question},
            "tool_call_id": call_id,
            "step_id": step_key,
            "clarification": True,
        },
    )
    db.append_event(
        task_id,
        "tool.finished",
        {
            "tool": name,
            "ok": True,
            "summary": summary,
            "tool_call_id": call_id,
            "step_id": step_key,
            "clarification": True,
        },
    )
    return {
        "ok": True,
        "observation": obs,
        "summary": f"{name}: {summary}",
        "sources": [],
        "message": {
            "role": "tool",
            "tool_call_id": call_id,
            "name": name,
            "content": obs,
        },
        "latency_ms": 0,
    }


def apply_single_tool(
    *,
    task_id: str,
    task: Any,
    plan: list[dict],
    call: dict[str, Any],
    args: dict[str, Any],
    approved: bool,
    rejected: bool = False,
    reject_reason: str | None = None,
    ctx: Any,
) -> dict[str, Any]:
    """执行或拒绝单个工具，返回 messages 追加项与计数增量。"""
    from ..tools import execute

    name = str(call.get("name") or "")
    call_id = str(call.get("id") or "call_0")
    step_key = match_step_key(plan, name)

    if rejected:
        obs = json.dumps(
            {
                "error": "rejected",
                "message": reject_reason or "用户拒绝执行该工具",
            },
            ensure_ascii=False,
        )
        db.log_tool_call(
            task_id=task_id,
            tool_name=name,
            args=args,
            observation=obs,
            ok=False,
            risk=(get_tool(name).risk if get_tool(name) else "external"),
            latency_ms=0,
            step_key=step_key,
        )
        snap = db.get_task(task_id)
        db.update_task(
            task_id,
            used_tool_calls=(snap.used_tool_calls if snap else 0) + 1,
        )
        db.append_event(
            task_id,
            "tool.finished",
            {
                "tool": name,
                "ok": False,
                "summary": digest(obs),
                "tool_call_id": call_id,
                "rejected": True,
                "step_id": step_key,
            },
        )
        return {
            "ok": False,
            "observation": obs,
            "summary": f"{name}: 用户拒绝",
            "sources": [],
            "message": {
                "role": "tool",
                "tool_call_id": call_id,
                "name": name,
                "content": obs,
            },
            "latency_ms": 0,
        }

    db.append_event(
        task_id,
        "tool.started",
        {
            "tool": name,
            "args": args,
            "tool_call_id": call_id,
            "step_id": step_key,
            **({"approved": True} if approved else {}),
        },
    )
    result = execute(name, ctx, args, approved=approved)
    risk = get_tool(name).risk if get_tool(name) else "read"
    db.log_tool_call(
        task_id=task_id,
        tool_name=name,
        args=args,
        observation=result.observation,
        ok=result.ok,
        risk=risk,
        latency_ms=result.latency_ms,
        step_key=step_key,
    )
    snap = db.get_task(task_id)
    db.update_task(
        task_id,
        used_tool_calls=(snap.used_tool_calls if snap else 0) + 1,
    )
    summary = digest(result.observation)
    db.append_event(
        task_id,
        "tool.finished",
        {
            "tool": name,
            "ok": result.ok,
            "summary": summary,
            "tool_call_id": call_id,
            "latency_ms": result.latency_ms,
            "step_id": step_key,
            **({"approved": True} if approved else {}),
        },
    )
    sources = []
    if result.data and isinstance(result.data.get("sources"), list):
        sources = list(result.data["sources"])
    return {
        "ok": result.ok,
        "observation": result.observation,
        "summary": f"{name}: {summary}",
        "sources": sources,
        "message": {
            "role": "tool",
            "tool_call_id": call_id,
            "name": name,
            "content": result.observation,
        },
        "latency_ms": result.latency_ms,
    }


def mark_plan_tool_steps(
    task_id: str,
    plan: list[dict],
    tools_used: set[str],
    tool_fail_count: int,
) -> None:
    for step in plan:
        if step.get("kind") != "tool":
            continue
        step_tools = set(step.get("tools") or [])
        if step_tools & tools_used:
            emit_step(
                task_id, step, "succeeded", output_summary="已执行相关工具"
            )
        elif tool_fail_count and step_tools:
            emit_step(
                task_id, step, "failed", output_summary="相关工具未成功完成"
            )
        else:
            emit_step(
                task_id, step, "skipped", output_summary="本轮未执行该步骤工具"
            )
