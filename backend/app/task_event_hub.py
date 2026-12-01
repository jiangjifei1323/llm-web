"""单机进程内任务事件通知：SSE 等待 / Worker 写入后唤醒。

事件仍以数据库 agent_events 为权威来源（游标重连、审计）；
本模块只消除「定时 sleep 空转查库」。
"""

from __future__ import annotations

import threading

_registry_lock = threading.Lock()
_conditions: dict[str, threading.Condition] = {}


def _condition_for(task_id: str) -> threading.Condition:
    with _registry_lock:
        cond = _conditions.get(task_id)
        if cond is None:
            cond = threading.Condition()
            _conditions[task_id] = cond
        return cond


def notify_task(task_id: str) -> None:
    """有新事件（或终态）时唤醒该任务上所有 SSE 等待者。"""
    cond = _condition_for(task_id)
    with cond:
        cond.notify_all()


def wait_task(task_id: str, timeout: float) -> bool:
    """阻塞至多 timeout 秒；被 notify 或超时返回。

    返回值 True 表示 wait 在超时前返回（含虚假唤醒），False 表示超时。
    调用方仍应查库确认是否有新事件。
    """
    if timeout <= 0:
        return True
    cond = _condition_for(task_id)
    with cond:
        return bool(cond.wait(timeout=timeout))


def discard_task(task_id: str) -> None:
    """任务结束后释放 Condition，避免长期堆积。"""
    with _registry_lock:
        _conditions.pop(task_id, None)
