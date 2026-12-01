"""日期/时间工具。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from .base import ToolContext, ToolSpecError, register

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _parse_date(value: str | None, field: str) -> date:
    if not value:
        return date.today()
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ToolSpecError(f"{field} 应为 YYYY-MM-DD 格式，收到：{value}") from exc


@register(
    name="datetime",
    description=(
        "日期时间工具。"
        "用于「今天/某日期是星期几、两个日期相差几天、某日期加减 N 天后的日期」。"
        "需要精确日期推算时必须调用它，不要靠心算。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["now", "date_add", "date_diff"],
                "description": "now=当前日期时间；date_add=日期加减天数；date_diff=两日期相差天数",
            },
            "date": {
                "type": "string",
                "description": "起始/参照日期 YYYY-MM-DD；省略表示今天",
            },
            "date2": {
                "type": "string",
                "description": "date_diff 的结束日期 YYYY-MM-DD",
            },
            "days": {
                "type": "integer",
                "description": "date_add 的天数，可为负数",
            },
        },
        "required": ["action"],
    },
    risk="read",
    timeout_seconds=5.0,
)
def datetime_tool(_ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    action = args["action"]
    if action == "now":
        now = datetime.now().replace(microsecond=0)
        return {
            "ok": True,
            "observation": (
                f"当前时间：{now.isoformat(sep=' ')}，"
                f"{_WEEKDAYS[now.weekday()]}，年份 {now.year}"
            ),
            "data": {
                "datetime": now.isoformat(sep=" "),
                "weekday": _WEEKDAYS[now.weekday()],
            },
        }

    if action == "date_add":
        if "days" not in args:
            raise ToolSpecError("date_add 需要 days 参数")
        base = _parse_date(args.get("date"), "date")
        result = base + timedelta(days=int(args["days"]))
        return {
            "ok": True,
            "observation": (
                f"{base.isoformat()} 加上 {int(args['days'])} 天 = "
                f"{result.isoformat()}（{_WEEKDAYS[result.weekday()]}）"
            ),
            "data": {"date": result.isoformat(), "weekday": _WEEKDAYS[result.weekday()]},
        }

    if action == "date_diff":
        if not args.get("date2"):
            raise ToolSpecError("date_diff 需要 date 与 date2 两个日期")
        d1 = _parse_date(args.get("date"), "date")
        d2 = _parse_date(args.get("date2"), "date2")
        delta = (d2 - d1).days
        return {
            "ok": True,
            "observation": f"{d1.isoformat()} 到 {d2.isoformat()} 相差 {delta} 天",
            "data": {"days": delta, "date": d1.isoformat(), "date2": d2.isoformat()},
        }

    raise ToolSpecError(f"不支持的 action：{action}")
