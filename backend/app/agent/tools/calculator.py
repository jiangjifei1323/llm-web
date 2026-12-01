"""安全四则运算工具。"""

from __future__ import annotations

import ast
import operator
from typing import Any

from .base import ToolContext, ToolSpecError, register

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_MAX_POW = 12


def _eval_math(node: ast.AST) -> float | int:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_math(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_math(node.left)
        right = _eval_math(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > _MAX_POW:
            raise ToolSpecError("指数过大，已拒绝计算")
        return _BIN_OPS[type(node.op)](left, right)
    raise ToolSpecError("表达式只支持数字与 + - * / // % ** 与括号")


def _calc(expression: str) -> float | int:
    text = expression.strip()
    if not text:
        raise ToolSpecError("expression 不能为空")
    if not all(ch in "0123456789.+-*/%() " for ch in text):
        raise ToolSpecError("表达式包含不支持的字符")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise ToolSpecError(f"表达式无法解析：{exc.msg}") from exc
    return _eval_math(tree.body)


@register(
    name="calculator",
    description=(
        "安全四则运算计算器。"
        "用于任意算术表达式求值，如 (128+64)*3/8。"
        "需要精确数值时必须调用它，不要靠心算。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": "算术表达式，支持 + - * / // % ** 与括号，如 (128+64)*3/8",
            },
        },
        "required": ["expression"],
    },
    risk="read",
    timeout_seconds=5.0,
)
def calculator(_ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    value = _calc(str(args.get("expression") or ""))
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return {
        "ok": True,
        "observation": f"计算结果：{value}",
        "data": {"value": value},
    }
