"""统一消息流：后端内部分流 chat / agent，前端只订一条 SSE。"""

from __future__ import annotations

import json
from collections.abc import Iterator

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from .. import auth, db
from ..agent.router import resolve_route
from ..db import User
from ..schemas.chat import ChatRequest
from ..schemas.messages import MessageStreamRequest
from .agent import iter_agent_unified_events, spawn_agent_task
from .chat import iter_chat_unified_events
from .deps import check_conversation_access

router = APIRouter(prefix="/api/messages", tags=["消息"])


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/stream")
def message_stream(
    req: MessageStreamRequest,
    user: User = Depends(auth.get_current_user),
) -> StreamingResponse:
    """统一 SSE：自动判断 chat/agent，事件信封含 type=meta|delta|agent|done|error。"""
    conversation_id = req.conversation_id or db.new_conversation_id()
    check_conversation_access(conversation_id, user)
    intent = resolve_route(req.message, "auto")
    mode = intent.mode

    task_id: str | None = None
    if mode == "agent":
        task_id = spawn_agent_task(
            user=user,
            message=req.message,
            conversation_id=conversation_id,
            kb_ids=[],
        )

    chat_req = ChatRequest(
        message=req.message,
        history=req.history,
        conversation_id=conversation_id,
    )

    def event_gen() -> Iterator[str]:
        if mode == "chat":
            # 首包带上意图来源，便于排查（关键字 / llm / fallback）
            yield _sse(
                {
                    "type": "meta",
                    "mode": "chat",
                    "conversation_id": conversation_id,
                    "phase": "intent",
                    "intent_source": intent.source,
                    "intent_reason": intent.reason,
                    "need_knowledge": intent.need_knowledge,
                }
            )
            for payload in iter_chat_unified_events(
                chat_req,
                user,
                conversation_id,
                need_knowledge=intent.need_knowledge,
            ):
                yield _sse(payload)
            yield "data: [DONE]\n\n"
            return

        assert task_id is not None
        yield _sse(
            {
                "type": "meta",
                "mode": "agent",
                "conversation_id": conversation_id,
                "task_id": task_id,
                "phase": "intent",
                "intent_source": intent.source,
                "intent_reason": intent.reason,
                "need_knowledge": intent.need_knowledge,
            }
        )
        for item in iter_agent_unified_events(task_id, conversation_id):
            if isinstance(item, str):
                yield item
            else:
                # 避免与上面的 intent meta 重复刷一条 mode/task meta
                if item.get("type") == "meta" and item.get("mode") == "agent":
                    continue
                yield _sse(item)
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
