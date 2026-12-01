"""轻量 Router：判断走简单问答还是 Agent，以及问答是否需要知识库。"""

from __future__ import annotations

import re

from .. import db

# 倾向需要工具 / 多步执行的启发式关键词（中英）
_AGENT_HINTS = re.compile(
    r"("
    r"计算|算出|算一下|加减|相差|几天|星期|周几|倒计时|距离.*天|"
    r"联网|上网搜|搜一下网|多步|整理成表|画.*图|生成.*ppt|写.*脚本|"
    r"calculate|countdown|web.?search|multi[- ]?step"
    r")",
    re.IGNORECASE,
)

# 明确指向资料 / 知识库
_KB_EXPLICIT = re.compile(
    r"("
    r"知识库|文档|资料|手册|规范|政策|规程|说明书|制度|依据|根据|"
    r"我们公司|本公司|本项目|产品说明"
    r")",
    re.IGNORECASE,
)

# 寒暄 / 无实质内容，不走检索
_CHITCHAT = re.compile(
    r"^(你好|您好|嗨+|hi\b|hello|hey|在吗|早上好|中午好|下午好|晚上好|"
    r"谢谢|感谢|拜拜|再见|哈哈+|呵呵|嗯+|好的|ok|okay|谢谢你)"
    r"[\s!！.。?？~～]*$",
    re.IGNORECASE,
)

# 自动选库上限（与请求体 max_length 对齐）
_MAX_AUTO_KBS = 10


def needs_agent(message: str) -> bool:
    text = (message or "").strip()
    if not text:
        return False
    if _AGENT_HINTS.search(text):
        return True
    # 较长指令倾向多步 Agent
    return len(text) >= 80


def needs_knowledge(message: str) -> bool:
    """是否值得尝试知识库检索（寒暄跳过；明确提及或实质问题则尝试）。"""
    text = (message or "").strip()
    if not text or _CHITCHAT.match(text):
        return False
    if _KB_EXPLICIT.search(text):
        return True
    # 带问号或有一定长度的实质问题，默认尝试知识库
    if "?" in text or "？" in text:
        return True
    return len(text) >= 6


def resolve_mode(requested: str, message: str, kb_ids: list[int] | None = None) -> str:
    """返回实际模式：chat | agent。

    requested: auto / agent / chat
    kb_ids 保留兼容；auto 下不再因预选库强制走 agent，由问答路径自行决定是否 RAG。
    """
    _ = kb_ids
    mode = (requested or "auto").strip().lower()
    if mode == "agent":
        return "agent"
    if mode == "chat":
        return "chat"
    # auto：按意图分流
    if needs_agent(message):
        return "agent"
    return "chat"


def auto_kb_ids_for_user(user_id: int, message: str, limit: int = _MAX_AUTO_KBS) -> list[int]:
    """按意图为用户挑选可检索知识库；寒暄或不需要知识时返回空列表。"""
    if not needs_knowledge(message):
        return []
    rows = db.list_knowledge_bases(user_id)
    ids = [int(r["id"]) for r in rows if int(r.get("doc_count") or 0) > 0]
    return ids[: max(0, limit)]
