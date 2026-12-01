"""LLM 客户端：基于 LangChain（langchain-openai ChatOpenAI）调用 OpenAI 兼容模型。

支持非流式与流式；每次调用返回回答、模型名与 token 用量。未配置 LLM_API_KEY 时
退化为 mock 回答，并按字符数粗略估算 token，保证前端与落库逻辑在不接模型时依然可用。
"""

import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from openai import OpenAI

# role -> LangChain 消息类型
_ROLE_MAP: dict[str, type[BaseMessage]] = {
    "system": SystemMessage,
    "user": HumanMessage,
    "assistant": AIMessage,
}


@dataclass
class TokenUsage:
    """一次模型调用的 token 用量。"""

    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class ChatResult:
    """非流式调用结果：回答文本、实际模型名、token 用量与耗时（毫秒）。"""

    answer: str
    model: str
    usage: TokenUsage
    latency_ms: int


@dataclass
class ToolCallRequest:
    """模型发起的一次工具调用。"""

    id: str
    name: str
    args: dict


@dataclass
class ToolChatResult:
    """带工具调用的一轮模型输出。"""

    answer: str
    model: str
    usage: TokenUsage
    latency_ms: int
    tool_calls: list[ToolCallRequest]


def is_configured() -> bool:
    """是否已配置大模型 API Key。"""
    return bool(os.getenv("LLM_API_KEY", "").strip())


def get_model_name() -> str:
    """当前配置的模型名；未配置 Key 时返回 mock。"""
    if not is_configured():
        return "mock"
    return os.getenv("LLM_MODEL", "gpt-4o-mini")


def _build_llm(streaming: bool) -> ChatOpenAI:
    """按环境变量构造 ChatOpenAI 实例。

    流式时开启 stream_usage，使最后一个 chunk 携带 usage_metadata。
    """
    kwargs: dict = {
        "api_key": os.getenv("LLM_API_KEY", "").strip(),
        "base_url": os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        "model": os.getenv("LLM_MODEL", "gpt-4o-mini"),
        "temperature": float(os.getenv("LLM_TEMPERATURE", "0.7")),
        "timeout": 120,
    }
    if streaming:
        kwargs["streaming"] = True
        kwargs["stream_usage"] = True
    return ChatOpenAI(**kwargs)


def _to_lc_messages(messages: list[dict[str, str]]) -> list[BaseMessage]:
    """把 {role, content} 字典序列转成 LangChain 消息对象。"""
    lc: list[BaseMessage] = []
    for m in messages:
        cls = _ROLE_MAP.get(m.get("role", "user"), HumanMessage)
        lc.append(cls(content=m.get("content", "")))
    return lc


def _content_to_text(content: object) -> str:
    """LangChain 消息 content 可能是 str 或分块列表，统一拍平为纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out: list[str] = []
        for part in content:
            if isinstance(part, str):
                out.append(part)
            elif isinstance(part, dict):
                out.append(str(part.get("text", "")))
        return "".join(out)
    return str(content)


def _usage_from_metadata(metadata: dict | None) -> TokenUsage:
    """从 usage_metadata 提取输入/输出 token；兼容只提供 total 的情况。"""
    if not metadata:
        return TokenUsage()
    inp = int(metadata.get("input_tokens", 0) or 0)
    out = int(metadata.get("output_tokens", 0) or 0)
    total = int(metadata.get("total_tokens", 0) or 0)
    if total and not (inp or out):
        out = total
    elif total and inp and not out:
        out = max(total - inp, 0)
    return TokenUsage(input_tokens=inp, output_tokens=out)


def _estimate_usage(messages: list[dict[str, str]], answer: str) -> TokenUsage:
    """mock 模式下按字符数粗略估算 token（中文约 2 字符 ≈ 1 token）。"""
    inp = sum(len(m.get("content", "")) for m in messages) // 2
    out = len(answer) // 2
    return TokenUsage(input_tokens=max(inp, 1), output_tokens=max(out, 1))


def _mock_answer(messages: list[dict[str, str]]) -> str:
    last_user = next(
        (m["content"] for m in reversed(messages) if m["role"] == "user"),
        "",
    )
    return (
        "【mock 回答】后端尚未配置大模型 Key，这是一条占位回复。\n"
        f"你的问题：{last_user}\n"
        "请在 backend/.env 中设置 LLM_API_KEY 后重启服务以获取真实回答。"
    )


def _to_lc_messages_with_tools(messages: list[dict]) -> list[BaseMessage]:
    """支持 role=tool 与 assistant.tool_calls 的消息转换。"""
    lc: list[BaseMessage] = []
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content") or ""
        if role == "tool":
            lc.append(
                ToolMessage(
                    content=content if isinstance(content, str) else str(content),
                    tool_call_id=str(m.get("tool_call_id") or ""),
                    name=m.get("name"),
                )
            )
            continue
        if role == "assistant" and m.get("tool_calls"):
            lc.append(
                AIMessage(
                    content=content if isinstance(content, str) else str(content),
                    tool_calls=m["tool_calls"],
                )
            )
            continue
        cls = _ROLE_MAP.get(role, HumanMessage)
        lc.append(cls(content=content if isinstance(content, str) else str(content)))
    return lc


def _parse_tool_calls(raw_calls: object) -> list[ToolCallRequest]:
    """把模型返回的 tool_calls 统一成 ToolCallRequest 列表。"""
    tool_calls: list[ToolCallRequest] = []
    if not raw_calls:
        return tool_calls
    for c in raw_calls:  # type: ignore[attr-defined]
        if isinstance(c, dict):
            tool_calls.append(
                ToolCallRequest(
                    id=str(c.get("id") or ""),
                    name=str(c.get("name") or ""),
                    args=dict(c.get("args") or {}),
                )
            )
        else:
            tool_calls.append(
                ToolCallRequest(
                    id=str(getattr(c, "id", "") or ""),
                    name=str(getattr(c, "name", "") or ""),
                    args=dict(getattr(c, "args", None) or {}),
                )
            )
    return tool_calls


def _chunk_has_tool_fragments(chunk: object) -> bool:
    """流式 chunk 是否携带 tool_call 片段（用于避免把工具轮内容当最终回答推送）。"""
    for attr in ("tool_call_chunks", "tool_calls"):
        val = getattr(chunk, attr, None)
        if val:
            return True
    extra = getattr(chunk, "additional_kwargs", None) or {}
    if isinstance(extra, dict) and extra.get("tool_calls"):
        return True
    return False


def chat_with_tools(
    messages: list[dict],
    tools: list[dict],
) -> ToolChatResult:
    """一轮带 tools 的模型调用；返回文本与/或 tool_calls。

    tools 为 OpenAI function 描述列表（type=function）。
    mock 模式下不发起真实工具调用，直接给占位最终回答。
    """
    return chat_with_tools_stream(messages, tools)


def chat_with_tools_stream(
    messages: list[dict],
    tools: list[dict],
    *,
    on_delta: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> ToolChatResult:
    """带 tools 的流式调用。

    - 若本轮最终是纯文本回答（无 tool_calls），通过 on_delta 推送增量；
    - 若出现 tool_call 片段，则不再调用 on_delta（避免工具轮污染最终回答）。
    """
    plain_messages = [
        {"role": m.get("role", "user"), "content": str(m.get("content") or "")}
        for m in messages
    ]
    if not is_configured():
        answer = _mock_answer(plain_messages)
        if on_delta:
            for char in answer:
                if should_stop and should_stop():
                    break
                on_delta(char)
                time.sleep(0.02)
        return ToolChatResult(
            answer=answer,
            model="mock",
            usage=_estimate_usage(plain_messages, answer),
            latency_ms=0,
            tool_calls=[],
        )

    llm = _build_llm(streaming=True)
    if tools:
        llm = llm.bind_tools(tools)
    start = time.perf_counter()
    parts: list[str] = []
    usage = TokenUsage()
    model = get_model_name()
    saw_tool_fragments = False
    aggregated = None
    try:
        for chunk in llm.stream(_to_lc_messages_with_tools(messages)):
            if should_stop and should_stop():
                break
            if _chunk_has_tool_fragments(chunk):
                saw_tool_fragments = True
            text = _content_to_text(chunk.content)
            if text:
                parts.append(text)
                if on_delta and not saw_tool_fragments:
                    on_delta(text)
            if getattr(chunk, "usage_metadata", None):
                usage = _usage_from_metadata(chunk.usage_metadata)
            meta = getattr(chunk, "response_metadata", None) or {}
            model = meta.get("model_name") or model
            aggregated = chunk if aggregated is None else aggregated + chunk
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"调用大模型失败：{exc}") from exc

    latency_ms = int((time.perf_counter() - start) * 1000)
    raw_calls = getattr(aggregated, "tool_calls", None) if aggregated is not None else None
    tool_calls = _parse_tool_calls(raw_calls)
    answer = _content_to_text(getattr(aggregated, "content", None)) if aggregated is not None else "".join(parts)
    if not answer:
        answer = "".join(parts)
    if aggregated is not None and getattr(aggregated, "usage_metadata", None):
        usage = _usage_from_metadata(aggregated.usage_metadata)
    if aggregated is not None:
        meta = getattr(aggregated, "response_metadata", None) or {}
        model = meta.get("model_name") or model

    return ToolChatResult(
        answer=answer,
        model=model,
        usage=usage,
        latency_ms=latency_ms,
        tool_calls=tool_calls,
    )


def chat_completion(messages: list[dict[str, str]]) -> ChatResult:
    """非流式问答：返回含回答、模型名与 token 用量的 ChatResult。"""
    if not is_configured():
        answer = _mock_answer(messages)
        return ChatResult(
            answer=answer,
            model="mock",
            usage=_estimate_usage(messages, answer),
            latency_ms=0,
        )

    llm = _build_llm(streaming=False)
    start = time.perf_counter()
    try:
        resp = llm.invoke(_to_lc_messages(messages))
    except Exception as exc:  # noqa: BLE001 - 统一转为面向用户的错误信息
        raise RuntimeError(f"调用大模型失败：{exc}") from exc
    latency_ms = int((time.perf_counter() - start) * 1000)

    model = (resp.response_metadata or {}).get("model_name") or get_model_name()
    return ChatResult(
        answer=_content_to_text(resp.content),
        model=model,
        usage=_usage_from_metadata(getattr(resp, "usage_metadata", None)),
        latency_ms=latency_ms,
    )


def chat_completion_stream(
    messages: list[dict[str, str]], result_out: dict
) -> Iterator[str]:
    """流式问答：逐个产出文本增量块。

    迭代结束后把完整回答、模型名、token 用量与耗时写入 result_out（供调用方落库）。
    result_out 键：answer / model / usage(TokenUsage) / latency_ms。
    mock 模式下逐字符产出并加短暂延迟，用于前端验证打字机效果。
    """
    if not is_configured():
        answer = _mock_answer(messages)
        result_out.update(
            {
                "answer": answer,
                "model": "mock",
                "usage": _estimate_usage(messages, answer),
                "latency_ms": 0,
            }
        )
        for char in answer:
            yield char
            time.sleep(0.02)
        return

    llm = _build_llm(streaming=True)
    start = time.perf_counter()
    parts: list[str] = []
    usage = TokenUsage()
    model = get_model_name()
    try:
        for chunk in llm.stream(_to_lc_messages(messages)):
            text = _content_to_text(chunk.content)
            if text:
                parts.append(text)
                yield text
            # usage 通常在最后一个 chunk 才出现
            if getattr(chunk, "usage_metadata", None):
                usage = _usage_from_metadata(chunk.usage_metadata)
            meta = getattr(chunk, "response_metadata", None) or {}
            model = meta.get("model_name") or model
    except Exception as exc:  # noqa: BLE001 - 统一转为面向用户的错误信息
        raise RuntimeError(f"调用大模型失败：{exc}") from exc

    result_out.update(
        {
            "answer": "".join(parts),
            "model": model,
            "usage": usage,
            "latency_ms": int((time.perf_counter() - start) * 1000),
        }
    )


# =============================================================================
# Embedding 模型
# =============================================================================


def _build_embeddings() -> OpenAIEmbeddings:
    """根据环境变量构造 OpenAIEmbeddings 实例。

    check_embedding_ctx_length=False：直接用原文调用 /embeddings。DashScope
    兼容端点只接受字符串数组，而 langchain 默认的 tiktoken 切分会发送 token
    数组导致 400。
    """
    return OpenAIEmbeddings(
        api_key=os.getenv("EMBEDDING_API_KEY", "").strip(),
        base_url=os.getenv("EMBEDDING_BASE_URL", "").strip(),
        model=os.getenv("EMBEDDING_MODEL", "text-embedding-v3"),
        check_embedding_ctx_length=False,
    )


def get_embeddings() -> OpenAIEmbeddings:
    """获取 Embedding 实例（用于向量化文本）。"""
    return _build_embeddings()


def embed_text(text: str) -> list[float]:
    """将文本转换为向量。"""
    embeddings = _build_embeddings()
    return embeddings.embed_query(text)


def embed_documents(texts: list[str]) -> list[list[float]]:
    """将多个文本转换为向量列表。"""
    embeddings = _build_embeddings()
    return embeddings.embed_documents(texts)


# =============================================================================
# Rerank 模型
# =============================================================================


def _build_rerank_client() -> OpenAI:
    """根据环境变量构造 OpenAI 客户端（用于 rerank）。"""
    api_key = os.getenv("RERANK_API_KEY", "").strip()
    base_url = os.getenv("RERANK_BASE_URL", "").strip()
    if not api_key or not base_url:
        raise RuntimeError("Rerank 模型未配置，请检查 RERANK_API_KEY 和 RERANK_BASE_URL")
    # base_url 应为完整的 rerank 端点父路径
    return OpenAI(api_key=api_key, base_url=base_url)


def rerank(query: str, documents: list[str], top_n: int | None = None) -> list[dict]:
    """对文档列表进行重排序。

    Args:
        query: 查询文本
        documents: 待排序的文档列表
        top_n: 返回前 N 个结果，None 表示返回全部

    Returns:
        排序后的文档列表，每项包含 index、relevance_score、document
    """
    client = _build_rerank_client()
    model = os.getenv("RERANK_MODEL", "qwen3-rerank")

    kwargs: dict = {
        "model": model,
        "query": query,
        "documents": documents,
    }
    if top_n is not None:
        kwargs["top_n"] = top_n

    # 调用 /reranks 端点
    response = client.post("/reranks", body=kwargs, cast_to=dict)
    return response.get("results", [])
