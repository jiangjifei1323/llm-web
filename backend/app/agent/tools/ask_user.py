"""向用户追问补充信息（始终走 HITL interrupt，不直接“执行”）。"""

from __future__ import annotations

from typing import Any

from .base import ToolContext, ToolSpecError, register


@register(
    name="ask_user",
    description=(
        "当任务目标含糊、缺少关键约束（时间/对象/范围/格式等）或存在多种合理解释时，"
        "必须调用本工具向用户提出一个清晰问题并等待补充，禁止臆测后继续。"
        "不要用于闲聊；每次只问一个最关键的问题。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "向用户提出的问题（简体中文，简洁明确）",
            },
            "options": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选的快捷选项（没有则省略）；用户仍可自由输入",
            },
            "context": {
                "type": "string",
                "description": "为何需要该信息的一句话说明（可选）",
            },
        },
        "required": ["question"],
    },
    risk="read",
    timeout_seconds=5.0,
    idempotent=True,
)
def ask_user(_ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    # 正常路径由 tools 节点 interrupt 后注入用户答复；若直调则视为协议错误
    question = str(args.get("question") or "").strip()
    if not question:
        raise ToolSpecError("question 不能为空")
    raise ToolSpecError(
        "ask_user 需要等待用户补充信息，不能在未获答复时直接执行"
    )
