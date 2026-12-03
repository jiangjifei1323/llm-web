"""沙箱内文件读写工具。

- file_read：risk=read，默认可直接执行
- file_write：risk=write，命中 HITL_RISKS 时需人工审批
路径仅允许 FILE_WORKSPACE 目录内，禁止跳出沙箱。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import config
from .base import ToolContext, ToolSpecError, register

_TEXT_EXTS = {
    ".txt",
    ".md",
    ".markdown",
    ".json",
    ".csv",
    ".log",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".py",
    ".js",
    ".ts",
    ".html",
    ".css",
    ".xml",
}


def _workspace_root() -> Path:
    raw = (config.FILE_WORKSPACE or "").strip()
    if not raw:
        raise ToolSpecError("未配置 FILE_WORKSPACE，拒绝文件工具")
    root = Path(raw).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _resolve_in_workspace(rel_path: str) -> Path:
    root = _workspace_root()
    rel = str(rel_path or "").strip().replace("\\", "/")
    if not rel or rel.startswith("/") or ":" in rel.split("/")[0]:
        raise ToolSpecError("路径须为工作区内的相对路径，例如 notes/todo.txt")
    # 禁止 .. 与空段穿越
    parts = [p for p in rel.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ToolSpecError("禁止使用 .. 跳出工作区")
    target = (root.joinpath(*parts)).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ToolSpecError("路径超出 FILE_WORKSPACE 沙箱") from exc
    return target


def _ensure_text_ext(path: Path) -> None:
    if path.suffix.lower() not in _TEXT_EXTS:
        raise ToolSpecError(
            f"仅允许文本类扩展名：{', '.join(sorted(_TEXT_EXTS))}"
        )


@register(
    name="file_read",
    description=(
        "读取 Agent 工作区内的文本文件内容。"
        "path 为相对路径（相对 FILE_WORKSPACE）；用于查看已有笔记、草稿或配置片段。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "工作区内相对路径，如 notes/draft.md",
            },
            "max_chars": {
                "type": "integer",
                "description": "最多返回字符数，默认取系统上限",
            },
        },
        "required": ["path"],
    },
    risk="read",
    timeout_seconds=10.0,
    idempotent=True,
)
def file_read(_ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_in_workspace(str(args.get("path") or ""))
    _ensure_text_ext(path)
    if not path.exists():
        return {
            "ok": False,
            "observation": f"文件不存在：{path.name}",
            "error": "not_found",
        }
    if not path.is_file():
        return {
            "ok": False,
            "observation": "路径不是文件",
            "error": "invalid_args",
        }
    size = path.stat().st_size
    if size > config.FILE_MAX_BYTES:
        return {
            "ok": False,
            "observation": (
                f"文件过大（{size} 字节），上限 {config.FILE_MAX_BYTES} 字节"
            ),
            "error": "too_large",
        }
    text = path.read_text(encoding="utf-8")
    max_chars = args.get("max_chars")
    limit = (
        int(max_chars)
        if isinstance(max_chars, int) and max_chars > 0
        else config.FILE_MAX_CHARS
    )
    truncated = len(text) > limit
    content = text[:limit]
    return {
        "ok": True,
        "path": str(path.relative_to(_workspace_root())).replace("\\", "/"),
        "chars": len(content),
        "truncated": truncated,
        "content": content,
    }


@register(
    name="file_write",
    description=(
        "向 Agent 工作区写入或覆盖文本文件（创建缺失父目录）。"
        "path 为相对路径；写入前默认需要人工审批。用于保存笔记、草稿、导出结果等。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "工作区内相对路径，如 notes/draft.md",
            },
            "content": {
                "type": "string",
                "description": "要写入的文本内容（UTF-8）",
            },
            "append": {
                "type": "boolean",
                "description": "true=追加；false=覆盖（默认）",
                "default": False,
            },
        },
        "required": ["path", "content"],
    },
    risk="write",
    timeout_seconds=15.0,
    idempotent=False,
)
def file_write(_ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_in_workspace(str(args.get("path") or ""))
    _ensure_text_ext(path)
    content = args.get("content")
    if not isinstance(content, str):
        raise ToolSpecError("content 必须是字符串")
    raw = content.encode("utf-8")
    if len(raw) > config.FILE_MAX_BYTES:
        raise ToolSpecError(
            f"写入内容过大（{len(raw)} 字节），上限 {config.FILE_MAX_BYTES} 字节"
        )
    append = bool(args.get("append"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if append and path.exists():
        with path.open("a", encoding="utf-8") as f:
            f.write(content)
        mode = "append"
    else:
        path.write_text(content, encoding="utf-8")
        mode = "write"
    rel = str(path.relative_to(_workspace_root())).replace("\\", "/")
    return {
        "ok": True,
        "path": rel,
        "mode": mode,
        "bytes": path.stat().st_size,
        "message": f"已{('追加' if mode == 'append' else '写入')} {rel}",
    }
