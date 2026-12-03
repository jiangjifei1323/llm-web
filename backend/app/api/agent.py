"""Agent 任务接口：查询、取消、审批、审计（创建与事件流已并入 /api/messages/stream）。"""

from __future__ import annotations

import time
from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from .. import auth, db
from ..agent import (
    config,
    make_deadline,
    resolve_approval,
    resolve_clarification,
    submit_task,
)
from ..agent.tools import enabled_tools, mask_secrets
from ..db import User
from ..schemas.agent import (
    AgentApprovalRequest,
    AgentApprovalResponse,
    AgentCancelResponse,
    AgentClarificationRequest,
    AgentClarificationResponse,
    AgentTaskView,
)

router = APIRouter(prefix="/api/agent", tags=["Agent"])


def _ensure_conversation(conversation_id: str, user_id: int) -> None:
    """确保会话行存在；不写入空消息，标题等任务完成落库时再填。"""
    from ..db.base import SessionLocal
    from ..db.models import Conversation

    with SessionLocal() as session:
        conv = session.get(Conversation, conversation_id)
        if conv is None:
            session.add(Conversation(id=conversation_id, user_id=user_id, title=None))
            session.commit()
            return
        if conv.deleted_at is not None:
            conv.deleted_at = None
        if conv.user_id is None:
            conv.user_id = user_id
        session.commit()


def _require_task_access(task_id: str, user: User) -> dict:
    snap = db.list_task_snapshot(task_id)
    if snap is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if snap["user_id"] != user.id and not user.is_admin:
        raise HTTPException(status_code=403, detail="无权访问该任务")
    return snap


@router.get("/tools")
def list_tools(user: User = Depends(auth.get_current_user)) -> dict:
    """当前启用的工具清单（便于前端/调试展示）。"""
    _ = user
    return {
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "risk": t.risk,
                "input_schema": t.input_schema,
            }
            for t in enabled_tools()
        ]
    }


def spawn_agent_task(
    *,
    user: User,
    message: str,
    conversation_id: str,
    kb_ids: list[int],
) -> str:
    """创建并提交 Agent 任务，返回 task_id；失败抛 HTTPException。"""
    if not config.AGENT_ENABLED:
        raise HTTPException(status_code=503, detail="Agent 未启用")

    task_id = db.new_task_id()
    _ensure_conversation(conversation_id, user.id)

    db.create_task(
        task_id=task_id,
        conversation_id=conversation_id,
        user_id=user.id,
        input_text=message,
        kb_ids=kb_ids,
        mode="agent",
        deadline_at=make_deadline(),
    )
    db.append_event(task_id, "task.created", {"conversation_id": conversation_id})
    if not submit_task(task_id):
        db.update_task(task_id, status="failed", error="Agent 执行器未启动")
        db.append_event(task_id, "task.failed", {"error": "Agent 执行器未启动"})
        raise HTTPException(status_code=503, detail="Agent 执行器未启动")
    return task_id


def iter_agent_unified_events(task_id: str, conversation_id: str) -> Iterator[str | dict]:
    """把任务事件转成统一信封；心跳以原始 SSE 注释字符串产出。"""
    from ..task_event_hub import discard_task, wait_task

    yield {
        "type": "meta",
        "mode": "agent",
        "conversation_id": conversation_id,
        "task_id": task_id,
    }

    last_event_id = 0
    terminal = {"succeeded", "failed", "cancelled"}
    heartbeat_every = float(config.AGENT_SSE_HEARTBEAT_SECONDS)
    last_beat = time.monotonic()

    try:
        while True:
            rows = db.list_events_after(task_id, after_id=last_event_id, limit=100)
            for row in rows:
                last_event_id = row["id"]
                payload = dict(row.get("payload") or {})
                etype = row["type"]

                if etype == "message.delta":
                    delta = payload.get("delta")
                    if isinstance(delta, str) and delta:
                        yield {"type": "delta", "delta": delta}
                elif etype == "task.completed":
                    yield {
                        "type": "done",
                        "done": True,
                        "message_id": payload.get("message_id"),
                        "input_tokens": payload.get("input_tokens"),
                        "output_tokens": payload.get("output_tokens"),
                        "total_tokens": payload.get("total_tokens"),
                        "sources": payload.get("sources") or [],
                    }
                    return
                elif etype in ("task.failed", "task.cancelled"):
                    err = payload.get("error")
                    if not isinstance(err, str) or not err:
                        err = "任务已取消" if etype == "task.cancelled" else "任务失败"
                    yield {"type": "error", "error": err}
                    return
                else:
                    yield {"type": "agent", "event": etype, **payload}

            snap = db.list_task_snapshot(task_id)
            if snap and snap["status"] in terminal and not rows:
                status = snap["status"]
                if status == "succeeded":
                    yield {
                        "type": "done",
                        "done": True,
                        "message_id": snap.get("result_message_id"),
                    }
                else:
                    err = snap.get("error") or (
                        "任务已取消" if status == "cancelled" else "任务失败"
                    )
                    yield {"type": "error", "error": err}
                return

            now = time.monotonic()
            if now - last_beat >= heartbeat_every:
                yield f": heartbeat {int(now)}\n\n"
                last_beat = now

            timeout = max(0.05, heartbeat_every - (time.monotonic() - last_beat))
            wait_task(task_id, timeout)
    finally:
        discard_task(task_id)


@router.get("/tasks/{task_id}", response_model=AgentTaskView)
def get_task(task_id: str, user: User = Depends(auth.get_current_user)) -> AgentTaskView:
    snap = _require_task_access(task_id, user)
    return AgentTaskView(**snap)


@router.post("/tasks/{task_id}/cancel", response_model=AgentCancelResponse)
def cancel_task(
    task_id: str, user: User = Depends(auth.get_current_user)
) -> AgentCancelResponse:
    snap = _require_task_access(task_id, user)
    if snap["status"] in ("succeeded", "failed", "cancelled"):
        return AgentCancelResponse(
            id=task_id,
            status=snap["status"],
            cancel_requested=bool(snap.get("cancel_requested")),
        )
    task = db.request_cancel(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    # created / awaiting_*：可立即终态取消
    if task.status in ("created", "awaiting_approval", "awaiting_clarification"):
        db.mark_cancelled(task_id)
        db.set_pending_approval(task_id, None)
        db.append_event(task_id, "task.cancelled", {"reason": "user_cancel"})
        return AgentCancelResponse(id=task_id, status="cancelled", cancel_requested=True)
    return AgentCancelResponse(
        id=task_id, status=task.status, cancel_requested=True
    )


@router.post("/tasks/{task_id}/approvals", response_model=AgentApprovalResponse)
def approve_task(
    task_id: str,
    req: AgentApprovalRequest,
    user: User = Depends(auth.get_current_user),
) -> AgentApprovalResponse:
    """人工审批：approve / reject / edit。"""
    _require_task_access(task_id, user)
    try:
        snap = resolve_approval(
            task_id,
            action=req.action,
            args=req.args,
            reason=req.reason,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return AgentApprovalResponse(
        id=task_id,
        status=str(snap.get("status") or "running"),
        action=req.action,
    )


@router.post(
    "/tasks/{task_id}/clarifications",
    response_model=AgentClarificationResponse,
)
def clarify_task(
    task_id: str,
    req: AgentClarificationRequest,
    user: User = Depends(auth.get_current_user),
) -> AgentClarificationResponse:
    """用户补充信息后继续任务。"""
    _require_task_access(task_id, user)
    try:
        snap = resolve_clarification(task_id, answer=req.answer)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return AgentClarificationResponse(
        id=task_id,
        status=str(snap.get("status") or "running"),
    )


@router.get("/tasks/{task_id}/audit")
def export_audit(
    task_id: str, user: User = Depends(auth.get_current_user)
) -> JSONResponse:
    """导出任务审计包（步骤/事件/工具调用），观察再次脱敏。"""
    _require_task_access(task_id, user)
    payload = db.build_audit_export(task_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    for call in payload.get("tool_calls") or []:
        if isinstance(call.get("observation"), str):
            call["observation"] = mask_secrets(call["observation"])
    return JSONResponse(
        content=payload,
        headers={
            "Content-Disposition": f'attachment; filename="agent-audit-{task_id}.json"'
        },
    )


