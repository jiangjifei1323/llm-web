"""两层意图识别：关键字快判 → 不确定时再用 LLM。"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Literal

from ..llm import chat_completion, is_configured

logger = logging.getLogger(__name__)

Mode = Literal["chat", "agent"]
Source = Literal["forced", "keyword", "llm", "fallback"]


@dataclass(frozen=True)
class IntentResult:
    mode: Mode
    need_knowledge: bool
    source: Source
    reason: str = ""


# —— 第一层：关键字 ——

_AGENT_HINTS = re.compile(
    r"("
    # 计算
    r"计算|算出|算一下|加减|相差|"
    # 日期时间（需 datetime 工具，勿走裸 chat）
    r"几天|星期|周几|倒计时|距离.*天|今天几号|今天星期几|当前时间|当前日期|"
    r"现在几点|几点了|现在是什么时候|什么时候了|现在何时|现在的时间|"
    r"(现在|目前).{0,8}(几点|什么时候|时间|日期)|(几点|时间).{0,4}(了|啊|呢)|"
    r"查一下时间|看看时间|what\s*time|"
    # 联网 / 多步 / 产出
    r"联网|上网搜|搜一下网|多步|整理成表|画.*图|生成.*ppt|写.*脚本|"
    r"calculate|countdown|what\s*time|web.?search|multi[- ]?step"
    r")",
    re.IGNORECASE,
)

_KB_EXPLICIT = re.compile(
    r"("
    r"知识库|文档|资料|手册|规范|政策|规程|说明书|制度|依据|根据|"
    r"我们公司|本公司|本项目|产品说明"
    r")",
    re.IGNORECASE,
)

_CHITCHAT = re.compile(
    r"^(你好|您好|嗨+|hi\b|hello|hey|在吗|早上好|中午好|下午好|晚上好|"
    r"谢谢|感谢|拜拜|再见|哈哈+|呵呵|嗯+|好的|ok|okay|谢谢你)"
    r"[\s!！.。?？~～]*$",
    re.IGNORECASE,
)

_INTENT_SYSTEM = """你是意图分类器。根据用户一句话，判断应走哪种处理路径。
只输出一个 JSON 对象（不要 Markdown、不要解释），字段：
- mode: "chat" 或 "agent"
- need_knowledge: true/false
- reason: 不超过20字的中文理由

规则：
1. mode=agent：需要调用工具才能可靠回答。包括：精确当前时间/日期/星期推算、数值计算、联网搜索、多步任务、调用外部接口等。
2. mode=chat：闲聊、常识问答、解释概念、或主要靠知识库检索即可回答（不必规划工具）。
3. need_knowledge=true：回答可能依赖用户私有知识库/内部文档/公司制度等；闲聊、纯计算、纯问当前时间一般为 false。
4. 不确定时：若明显要工具则 agent，否则 chat；need_knowledge 偏保守选 true（有内部资料时更稳）。
"""


def classify_by_keywords(message: str) -> IntentResult | None:
    """第一层：能明确判定则返回结果，否则返回 None 交给 LLM。"""
    text = (message or "").strip()
    if not text:
        return IntentResult("chat", False, "keyword", "空消息")

    if _CHITCHAT.match(text):
        return IntentResult("chat", False, "keyword", "寒暄")

    agent_hit = bool(_AGENT_HINTS.search(text))
    kb_hit = bool(_KB_EXPLICIT.search(text))

    if agent_hit:
        return IntentResult(
            "agent",
            kb_hit,
            "keyword",
            "命中工具类关键词" + ("+知识库" if kb_hit else ""),
        )

    if kb_hit:
        return IntentResult("chat", True, "keyword", "命中知识库关键词")

    # 超长指令大概率要规划，关键字层直接定 agent，少打一次分类 LLM
    if len(text) >= 80:
        return IntentResult("agent", True, "keyword", "长指令")

    return None


def _parse_llm_intent(raw: str) -> IntentResult | None:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        data = json.loads(text[start : end + 1])
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None

    mode_raw = str(data.get("mode") or "").strip().lower()
    if mode_raw not in ("chat", "agent"):
        return None
    need_kb = bool(data.get("need_knowledge"))
    reason = str(data.get("reason") or "llm").strip()[:80]
    return IntentResult(mode_raw, need_kb, "llm", reason or "llm")


def classify_by_llm(message: str) -> IntentResult:
    """第二层：大模型分类；失败则启发式兜底。"""
    text = (message or "").strip()
    if not is_configured():
        return _fallback(text, "模型未配置")

    try:
        result = chat_completion(
            [
                {"role": "system", "content": _INTENT_SYSTEM},
                {"role": "user", "content": text},
            ]
        )
        parsed = _parse_llm_intent(result.answer)
        if parsed is not None:
            return parsed
        logger.warning("意图 LLM 返回无法解析：%s", (result.answer or "")[:200])
    except Exception:  # noqa: BLE001
        logger.exception("意图 LLM 调用失败")

    return _fallback(text, "LLM失败兜底")


def _fallback(text: str, reason: str) -> IntentResult:
    if not text or _CHITCHAT.match(text):
        return IntentResult("chat", False, "fallback", reason)
    if _AGENT_HINTS.search(text) or len(text) >= 80:
        return IntentResult("agent", bool(_KB_EXPLICIT.search(text)), "fallback", reason)
    need_kb = bool(_KB_EXPLICIT.search(text)) or ("?" in text or "？" in text or len(text) >= 6)
    return IntentResult("chat", need_kb, "fallback", reason)


def resolve_intent(message: str, requested: str = "auto") -> IntentResult:
    """对外入口：forced mode 或 关键字 → LLM。"""
    mode = (requested or "auto").strip().lower()
    if mode == "agent":
        kb = bool(_KB_EXPLICIT.search(message or ""))
        return IntentResult("agent", kb, "forced", "请求指定 agent")
    if mode == "chat":
        # 仍用关键字判断是否值得检索；不强制二次 LLM
        kw = classify_by_keywords(message)
        if kw is not None and kw.mode == "chat":
            return IntentResult("chat", kw.need_knowledge, "forced", "请求指定 chat")
        text = (message or "").strip()
        need_kb = bool(_KB_EXPLICIT.search(text)) or (
            not _CHITCHAT.match(text) and len(text) >= 6
        )
        return IntentResult("chat", need_kb, "forced", "请求指定 chat")

    kw = classify_by_keywords(message)
    if kw is not None:
        return kw
    return classify_by_llm(message)
