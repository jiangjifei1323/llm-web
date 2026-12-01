"""同进程有界 Worker + Agent 任务调度。"""

from __future__ import annotations

import logging
import queue
import threading
from datetime import datetime, timedelta
from typing import Any

from .. import db
from ..db.base import _now
from ..llm import get_model_name
from . import config
from .executor import AgentExecutor
from .planner import build_plan_llm
from .streaming import PausedForApproval, parse_kb_ids

logger = logging.getLogger(__name__)


class TaskRunner(AgentExecutor):
    def __init__(self) -> None:
        self._queue: queue.Queue[str] = queue.Queue()
        self._workers: list[threading.Thread] = []
        self._shutdown = threading.Event()
        self._pending_retry_ids: list[str] = []

    @property
    def running(self) -> bool:
        return bool(self._workers)

    def start(self) -> None:
        if not config.AGENT_ENABLED:
            logger.warning("AGENT_ENABLED=false，Agent 执行器未启动")
            return
        if self._workers:
            return
        self._shutdown.clear()
        for i in range(config.AGENT_WORKERS):
            t = threading.Thread(
                target=self._worker_loop,
                name=f"agent-worker-{i}",
                daemon=True,
            )
            t.start()
            self._workers.append(t)
        logger.info("Agent 执行器已启动：workers=%d", config.AGENT_WORKERS)

    def stop(self) -> None:
        self._shutdown.set()
        self._workers.clear()

    def submit(self, task_id: str) -> bool:
        if not self.running:
            return False
        self._queue.put(task_id)
        return True

    def recover_stale_tasks(self) -> int:
        self._expire_approvals()
        stale = db.list_created_or_running_tasks()
        retried = 0
        failed = 0
        for snap in stale:
            task_id = snap["id"]
            retry_count = int(snap.get("retry_count") or 0)
            if snap.get("cancel_requested"):
                db.mark_cancelled(task_id, "服务重启前已请求取消")
                db.append_event(task_id, "task.cancelled", {"reason": "cancel_on_restart"})
                failed += 1
                continue
            if retry_count < config.AGENT_MAX_RETRIES:
                db.update_task(
                    task_id,
                    status="created",
                    retry_count=retry_count + 1,
                    error=None,
                )
                db.append_event(
                    task_id,
                    "task.resumed",
                    {
                        "reason": "worker_restart",
                        "retry_count": retry_count + 1,
                        "max_retries": config.AGENT_MAX_RETRIES,
                    },
                )
                retried += 1
            else:
                db.update_task(
                    task_id,
                    status="failed",
                    error=f"服务重启后重试次数已达上限（{config.AGENT_MAX_RETRIES}），任务终止",
                )
                db.append_event(
                    task_id,
                    "task.failed",
                    {"error": "服务重启后重试次数已达上限", "retry_count": retry_count},
                )
                failed += 1
        if stale:
            logger.warning("遗留 Agent 任务：将重试 %d 个，终止 %d 个", retried, failed)
        self._pending_retry_ids = [
            s["id"]
            for s in stale
            if (s.get("retry_count") or 0) < config.AGENT_MAX_RETRIES
            and not s.get("cancel_requested")
        ]
        return retried

    def _expire_approvals(self) -> int:
        if config.HITL_TIMEOUT_MINUTES <= 0:
            return 0
        n = 0
        for snap in db.list_awaiting_approval_tasks():
            pending = snap.get("pending_approval") or {}
            requested_at = pending.get("requested_at")
            if not requested_at:
                continue
            try:
                ts = datetime.strptime(requested_at, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if _now() - ts >= timedelta(minutes=config.HITL_TIMEOUT_MINUTES):
                db.update_task(
                    snap["id"],
                    status="failed",
                    error="人工审批超时",
                    pending_approval_json=None,
                )
                db.append_event(
                    snap["id"],
                    "task.failed",
                    {"error": "人工审批超时"},
                )
                n += 1
        return n

    def enqueue_recovered(self) -> int:
        ids = self._pending_retry_ids
        self._pending_retry_ids = []
        n = 0
        for task_id in ids:
            task = db.get_task(task_id)
            if task and task.status == "created" and self.submit(task_id):
                n += 1
        if n:
            logger.info("已重新入队 %d 个 Agent 任务", n)
        return n

    def _worker_loop(self) -> None:
        while not self._shutdown.is_set():
            try:
                task_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.run_task(task_id)
            except Exception:  # noqa: BLE001
                logger.exception("worker 执行任务 %s 时抛出未捕获异常", task_id)
            finally:
                self._queue.task_done()

    def run_task(self, task_id: str) -> None:
        task = db.get_task(task_id)
        if task is None:
            return
        if task.status not in ("created", "running"):
            return

        checkpoint = db.get_checkpoint(task_id)
        if checkpoint and checkpoint.get("approval_resolution"):
            db.update_task(task_id, status="running")
            db.append_event(
                task_id,
                "task.resumed",
                {"reason": "approval_resolved", "model": get_model_name()},
            )
            try:
                self._resume_after_approval(task_id, task, checkpoint)
            except Exception as exc:  # noqa: BLE001
                logger.exception("任务 %s 审批恢复失败", task_id)
                db.update_task(task_id, status="failed", error=str(exc))
                db.append_event(task_id, "task.failed", {"error": str(exc)})
            return

        db.update_task(task_id, status="running")
        db.append_event(
            task_id,
            "task.started",
            {
                "model": get_model_name(),
                "retry_count": getattr(task, "retry_count", 0) or 0,
            },
        )

        try:
            db.set_checkpoint(task_id, None)
            db.set_pending_approval(task_id, None)

            kb_ids = parse_kb_ids(task.kb_ids_json)
            plan_usage: dict[str, Any] = {}
            plan, plan_source = build_plan_llm(
                task.input, kb_ids, usage_out=plan_usage
            )
            self._account_plan_llm(task_id, task, plan_usage)
            self._persist_plan(task_id, plan, source=plan_source, revised=False)

            state = {
                "plan": plan,
                "kb_ids": kb_ids,
                "collected_sources": [],
                "observations": [],
                "total_usage": {
                    "input_tokens": int(plan_usage.get("input_tokens") or 0),
                    "output_tokens": int(plan_usage.get("output_tokens") or 0),
                    "total_tokens": int(plan_usage.get("total_tokens") or 0),
                },
                "replan_round": 0,
                "answer": "",
            }
            self._run_outer_loop(task_id, task, state)
        except PausedForApproval:
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("任务 %s 执行失败", task_id)
            db.update_task(task_id, status="failed", error=str(exc))
            db.append_event(task_id, "task.failed", {"error": str(exc)})


_runner = TaskRunner()


def get_runner() -> TaskRunner:
    return _runner


def start_runner() -> None:
    _runner.recover_stale_tasks()
    _runner.start()
    _runner.enqueue_recovered()


def stop_runner() -> None:
    _runner.stop()


def submit_task(task_id: str) -> bool:
    return _runner.submit(task_id)


def make_deadline():
    return _now() + timedelta(minutes=config.AGENT_DEADLINE_MINUTES)


def resolve_approval(
    task_id: str,
    *,
    action: str,
    args: dict[str, Any] | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """处理人工审批并重新入队。返回任务快照字段。"""
    task = db.get_task(task_id)
    if task is None:
        raise ValueError("任务不存在")
    if task.status != "awaiting_approval":
        raise ValueError("任务当前不在等待审批状态")
    pending = db.get_pending_approval(task_id)
    checkpoint = db.get_checkpoint(task_id)
    if not pending or not checkpoint:
        raise ValueError("缺少审批上下文")

    if config.HITL_TIMEOUT_MINUTES > 0:
        requested_at = pending.get("requested_at")
        if requested_at:
            try:
                ts = datetime.strptime(str(requested_at), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                ts = None
            if ts is not None and _now() - ts >= timedelta(
                minutes=config.HITL_TIMEOUT_MINUTES
            ):
                db.update_task(
                    task_id,
                    status="failed",
                    error="人工审批超时",
                    pending_approval_json=None,
                )
                db.append_event(task_id, "task.failed", {"error": "人工审批超时"})
                raise ValueError("人工审批已超时")

    action = action.strip().lower()
    if action not in ("approve", "reject", "edit"):
        raise ValueError("action 须为 approve / reject / edit")
    if action == "edit" and not isinstance(args, dict):
        raise ValueError("edit 必须提供 args 对象")

    resolution = {
        "action": action,
        "args": args if action == "edit" else pending.get("args"),
        "reason": reason,
        "resolved_at": _now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    checkpoint["approval_resolution"] = resolution
    db.set_checkpoint(task_id, checkpoint)
    db.set_pending_approval(task_id, None)
    db.update_task(task_id, status="running")
    db.append_event(
        task_id,
        "approval.resolved",
        {
            "action": action,
            "tool": pending.get("tool"),
            "args": resolution.get("args"),
            "reason": reason,
        },
    )
    if not submit_task(task_id):
        db.update_task(task_id, status="failed", error="Agent 执行器未启动")
        raise RuntimeError("Agent 执行器未启动")
    snap = db.list_task_snapshot(task_id)
    return snap or {"id": task_id, "status": "running"}
