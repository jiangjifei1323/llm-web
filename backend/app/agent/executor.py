"""Agent 执行内核：规划循环、工具批处理与 HITL。"""

from __future__ import annotations

import json
import logging
from typing import Any

from .. import db
from ..db.base import _now
from ..llm import chat_with_tools_stream, get_model_name
from . import config
from .planner import replan_llm
from .streaming import (
    SYSTEM_PROMPT,
    DeltaCoalescer,
    PausedForApproval,
    dedupe_sources,
    match_step_key,
)
from .tools import (
    ToolContext,
    digest,
    enabled_tools,
    execute,
    get_tool,
    needs_approval,
)

logger = logging.getLogger(__name__)


class AgentExecutor:
    """TaskRunner 混入：负责任务执行与审批恢复。"""

    def _resume_after_approval(
        self, task_id: str, task: Any, checkpoint: dict[str, Any]
    ) -> None:
        resolution = checkpoint.get("approval_resolution") or {}
        action = resolution.get("action")
        current = checkpoint.get("current_call") or {}
        messages = list(checkpoint.get("messages") or [])
        plan = list(checkpoint.get("plan") or [])
        kb_ids = list(checkpoint.get("kb_ids") or [])
        remaining = list(checkpoint.get("remaining_calls") or [])
        collected_sources = list(checkpoint.get("collected_sources") or [])
        observations = list(checkpoint.get("observations") or [])
        total_usage = dict(
            checkpoint.get("total_usage")
            or {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        )
        replan_round = int(checkpoint.get("replan_round") or 0)
        tool_fail_count = int(checkpoint.get("tool_fail_count") or 0)
        tool_call_count = int(checkpoint.get("tool_call_count") or 0)
        seen_signatures = set(checkpoint.get("seen_signatures") or [])
        tools_used = set(checkpoint.get("tools_used") or [])

        user = db.get_user_by_id(task.user_id)
        ctx = ToolContext(
            user_id=task.user_id,
            task_id=task_id,
            conversation_id=task.conversation_id,
            kb_ids=kb_ids,
            is_admin=bool(user.is_admin) if user else False,
        )

        # 处理当前待审批调用
        call_id = str(current.get("id") or "call_0")
        name = str(current.get("name") or "")
        args = resolution.get("args") if action == "edit" else current.get("args")
        if not isinstance(args, dict):
            args = dict(current.get("args") or {})

        if action == "reject":
            obs = json.dumps(
                {
                    "error": "rejected",
                    "message": resolution.get("reason") or "用户拒绝执行该工具",
                },
                ensure_ascii=False,
            )
            tool_fail_count += 1
            db.log_tool_call(
                task_id=task_id,
                tool_name=name,
                args=args,
                observation=obs,
                ok=False,
                risk=(get_tool(name).risk if get_tool(name) else "external"),
                latency_ms=0,
                step_key=match_step_key(plan, name),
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
                },
            )
            observations.append(f"{name}: 用户拒绝")
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": obs,
                }
            )
        else:
            # approve / edit
            db.append_event(
                task_id,
                "tool.started",
                {"tool": name, "args": args, "tool_call_id": call_id, "approved": True},
            )
            result = execute(name, ctx, args, approved=True)
            tool_call_count += 1
            tools_used.add(name)
            if not result.ok:
                tool_fail_count += 1
            db.log_tool_call(
                task_id=task_id,
                tool_name=name,
                args=args,
                observation=result.observation,
                ok=result.ok,
                risk=(get_tool(name).risk if get_tool(name) else "external"),
                latency_ms=result.latency_ms,
                step_key=match_step_key(plan, name),
            )
            snap = db.get_task(task_id)
            db.update_task(
                task_id,
                used_tool_calls=(snap.used_tool_calls if snap else 0) + 1,
            )
            summary = digest(result.observation)
            observations.append(f"{name}: {summary}")
            db.append_event(
                task_id,
                "tool.finished",
                {
                    "tool": name,
                    "ok": result.ok,
                    "summary": summary,
                    "tool_call_id": call_id,
                    "latency_ms": result.latency_ms,
                    "approved": True,
                },
            )
            if result.data and isinstance(result.data.get("sources"), list):
                collected_sources.extend(result.data["sources"])
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": result.observation,
                }
            )

        # 继续执行同批剩余工具（可能再次挂起）
        try:
            cont = self._continue_tool_batch(
                task_id,
                task,
                ctx,
                plan,
                messages,
                remaining,
                collected_sources,
                observations,
                tool_fail_count,
                tool_call_count,
                seen_signatures,
                tools_used,
                total_usage,
                replan_round,
                kb_ids,
            )
        except PausedForApproval:
            return

        collected_sources = cont["collected_sources"]
        observations = cont["observations"]
        messages = cont["messages"]
        tool_fail_count = cont["tool_fail_count"]
        tool_call_count = cont["tool_call_count"]
        seen_signatures = cont["seen_signatures"]
        tools_used = cont["tools_used"]

        # 清掉审批检查点，继续 tool loop
        db.set_checkpoint(task_id, None)
        db.set_pending_approval(task_id, None)

        try:
            loop_answer, sources, usage, meta = self._tool_loop(
                task_id,
                task,
                kb_ids,
                plan,
                messages=messages,
                seed_meta={
                    "tool_fail_count": tool_fail_count,
                    "tool_call_count": tool_call_count,
                    "seen_signatures": seen_signatures,
                    "tools_used": tools_used,
                    "observations": observations,
                    "collected_sources": collected_sources,
                },
                replan_round=replan_round,
                outer_usage=total_usage,
            )
        except PausedForApproval:
            return

        total_usage["input_tokens"] += usage.get("input_tokens", 0)
        total_usage["output_tokens"] += usage.get("output_tokens", 0)
        total_usage["total_tokens"] += usage.get("total_tokens", 0)
        collected_sources.extend(sources)
        observations.extend(meta.get("observations") or [])

        state = {
            "plan": plan,
            "kb_ids": kb_ids,
            "collected_sources": collected_sources,
            "observations": observations,
            "total_usage": total_usage,
            "replan_round": replan_round,
            "answer": loop_answer,
            "last_meta": meta,
        }
        try:
            self._run_outer_loop(task_id, task, state, skip_first_tool_loop=True)
        except PausedForApproval:
            return

    def _run_outer_loop(
        self,
        task_id: str,
        task: Any,
        state: dict[str, Any],
        *,
        skip_first_tool_loop: bool = False,
    ) -> None:
        plan = state["plan"]
        kb_ids = state["kb_ids"]
        collected_sources: list = state["collected_sources"]
        observations: list = state["observations"]
        total_usage: dict = state["total_usage"]
        replan_round = int(state["replan_round"])
        answer = state.get("answer") or ""
        last_meta = state.get("last_meta") or {
            "tool_fail_count": 0,
            "tool_call_count": 0,
            "repeated_tool": False,
            "observations": [],
        }

        first = True
        while True:
            if self._should_stop(task_id):
                self._fail_or_cancel(task_id)
                return

            if not (first and skip_first_tool_loop):
                loop_answer, sources, usage, meta = self._tool_loop(
                    task_id, task, kb_ids, plan
                )
                total_usage["input_tokens"] += usage.get("input_tokens", 0)
                total_usage["output_tokens"] += usage.get("output_tokens", 0)
                total_usage["total_tokens"] += usage.get("total_tokens", 0)
                collected_sources.extend(sources)
                observations.extend(meta.get("observations") or [])
                answer = loop_answer
                last_meta = meta
            first = False

            if self._should_stop(task_id):
                self._fail_or_cancel(task_id)
                return

            need_replan, reason = self._should_replan(last_meta, answer, replan_round)
            if not need_replan:
                break

            # 上一轮若已流式推送过回答，重规划前清空前端内容，避免新旧文本拼接
            if last_meta.get("answer_streamed"):
                db.append_event(task_id, "message.reset", {})

            replan_round += 1
            snap = db.get_task(task_id)
            db.update_task(
                task_id,
                replan_count=(getattr(snap, "replan_count", 0) or 0) + 1,
            )
            replan_usage: dict[str, Any] = {}
            plan, plan_source = replan_llm(
                task.input,
                kb_ids,
                plan,
                reason,
                observations,
                usage_out=replan_usage,
            )
            self._account_plan_llm(task_id, task, replan_usage)
            total_usage["input_tokens"] += int(replan_usage.get("input_tokens") or 0)
            total_usage["output_tokens"] += int(replan_usage.get("output_tokens") or 0)
            total_usage["total_tokens"] += int(replan_usage.get("total_tokens") or 0)
            self._persist_plan(
                task_id, plan, source=plan_source, revised=True, reason=reason
            )
            state["plan"] = plan

        self._complete_task(
            task_id,
            task,
            plan,
            answer,
            collected_sources,
            total_usage,
            answer_streamed=bool(last_meta.get("answer_streamed")),
        )

    def _complete_task(
        self,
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
        # 最终回答已在生成时按增量推送；仅兜底文案在此整段补发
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
                self._emit_step(
                    task_id,
                    step,
                    "succeeded",
                    output_summary=digest(answer or "", 200),
                )

    def _pause_for_approval(
        self,
        task_id: str,
        *,
        plan: list[dict],
        messages: list[dict],
        kb_ids: list[int],
        current_call: dict,
        remaining_calls: list[dict],
        collected_sources: list,
        observations: list,
        total_usage: dict,
        replan_round: int,
        tool_fail_count: int,
        tool_call_count: int,
        seen_signatures: set[str],
        tools_used: set[str],
    ) -> None:
        tool = get_tool(str(current_call.get("name") or ""))
        risk = tool.risk if tool else "external"
        pending = {
            "tool": current_call.get("name"),
            "args": current_call.get("args") or {},
            "tool_call_id": current_call.get("id"),
            "risk": risk,
            "requested_at": _now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        checkpoint = {
            "plan": plan,
            "messages": messages,
            "kb_ids": kb_ids,
            "current_call": current_call,
            "remaining_calls": remaining_calls,
            "collected_sources": collected_sources,
            "observations": observations,
            "total_usage": total_usage,
            "replan_round": replan_round,
            "tool_fail_count": tool_fail_count,
            "tool_call_count": tool_call_count,
            "seen_signatures": list(seen_signatures),
            "tools_used": list(tools_used),
            "approval_resolution": None,
        }
        db.set_checkpoint(task_id, checkpoint)
        db.set_pending_approval(task_id, pending)
        db.update_task(task_id, status="awaiting_approval")
        db.append_event(task_id, "approval.required", pending)
        raise PausedForApproval()

    def _continue_tool_batch(
        self,
        task_id: str,
        task: Any,
        ctx: ToolContext,
        plan: list[dict],
        messages: list[dict],
        remaining: list[dict],
        collected_sources: list,
        observations: list,
        tool_fail_count: int,
        tool_call_count: int,
        seen_signatures: set[str],
        tools_used: set[str],
        total_usage: dict,
        replan_round: int,
        kb_ids: list[int],
    ) -> dict[str, Any]:
        i = 0
        while i < len(remaining):
            if self._should_stop(task_id):
                break
            call = remaining[i]
            name = str(call.get("name") or "")
            args = dict(call.get("args") or {})
            call_id = str(call.get("id") or f"call_{i}")
            if needs_approval(name):
                self._pause_for_approval(
                    task_id,
                    plan=plan,
                    messages=messages,
                    kb_ids=kb_ids,
                    current_call={"id": call_id, "name": name, "args": args},
                    remaining_calls=remaining[i + 1 :],
                    collected_sources=collected_sources,
                    observations=observations,
                    total_usage=total_usage,
                    replan_round=replan_round,
                    tool_fail_count=tool_fail_count,
                    tool_call_count=tool_call_count,
                    seen_signatures=seen_signatures,
                    tools_used=tools_used,
                )
            sig = f"{name}:{json.dumps(args, ensure_ascii=False, sort_keys=True)}"
            seen_signatures.add(sig)
            db.append_event(
                task_id,
                "tool.started",
                {"tool": name, "args": args, "tool_call_id": call_id},
            )
            result = execute(name, ctx, args, approved=False)
            tool_call_count += 1
            tools_used.add(name)
            if not result.ok:
                tool_fail_count += 1
            risk = get_tool(name).risk if get_tool(name) else "read"
            db.log_tool_call(
                task_id=task_id,
                tool_name=name,
                args=args,
                observation=result.observation,
                ok=result.ok,
                risk=risk,
                latency_ms=result.latency_ms,
                step_key=match_step_key(plan, name),
            )
            snap = db.get_task(task_id)
            db.update_task(
                task_id,
                used_tool_calls=(snap.used_tool_calls if snap else 0) + 1,
            )
            summary = digest(result.observation)
            observations.append(f"{name}: {summary}")
            db.append_event(
                task_id,
                "tool.finished",
                {
                    "tool": name,
                    "ok": result.ok,
                    "summary": summary,
                    "tool_call_id": call_id,
                    "latency_ms": result.latency_ms,
                },
            )
            if result.data and isinstance(result.data.get("sources"), list):
                collected_sources.extend(result.data["sources"])
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": result.observation,
                }
            )
            i += 1
        return {
            "messages": messages,
            "collected_sources": collected_sources,
            "observations": observations,
            "tool_fail_count": tool_fail_count,
            "tool_call_count": tool_call_count,
            "seen_signatures": seen_signatures,
            "tools_used": tools_used,
        }

    def _account_plan_llm(
        self, task_id: str, task: Any, usage: dict[str, Any]
    ) -> None:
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

    def _persist_plan(
        self,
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
            self._emit_step(task_id, step, "pending")

    def _emit_step(
        self,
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

    def _should_stop(self, task_id: str) -> bool:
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

    def _fail_or_cancel(self, task_id: str) -> None:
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

    def _should_replan(
        self, meta: dict[str, Any], answer: str, replan_round: int
    ) -> tuple[bool, str]:
        if replan_round >= config.AGENT_MAX_REPLANS:
            return False, ""
        fail_count = int(meta.get("tool_fail_count") or 0)
        tool_calls = int(meta.get("tool_call_count") or 0)
        repeated = bool(meta.get("repeated_tool"))
        weak = (
            (not answer)
            or answer.startswith("任务未在预算内")
            or answer == "未能生成回答。"
        )
        if repeated:
            return True, "检测到重复无效的工具调用，需要调整计划"
        if fail_count >= 2:
            return True, f"连续/多次工具失败（{fail_count} 次），需要重规划"
        if fail_count >= 1 and weak:
            return True, "工具调用失败且未得到有效最终回答"
        if tool_calls == 0 and weak:
            return True, "未调用工具且回答不足，尝试更明确的计划"
        return False, ""

    def _tool_loop(
        self,
        task_id: str,
        task: Any,
        kb_ids: list[int],
        plan: list[dict],
        *,
        messages: list[dict[str, Any]] | None = None,
        seed_meta: dict[str, Any] | None = None,
        replan_round: int = 0,
        outer_usage: dict[str, int] | None = None,
    ) -> tuple[str, list[dict], dict[str, int], dict[str, Any]]:
        tools = enabled_tools()
        tool_schemas = [t.as_openai_tool() for t in tools]
        user = db.get_user_by_id(task.user_id)
        ctx = ToolContext(
            user_id=task.user_id,
            task_id=task_id,
            conversation_id=task.conversation_id,
            kb_ids=kb_ids,
            is_admin=bool(user.is_admin) if user else False,
        )

        if messages is None:
            history = db.load_conversation_messages(task.conversation_id)[-20:]
            plan_hint = "；".join(f"{s.get('id')}:{s.get('title')}" for s in plan)
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT + f"\n当前计划：{plan_hint}"},
                *history,
                {"role": "user", "content": task.input},
            ]

        for step in plan:
            if step.get("kind") == "tool":
                self._emit_step(task_id, step, "running")

        seed = seed_meta or {}
        collected_sources: list[dict] = list(seed.get("collected_sources") or [])
        observations: list[str] = list(seed.get("observations") or [])
        total_in = 0
        total_out = 0
        final_answer = ""
        answer_streamed = False
        tool_fail_count = int(seed.get("tool_fail_count") or 0)
        tool_call_count = int(seed.get("tool_call_count") or 0)
        seen_signatures: set[str] = set(seed.get("seen_signatures") or [])
        repeated_tool = False
        tools_used: set[str] = set(seed.get("tools_used") or [])
        usage_bucket = outer_usage or {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
        }

        for _ in range(config.AGENT_MAX_LLM_CALLS):
            if self._should_stop(task_id):
                break

            delta_buf = DeltaCoalescer(task_id)
            result = chat_with_tools_stream(
                messages,
                tool_schemas,
                on_delta=delta_buf.push,
                should_stop=lambda: self._should_stop(task_id),
            )
            total_in += result.usage.input_tokens
            total_out += result.usage.output_tokens
            snap = db.get_task(task_id)
            db.update_task(
                task_id,
                used_llm_calls=(snap.used_llm_calls if snap else 0) + 1,
                used_tokens=(snap.used_tokens if snap else 0)
                + result.usage.total_tokens,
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

            if result.tool_calls:
                # 工具轮不应留下最终回答增量
                if delta_buf.emitted:
                    db.append_event(task_id, "message.reset", {})
                delta_buf.discard()
            else:
                delta_buf.flush()
                final_answer = (result.answer or "").strip()
                answer_streamed = delta_buf.emitted
                # 流式中途被取消/中断且尚未推送时，仍保证有一次增量
                if final_answer and not answer_streamed:
                    db.append_event(
                        task_id, "message.delta", {"delta": final_answer}
                    )
                    answer_streamed = True
                break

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
                    "tool_calls": [
                        {**c, "type": "tool_call"} for c in call_dicts
                    ],
                }
            )

            # 逐个执行；遇需审批则挂起
            for idx, call in enumerate(call_dicts):
                if self._should_stop(task_id):
                    break
                name = call["name"]
                args = dict(call.get("args") or {})
                call_id = call["id"]
                if needs_approval(name):
                    self._pause_for_approval(
                        task_id,
                        plan=plan,
                        messages=messages,
                        kb_ids=kb_ids,
                        current_call={"id": call_id, "name": name, "args": args},
                        remaining_calls=call_dicts[idx + 1 :],
                        collected_sources=collected_sources,
                        observations=observations,
                        total_usage={
                            "input_tokens": usage_bucket.get("input_tokens", 0)
                            + total_in,
                            "output_tokens": usage_bucket.get("output_tokens", 0)
                            + total_out,
                            "total_tokens": usage_bucket.get("total_tokens", 0)
                            + total_in
                            + total_out,
                        },
                        replan_round=replan_round,
                        tool_fail_count=tool_fail_count,
                        tool_call_count=tool_call_count,
                        seen_signatures=seen_signatures,
                        tools_used=tools_used,
                    )

                sig = f"{name}:{json.dumps(args, ensure_ascii=False, sort_keys=True)}"
                if sig in seen_signatures:
                    repeated_tool = True
                seen_signatures.add(sig)

                step_key = match_step_key(plan, name)
                db.append_event(
                    task_id,
                    "tool.started",
                    {
                        "tool": name,
                        "args": args,
                        "tool_call_id": call_id,
                        "step_id": step_key,
                    },
                )
                tool_result = execute(name, ctx, args, approved=False)
                tool_call_count += 1
                tools_used.add(name)
                if not tool_result.ok:
                    tool_fail_count += 1
                risk = get_tool(name).risk if get_tool(name) else "read"
                db.log_tool_call(
                    task_id=task_id,
                    tool_name=name,
                    args=args,
                    observation=tool_result.observation,
                    ok=tool_result.ok,
                    risk=risk,
                    latency_ms=tool_result.latency_ms,
                    step_key=step_key,
                )
                snap = db.get_task(task_id)
                db.update_task(
                    task_id,
                    used_tool_calls=(snap.used_tool_calls if snap else 0) + 1,
                )
                summary = digest(tool_result.observation)
                observations.append(f"{name}: {summary}")
                db.append_event(
                    task_id,
                    "tool.finished",
                    {
                        "tool": name,
                        "ok": tool_result.ok,
                        "summary": summary,
                        "tool_call_id": call_id,
                        "latency_ms": tool_result.latency_ms,
                        "step_id": step_key,
                    },
                )
                if tool_result.data and isinstance(
                    tool_result.data.get("sources"), list
                ):
                    collected_sources.extend(tool_result.data["sources"])
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": name,
                        "content": tool_result.observation,
                    }
                )
        else:
            if not final_answer:
                final_answer = "任务未在预算内完成，请缩小问题范围后重试。"

        if not final_answer:
            final_answer = "未能生成回答。"

        for step in plan:
            if step.get("kind") != "tool":
                continue
            step_tools = set(step.get("tools") or [])
            if step_tools & tools_used:
                self._emit_step(
                    task_id, step, "succeeded", output_summary="已执行相关工具"
                )
            elif tool_fail_count and step_tools:
                self._emit_step(
                    task_id, step, "failed", output_summary="相关工具未成功完成"
                )
            else:
                self._emit_step(
                    task_id, step, "skipped", output_summary="本轮未执行该步骤工具"
                )

        return (
            final_answer,
            dedupe_sources(collected_sources)[:8],
            {
                "input_tokens": total_in,
                "output_tokens": total_out,
                "total_tokens": total_in + total_out,
            },
            {
                "tool_fail_count": tool_fail_count,
                "tool_call_count": tool_call_count,
                "repeated_tool": repeated_tool,
                "observations": observations,
                "answer_streamed": answer_streamed,
            },
        )

