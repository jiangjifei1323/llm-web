"""可选联网搜索工具（risk=read，不走 HITL）。

优先 Tavily；其次自定义 WEB_SEARCH_* JSON API；最后回退 DuckDuckGo Instant Answer。
外网写操作仍由 http_request（risk=external）受 HITL / 白名单约束。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .. import config
from .base import ToolContext, register


@register(
    name="web_search",
    description=(
        "在互联网上搜索公开信息。用于需要最新事实、新闻或站外资料时。"
        "返回若干条标题与摘要；请勿用于私密数据或攻击性探测。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "搜索关键词或问句",
            },
            "max_results": {
                "type": "integer",
                "description": "最多返回条数，默认 5",
                "default": 5,
            },
        },
        "required": ["query"],
    },
    risk="read",
    timeout_seconds=20.0,
    idempotent=True,
)
def web_search(_ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "observation": "query 不能为空", "error": "invalid_args"}
    max_results = int(args.get("max_results") or 5)
    max_results = max(1, min(max_results, 10))

    if config.TAVILY_API_KEY:
        return _search_tavily(query, max_results)

    # 兼容：若配置了专用 Base URL + Key，按简易 JSON API 约定请求
    # 约定响应：{"results":[{"title","url","snippet"}, ...]}
    if config.WEB_SEARCH_API_KEY and config.WEB_SEARCH_BASE_URL:
        return _search_custom(query, max_results)

    return _search_duckduckgo(query, max_results)


def _search_tavily(query: str, max_results: int) -> dict[str, Any]:
    payload = json.dumps(
        {
            "query": query,
            "max_results": max_results,
            "include_answer": False,
            "search_depth": "basic",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.tavily.com/search",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config.TAVILY_API_KEY}",
            "User-Agent": "llm-web-agent/0.1",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": False,
            "observation": f"Tavily 搜索失败（HTTP {exc.code}）：{body or exc.reason}",
            "error": "runtime",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "observation": f"Tavily 搜索失败：{exc}",
            "error": "runtime",
        }

    items = raw.get("results") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return {
            "ok": False,
            "observation": "Tavily 返回格式异常",
            "error": "runtime",
        }
    normalized = []
    for it in items:
        if not isinstance(it, dict):
            continue
        score = it.get("score")
        try:
            score_f = float(score) if score is not None else None
        except (TypeError, ValueError):
            score_f = None
        normalized.append(
            {
                "title": it.get("title") or "",
                "url": it.get("url") or "",
                "snippet": it.get("content") or it.get("snippet") or "",
                "score": score_f,
            }
        )
    if not normalized:
        return {
            "ok": True,
            "observation": f"未找到与「{query}」相关的公开结果，可换关键词再试。",
            "data": {"results": [], "sources": [], "query": query, "provider": "tavily"},
        }
    out = _format_results(normalized[:max_results], query)
    out["data"]["provider"] = "tavily"
    return out


def _search_custom(query: str, max_results: int) -> dict[str, Any]:
    base = config.WEB_SEARCH_BASE_URL.rstrip("/")
    url = f"{base}?q={urllib.parse.quote(query)}&format=json"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {config.WEB_SEARCH_API_KEY}",
            "User-Agent": "llm-web-agent/0.1",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "observation": f"联网搜索失败：{exc}",
            "error": "runtime",
        }
    items = raw.get("results") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return {
            "ok": False,
            "observation": "搜索接口返回格式异常",
            "error": "runtime",
        }
    return _format_results(items[:max_results], query)


def _search_duckduckgo(query: str, max_results: int) -> dict[str, Any]:
    """无 Key 回退：DuckDuckGo Instant Answer（结果有限但零依赖）。"""
    params = urllib.parse.urlencode(
        {"q": query, "format": "json", "no_html": 1, "skip_disambig": 1}
    )
    url = f"https://api.duckduckgo.com/?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "llm-web-agent/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "observation": f"DuckDuckGo 搜索失败：{exc}",
            "error": "runtime",
        }

    items: list[dict[str, Any]] = []
    abstract = (raw.get("AbstractText") or "").strip()
    if abstract:
        items.append(
            {
                "title": raw.get("Heading") or query,
                "url": raw.get("AbstractURL") or "",
                "snippet": abstract,
            }
        )
    for topic in raw.get("RelatedTopics") or []:
        if len(items) >= max_results:
            break
        if isinstance(topic, dict) and topic.get("Text"):
            items.append(
                {
                    "title": (topic.get("Text") or "")[:80],
                    "url": topic.get("FirstURL") or "",
                    "snippet": topic.get("Text") or "",
                }
            )
        elif isinstance(topic, dict) and isinstance(topic.get("Topics"), list):
            for sub in topic["Topics"]:
                if len(items) >= max_results:
                    break
                if isinstance(sub, dict) and sub.get("Text"):
                    items.append(
                        {
                            "title": (sub.get("Text") or "")[:80],
                            "url": sub.get("FirstURL") or "",
                            "snippet": sub.get("Text") or "",
                        }
                    )
    if not items:
        return {
            "ok": True,
            "observation": f"未找到与「{query}」相关的公开摘要，可换关键词再试。",
            "data": {"results": [], "query": query},
        }
    return _format_results(items[:max_results], query)


def _format_results(items: list[dict[str, Any]], query: str) -> dict[str, Any]:
    """统一输出 observation + sources（供前端参考资料区渲染）。"""
    lines = []
    results = []
    sources = []
    for i, it in enumerate(items, start=1):
        title = str(it.get("title") or "").strip() or f"网页结果 {i}"
        url = str(it.get("url") or "").strip()
        snippet = str(it.get("snippet") or it.get("content") or it.get("body") or "")
        score_raw = it.get("score")
        try:
            score = float(score_raw) if score_raw is not None else 0.0
        except (TypeError, ValueError):
            score = 0.0
        # Tavily 等接口偶发给出 >1 的分值，展示前压到 0~1
        if score > 1.0:
            score = min(score / 100.0, 1.0)
        score = max(0.0, min(score, 1.0))

        results.append({"title": title, "url": url, "snippet": snippet, "score": score})
        sources.append(
            {
                "type": "web",
                "title": title,
                "filename": title,
                "url": url,
                "content": snippet,
                "score": round(score, 4),
                "document_id": 0,
                "kb_id": 0,
            }
        )
        url_line = f"\nURL: {url}" if url else "\nURL: （无有效链接）"
        lines.append(f"[{i}] {title}{url_line}\n{snippet}")

    return {
        "ok": True,
        "observation": (
            f"搜索「{query}」结果（引用请使用下列编号，并优先使用给出的真实 URL，禁止编造链接）：\n"
            + "\n\n".join(lines)
        ),
        "data": {"results": results, "sources": sources, "query": query},
    }
