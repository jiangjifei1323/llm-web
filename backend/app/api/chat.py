"""问答流式内核：供 /api/messages/stream 调用（不再单独暴露 /api/chat*）。"""

from __future__ import annotations

import time
from collections.abc import Iterator

from .. import db
from ..agent.router import auto_kb_ids_for_user
from ..db import User
from ..llm import TokenUsage, chat_completion_stream, get_model_name
from ..rag import retrieve
from ..schemas.chat import ChatRequest

# 流式回答的进度落库最小间隔（秒）：客户端断开时最多丢失这个窗口内的内容
_PROGRESS_FLUSH_SECONDS = 2.0

_SYSTEM_BASE = "你是一名乐于助人的问答助手，请用简体中文回答问题。"


def _resolve_kb_ids(
    req: ChatRequest, user: User, *, need_knowledge: bool | None = None
) -> list[int]:
    """按意图自动挑选用户有文档的知识库。"""
    return auto_kb_ids_for_user(
        user.id, req.message, need_knowledge=need_knowledge
    )


def _retrieve_sources(
    req: ChatRequest, user: User, *, need_knowledge: bool | None = None
) -> list[dict]:
    """按解析后的知识库检索参考资料；无需检索或无库时返回空列表。"""
    kb_ids = _resolve_kb_ids(req, user, need_knowledge=need_knowledge)
    return retrieve(req.message, kb_ids)


def _build_messages(
    req: ChatRequest, conversation_id: str, sources: list[dict] | None = None
) -> list[dict[str, str]]:
    """组装 system 指令 + 参考资料 + 历史对话 + 当前问题。"""
    system = _SYSTEM_BASE
    if sources:
        refs = "\n".join(
            f"[{i + 1}]（{s['filename']}）{s['content']}"
            for i, s in enumerate(sources)
        )
        system = (
            f"{_SYSTEM_BASE}\n"
            "请优先依据以下参考资料回答问题，并在答案中标注来源编号（如 [1]）；"
            "若参考资料与问题无关，请基于你自己的知识回答并说明知识库中没有相关内容。\n\n"
            f"[参考资料]\n{refs}"
        )
    messages = [{"role": "system", "content": system}]
    history = [m.model_dump() for m in req.history]
    if not history and req.conversation_id:
        history = db.load_conversation_messages(conversation_id)[-40:]
    messages.extend(history)
    messages.append({"role": "user", "content": req.message})
    return messages


def iter_chat_unified_events(
    req: ChatRequest,
    user: User,
    conversation_id: str,
    *,
    need_knowledge: bool | None = None,
) -> Iterator[dict]:
    """产出统一信封事件：meta / delta / done / error。"""
    yield {
        "type": "meta",
        "mode": "chat",
        "conversation_id": conversation_id,
        "phase": "started",
    }

    sources = _retrieve_sources(req, user, need_knowledge=need_knowledge)
    messages = _build_messages(req, conversation_id, sources)

    yield {
        "type": "meta",
        "mode": "chat",
        "delta": "",
        "model": get_model_name(),
        "conversation_id": conversation_id,
    }

    message_id = db.save_chat_round_with_id(
        conversation_id, req.message, None, get_model_name(),
        user_id=user.id, sources=sources,
    )
    parts: list[str] = []
    result_out: dict = {}
    last_flush = time.monotonic()

    def flush(final: bool = False) -> None:
        nonlocal last_flush
        if message_id is None or not parts:
            return
        answer = "".join(parts)
        if final:
            usage: TokenUsage = result_out.get("usage", TokenUsage())
            db.update_message_answer(
                message_id, answer,
                model=result_out.get("model", get_model_name()),
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                total_tokens=usage.total_tokens,
            )
        else:
            db.update_message_answer(message_id, answer)
        last_flush = time.monotonic()

    try:
        for delta in chat_completion_stream(messages, result_out):
            parts.append(delta)
            yield {"type": "delta", "delta": delta}
            if time.monotonic() - last_flush >= _PROGRESS_FLUSH_SECONDS:
                flush()
        flush(final=True)
        answer = "".join(parts)
        usage = result_out.get("usage", TokenUsage())
        db.log_llm_call(
            conversation_id, user.id, result_out.get("model", get_model_name()),
            messages, answer,
            usage.input_tokens, usage.output_tokens, usage.total_tokens,
            result_out.get("latency_ms"), success=True,
        )
        yield {
            "type": "done",
            "done": True,
            "message_id": message_id,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "total_tokens": usage.total_tokens,
            # 回答结束后再下发，前端据此展示参考资料
            "sources": sources,
        }
    except GeneratorExit:
        flush()
        raise
    except RuntimeError as exc:
        flush()
        db.log_llm_call(
            conversation_id, user.id, get_model_name(), messages, "".join(parts) or None,
            0, 0, 0, result_out.get("latency_ms"), success=False,
        )
        yield {"type": "error", "error": str(exc)}
