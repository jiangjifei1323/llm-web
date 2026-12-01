"""兼容门面：意图识别详见 intent.py，此处保留原函数名供调用方使用。"""

from __future__ import annotations

from .. import db
from .intent import IntentResult, resolve_intent

# 自动选库上限（与请求体 max_length 对齐）
_MAX_AUTO_KBS = 10


def needs_agent(message: str) -> bool:
    """便捷判断；热路径请用 resolve_route，避免重复调用。"""
    return resolve_intent(message, "auto").mode == "agent"


def needs_knowledge(message: str) -> bool:
    """便捷判断；热路径请用 resolve_route，避免重复调用。"""
    return resolve_intent(message, "auto").need_knowledge


def resolve_mode(requested: str, message: str, kb_ids: list[int] | None = None) -> str:
    """返回实际模式：chat | agent。kb_ids 参数已废弃，仅保留签名兼容。"""
    _ = kb_ids
    return resolve_intent(message, requested or "auto").mode


def resolve_route(
    message: str, requested: str = "auto", kb_ids: list[int] | None = None
) -> IntentResult:
    """完整意图结果（mode + 是否检索知识库 + 判定来源）。kb_ids 已废弃。"""
    _ = kb_ids
    return resolve_intent(message, requested or "auto")


def auto_kb_ids_for_user(
    user_id: int,
    message: str,
    limit: int = _MAX_AUTO_KBS,
    *,
    need_knowledge: bool | None = None,
) -> list[int]:
    """按意图为用户挑选可检索知识库；不需要知识时返回空列表。

    传入 need_knowledge 时可跳过再次意图识别（与上游 resolve_route 共用一次结果）。
    """
    if need_knowledge is None:
        need_knowledge = resolve_intent(message, "auto").need_knowledge
    if not need_knowledge:
        return []
    rows = db.list_knowledge_bases(user_id)
    ids = [int(r["id"]) for r in rows if int(r.get("doc_count") or 0) > 0]
    return ids[: max(0, limit)]
