"""Intent routing: classify the request into a bucket, pick a pipeline by size.

Buckets (rule-based fallback; an LLM classifier can slot in behind the same
``classify`` signature):

* ``code`` - write / fix / explain a piece of code
* ``config`` - setup, parameters, investment / plan, configuration
* ``query`` - look up a fact or explain a concept
* ``other`` - nothing matched

Size triage (context-budget aware):

* ``n <= 15``    direct LLM judgment
* ``15 < n <= 50`` hybrid recall + rerank
* ``n > 50``     rerank then write a file summary instead of dumping context
"""

from __future__ import annotations

from typing import Literal

Intent = Literal["code", "config", "query", "other"]
Pipeline = Literal["direct", "hybrid", "summarize"]

_INTENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "code": ("代码", "函数", "脚本", "程序", "bug", "报错", "编译", "实现", "重构", "git", "接口"),
    "config": ("配置", "参数", "方案", "预算", "风险", "投资", "金额", "年化", "套餐", "设置", "规则"),
    "query": ("怎么", "什么", "为什么", "区别", "查询", "流程", "含义", "多少", "如何", "对比"),
}


def classify(query: str) -> Intent:
    """Score each bucket by keyword hits; fall back to ``other``."""
    lower = query.lower()
    best: Intent = "other"
    best_score = 0
    for bucket, keywords in _INTENT_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in lower)
        if score > best_score:
            best, best_score = bucket, score
    return best


def triage(n: int) -> Pipeline:
    """Pick the recall/rerank pipeline from the candidate count."""
    if n <= 15:
        return "direct"
    if n <= 50:
        return "hybrid"
    return "summarize"
