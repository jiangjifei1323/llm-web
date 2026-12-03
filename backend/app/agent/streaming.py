"""Agent 流式合并与共享小工具。"""

from __future__ import annotations

import json
import time
from typing import Any

from .. import db

SYSTEM_PROMPT = (
    "你是一名乐于助人的任务执行助手，请用简体中文回答。\n"
    "你可以调用工具完成任务；需要检索知识库、日期/数值计算、联网搜索、读写工作区文件"
    "或经批准的 HTTP 请求时必须使用对应工具，不要臆造结果，也不要声称自己不会读写文件。\n"
    "读写文件：用 file_read / file_write，path 为工作区内相对路径（如 notes/hello.txt）；"
    "file_write 提交后可能需用户批准才会真正写入。\n"
    "若用户目标含糊、缺少关键约束（时间/对象/路径/范围/输出格式等）或存在多种合理解释，"
    "必须先调用 ask_user 向用户提出一个清晰问题并等待补充，禁止臆测后直接执行。\n"
    "请尽量按给定计划推进；若计划某步不可行，可调整工具用法后继续。\n"
    "完成任务后直接给出最终回答；若引用了知识库或联网搜索资料，请标注来源编号如 [1]，"
    "编号须与工具结果中的 [n] 一致；联网来源请使用工具给出的真实 URL，禁止编造链接。"
)


class DeltaCoalescer:
    """合并过碎的 token 增量，减少 agent_events 写入次数。"""

    def __init__(
        self,
        task_id: str,
        *,
        min_chars: int = 24,
        max_interval_s: float = 0.12,
    ) -> None:
        self._task_id = task_id
        self._min_chars = min_chars
        self._max_interval_s = max_interval_s
        self._parts: list[str] = []
        self._last_flush = time.monotonic()
        self.emitted = False

    def push(self, delta: str) -> None:
        if not delta:
            return
        self._parts.append(delta)
        joined_len = sum(len(p) for p in self._parts)
        now = time.monotonic()
        if (
            joined_len >= self._min_chars
            or now - self._last_flush >= self._max_interval_s
        ):
            self.flush()

    def discard(self) -> None:
        self._parts.clear()

    def flush(self) -> None:
        if not self._parts:
            return
        text = "".join(self._parts)
        self._parts.clear()
        self._last_flush = time.monotonic()
        db.append_event(self._task_id, "message.delta", {"delta": text})
        self.emitted = True


class PausedForApproval(Exception):
    """内部控制流：任务已挂起等待审批。"""


def parse_kb_ids(raw: str | None) -> list[int]:
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [int(x) for x in data]


def match_step_key(plan: list[dict], tool_name: str) -> str | None:
    for step in plan:
        if tool_name in (step.get("tools") or []):
            return str(step.get("id"))
    return None


def dedupe_sources(sources: list[dict]) -> list[dict]:
    unique: list[dict] = []
    seen: set[str] = set()
    for s in sources:
        url = str(s.get("url") or "").strip()
        if s.get("type") == "web" or url:
            key = (
                f"web:{url}"
                if url
                else f"web:{s.get('title') or s.get('filename')}:{str(s.get('content') or '')[:80]}"
            )
        else:
            key = f"kb:{s.get('document_id')}:{str(s.get('content') or '')[:80]}"
        if key in seen:
            continue
        seen.add(key)
        unique.append(s)
    return unique
