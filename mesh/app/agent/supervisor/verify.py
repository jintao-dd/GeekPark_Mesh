"""Verify TieredEnvelopes; decide if Supervisor should replan."""
from __future__ import annotations

from typing import Any

from .types import TaskGraph, TieredEnvelope

_OPTIONAL_SOURCES = ("crm.search", "ask.published", "feishu.search")


def _envelope_contributed(e: TieredEnvelope) -> bool:
    if not getattr(e, "ok", False):
        return False
    pl = getattr(e, "payload", None) or {}
    if not isinstance(pl, dict):
        pl = {}
    if pl.get("empty"):
        return False
    if getattr(e, "need_replan", False) and getattr(e, "replan_reason", "") == "empty_result":
        return False
    n_hits = int(pl.get("n_hits") or 0)
    mats = str(pl.get("materials") or "").strip()
    text = (getattr(e, "text", None) or "").strip()
    if n_hits > 0 or mats:
        return True
    if not text:
        return False
    if "未在已上线周报" in text[:80] or "没查到相关结果" in text[:80]:
        return False
    return True


def _has_published_contrib(envelopes: list[TieredEnvelope]) -> bool:
    for e in envelopes or []:
        if not _envelope_contributed(e):
            continue
        tool = str(getattr(e, "tool", "") or "")
        tier = str(getattr(e, "tier", "") or "")
        if tool.startswith("ask.") or tier == "published":
            return True
    return False


def _goal_uncovered_reason(
    envelopes: list[TieredEnvelope],
    *,
    graph: TaskGraph,
    unused: list[str],
) -> str:
    """目标未覆盖（靠 retrieve_scope / need_urls，不加问法表）。

    仅在仍有未用源可换时触发；材料有事实但无 URL 不算缺口（Batch3 诚实无链）。
    """
    scope = str(getattr(graph, "retrieve_scope", "") or "").strip().lower()
    need_urls = bool(getattr(graph, "need_urls", False))
    contributed = [e for e in (envelopes or []) if _envelope_contributed(e)]
    has_pub = _has_published_contrib(envelopes)

    # company / 对外成稿：需要周报桶；缺 published 且未用 ask.published → 换源
    if scope == "company" and not has_pub and "ask.published" in unused:
        return "goal_uncovered_company_need_published"

    # team：本队进展也应有周报；全空且未用 published
    if scope == "team" and not contributed and "ask.published" in unused:
        return "goal_uncovered_team_need_published"

    # entity：点名对象无贡献且还有备用源
    if scope == "entity" and not contributed and unused:
        return "goal_uncovered_entity_try_unused"

    need_source_record = bool(getattr(graph, "need_source_record", False))

    # need_urls：有贡献材料但完全无链时不重规划（无法凭空生链）；
    # 无贡献且未用 published → 再试周报找带链成稿
    if need_urls and not contributed and "ask.published" in unused:
        return "goal_uncovered_need_urls_try_published"
    if need_urls and contributed:
        try:
            from .mouth import material_allowed_urls

            blob = "\n".join(
                str((e.payload or {}).get("materials") or e.text or "")
                for e in contributed
            )
            urls = material_allowed_urls(blob)
            # 源表「原始记录」仅标题无 URL：换飞书现搜补地址（字段驱动，非问法表）
            if (
                not urls
                and "源表未填可点 URL" in blob
                and "feishu.search" in unused
            ):
                return "goal_uncovered_title_only_source_try_feishu"
            # 材料已有链 → 目标覆盖；无链 → 诚实缺口，不 replan
            _ = urls
        except Exception:
            pass
        return ""

    # 要原始记录：周报已命中但未用飞书现搜 → 补搜妙记/文档地址
    if need_source_record and contributed and "feishu.search" in unused:
        blob = "\n".join(
            str((e.payload or {}).get("materials") or e.text or "")
            for e in contributed
        )
        if "源表未填可点 URL" in blob or "已挂原始记录" in blob:
            return "goal_uncovered_source_record_need_feishu"

    return ""


def verify(
    envelopes: list[TieredEnvelope],
    *,
    graph: TaskGraph,
) -> dict[str, Any]:
    ok_n = sum(1 for e in envelopes if e.ok)
    need = [e for e in envelopes if e.need_replan]
    empty_n = sum(1 for e in envelopes if e.need_replan and e.replan_reason == "empty_result")
    tiers = sorted({e.tier for e in envelopes if e.ok and e.tier})
    used = {str(e.tool) for e in envelopes}
    unused = [t for t in _OPTIONAL_SOURCES if t not in used]
    cross = "published" in tiers and "feishu_live" in tiers
    want_replan = False
    reason = ""
    if envelopes and ok_n == 0:
        want_replan = True
        reason = "all_failed"
    elif need and ok_n < max(1, len(envelopes) // 2):
        want_replan = True
        reason = need[0].replan_reason or "partial_need_replan"
    elif empty_n and unused:
        want_replan = True
        reason = "empty_with_unused_sources"
    else:
        gap = _goal_uncovered_reason(envelopes, graph=graph, unused=unused)
        if gap:
            want_replan = True
            reason = gap
    observations: list[dict[str, Any]] = [
        {
            "step_id": e.step_id,
            "worker": e.worker,
            "tool": e.tool,
            "ok": e.ok,
            "tier": e.tier,
            "error": e.error[:120],
            "need_replan": e.need_replan,
            "empty": bool((e.payload or {}).get("empty")) or e.replan_reason == "empty_result",
            "snippet": (e.text or "")[:180],
        }
        for e in envelopes[:8]
    ]
    if unused:
        observations.append(
            {
                "unused_sources": unused,
                "note": "这些源这轮没用过；若目标可能落在它们上面，换源再查，不要空辩解。",
            }
        )
    scope = str(getattr(graph, "retrieve_scope", "") or "").strip()
    if scope or getattr(graph, "need_urls", False):
        observations.append(
            {
                "retrieve_scope": scope,
                "need_urls": bool(getattr(graph, "need_urls", False)),
                "note": "按结构化意图核对是否覆盖目标；不要用问句白名单改策略。",
            }
        )
    return {
        "ok_count": ok_n,
        "total": len(envelopes),
        "tiers": tiers,
        "cross_bucket": cross,
        "unused_sources": unused,
        "want_replan": want_replan,
        "replan_reason": reason,
        "observations": observations,
        "retrieve_scope": scope,
        "need_urls": bool(getattr(graph, "need_urls", False)),
    }
