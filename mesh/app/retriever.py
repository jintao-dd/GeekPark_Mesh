"""多路召回 + 融合 rerank + 向量检索。"""

from __future__ import annotations

import contextvars

import datetime

import os

import re

from typing import Any



from . import embeddings, item_facts, qa_structured, search
from . import retrieval_anchors
from .chunk_index import expand_children_to_parents as ingest_chunk_expand

from .ranking_quality import apply_ranking_v1_4

from .ask_scope import AskScope

# 请求内 chunk owner_team 预取缓存（按 issue_slug），避免逐条命中 N+1 查询
_ENRICH_TEAM_CACHE: contextvars.ContextVar[dict] = contextvars.ContextVar(
    "retriever_enrich_team", default=None
)

from .owner_guard import parse_section_team

from . import ingest





def _hit_team_allowed(h: dict, team: str) -> bool:

    """团队视角：结构化 owner_team 匹配；周报 digest 节无归属时不误杀。"""

    if not team:

        return True

    ot = (h.get("owner_team") or "").strip()

    if ot:

        return ot == team

    src = h.get("source") or ""

    # 已发布 digest 节（无条目级归属）允许进入，避免团队视角零召回

    if src in ("fts", "") and not h.get("item_id"):

        sec = (h.get("section") or "").strip()

        if sec in ("接触过的人和公司", "关注了什么", "沟通中提到的看法", "可同步的关系", "日程与计划"):

            return True

    return False





def _enrich_owner_team(con, h: dict) -> dict:

    """为 FTS/章节命中补 owner_team（Data Source 标题、chunk_index、段标题）。"""

    h = dict(h)

    if (h.get("owner_team") or "").strip():

        return h

    sec = (h.get("section") or "").strip()

    title = (h.get("title") or "").strip()

    if sec == "Data Source" and title:

        canon = ingest.canonical_team(title) or qa_structured._normalize_team(title)

        if canon:

            h["owner_team"] = canon

            return h

    from_title = parse_section_team(title)

    if from_title:

        h["owner_team"] = from_title

        return h

    slug = h.get("issue_slug") or ""
    if slug and (sec or title):
        try:
            row = _chunk_owner_lookup(con, slug, sec, title)
            if row:
                h["owner_team"] = row
        except Exception:
            pass
    return h


def _chunk_owner_lookup(con, slug: str, sec: str, title: str) -> str:
    """按 (slug, section, title) 查 owner_team。

    一次批量预取整个 issue 的映射，避免逐条命中各查一次 DB（N+1）。
    """
    key = (slug, sec, title)
    cache = _ENRICH_TEAM_CACHE.get()
    if cache is None:
        cache = {}
        _ENRICH_TEAM_CACHE.set(cache)
    if slug not in cache:
        m: dict[tuple[str, str, str], str] = {}
        try:
            rows = con.execute(
                """SELECT section, title, owner_team FROM chunk_index
                   WHERE issue_slug=? AND owner_team IS NOT NULL AND owner_team != ''""",
                (slug,),
            ).fetchall()
            for r in rows:
                m[(str(r["section"] or ""), str(r["title"] or ""))] = str(r["owner_team"])
        except Exception:
            m = {}
        cache[slug] = m
    return cache[slug].get((sec, title), "")





def _enrich_hits(con, hits: list[dict]) -> list[dict]:

    return [_enrich_owner_team(con, h) for h in hits]





def _term_overlap(q: str, h: dict) -> float:

    terms = retrieval_anchors.ranking_terms(q)

    if not terms:

        return 0.0

    blob = f"{h.get('title') or ''} {h.get('body') or ''}".lower()

    hits = sum(1 for t in terms if t.lower() in blob)

    return hits / len(terms)





def rerank_hits(

    hits: list[dict],

    q: str,

    limit: int = 24,

    *,

    seed_chunk_ids: list[str] | None = None,

    seed_item_ids: list[str] | None = None,

    scope_meta: dict | None = None,

    apply_quality: bool | None = None,

) -> list[dict]:

    """规则 rerank：legacy 专名/来源/时效 + Quality Ranking v1.4 后置（冻结）。

    评测 candidate 路径是 legacy → v1.4；合入必须同序，禁止用纯 v1.4 替换 legacy。
    apply_quality=None 时读 MESH_RANKING_QUALITY（默认 0：RRF 上线后四层补丁关闭）。
    """

    import os

    if apply_quality is None:

        apply_quality = os.environ.get("MESH_RANKING_QUALITY", "0").strip() != "0"
    # RRF 融合后 score 是 rank 倒数和（≈0.016/rank）；旧 bonus 按 BM25 量纲调的，
    # 直接相减会淹没排序。统一按 RRF 单位缩放（legacy 融合时保持 1.0）。
    fusion_legacy = (os.environ.get("MESH_FUSION") or "rrf").strip().lower() == "legacy"
    u = 1.0 if fusion_legacy else search.rrf_unit()

    terms = retrieval_anchors.ranking_terms(q)

    seeds = {str(x) for x in (seed_chunk_ids or []) if x}

    seed_items = {str(x) for x in (seed_item_ids or []) if x}

    today = datetime.date.today()

    out: list[dict] = []

    for h in hits:

        h = dict(h)

        bonus = 0.0

        title = (h.get("title") or "").lower()

        body = (h.get("body") or "").lower()

        for t in terms:

            tl = t.lower()

            # 多词拉丁专名整词命中：强加权，避免半截/噪声压过主体
            if " " in tl and tl in f"{title} {body}":

                bonus += 0.55 * u

            elif tl in title:

                bonus += 0.25 * u

            elif tl in body:

                bonus += 0.08 * u

        src = h.get("source") or ""

        if src == "item_entity_facts":

            bonus += 0.35 * u

        elif src == "vector":

            bonus += 0.12 * u

        elif src == "item_facts":

            bonus += 0.18 * u

        try:

            d = datetime.date.fromisoformat((h.get("date_end") or "")[:10])

            age = max(0, (today - d).days)

            bonus -= min(age, 365) * 0.002 * u

        except Exception:

            pass

        overlap = _term_overlap(q, h)

        if seeds and str(h.get("chunk_id") or "") in seeds and overlap >= 0.12:

            bonus += 0.15 * u

        iid = str(h.get("item_id") or "")

        if seed_items and iid and iid in seed_items and overlap >= 0.08:

            bonus += 0.2 * u

        # 量纲约定：legacy 融合「越小越好」→ 减 bonus；RRF「越大越好」→ 加 bonus
        if fusion_legacy:

            h["score"] = float(h.get("score") or 0) - bonus

        else:

            h["score"] = float(h.get("score") or 0) + bonus

        out.append(h)

    out.sort(key=lambda x: float(x.get("score") or 0), reverse=not fusion_legacy)

    if apply_quality:

        out = apply_ranking_v1_4(out, q, scope_meta=scope_meta)

    return out[:limit]


def _chunk_hint_terms(con, chunk_ids: list[str], limit: int = 12) -> list[str]:

    """从 seed chunk 取标题/实体名，扩展检索问句（不是直接当证据）。"""

    ids = [str(x) for x in chunk_ids if x][:limit]

    if not ids:

        return []

    placeholders = ",".join("?" * len(ids))

    try:

        rows = con.execute(

            f"SELECT title, entity_name, owner_team FROM chunk_index WHERE chunk_id IN ({placeholders})",

            ids,

        ).fetchall()

    except Exception:

        return []

    terms: list[str] = []

    for r in rows:

        for k in ("entity_name", "title", "owner_team"):

            v = str(r[k] or "").strip()

            if v and len(v) <= 40 and v not in terms:

                terms.append(v)

    return terms[:8]





def _resolve_date_window(scope: AskScope, search_q: str) -> tuple[str | None, str | None]:
    # 钉死某期时不再叠默认词法时间窗，避免与 slug 过滤语义打架
    if (scope.slug or "").strip():
        if scope.date_from or scope.date_to:
            return scope.date_from, scope.date_to
        return None, None
    if getattr(scope, "date_all", False):
        return None, None
    if scope.date_from or scope.date_to:
        return scope.date_from, scope.date_to
    return search.lexical_date_range(search_q)





def _recall_candidate_limit(final_limit: int) -> int:
    """宽召候选池：默认约 200，供排序后再截成文预算。"""
    import os

    raw = (os.environ.get("MESH_RECALL_CANDIDATES") or "").strip()
    if raw.isdigit():
        return max(int(raw), int(final_limit))
    return max(200, int(final_limit) * 2)


def _hybrid_recall(

    con,

    search_q: str,

    scope: AskScope,

    *,

    limit: int,

    query_vec: list[float] | None = None,

    seed_chunk_ids: list[str] | None = None,

    seed_item_ids: list[str] | None = None,

) -> tuple[list[dict], dict]:
    """宽召 → 融合 → rerank → 截断。

    limit = 成文最终条数；候选池默认约 200（MESH_RECALL_CANDIDATES 可改）。
    """

    final_limit = max(1, int(limit))
    cand_limit = _recall_candidate_limit(final_limit)

    slug = scope.slug

    team = scope.team_filter

    date_from, date_to = _resolve_date_window(scope, search_q)

    all_hits: list[dict] = []

    # 各通道独立候选池：RRF 需要「通道内位次」，不能把多通道拼成一个列表再排序
    fts_pool: list[dict] = []
    items_pool: list[dict] = []
    vec_pool: list[dict] = []

    used_vector = False

    variants = embeddings.expand_query(search_q)

    min_hits_to_skip_expand = max(8, cand_limit // 4)

    for i, variant in enumerate(variants):

        fts = search.fts_search(
            con, variant, slug=slug, limit=cand_limit, date_from=date_from, date_to=date_to
        )

        for h in fts:

            h.setdefault("source", "fts")

        items = item_facts.search(

            con, variant, slug=slug, team=team, date_from=date_from, date_to=date_to,

            limit=max(cand_limit // 2, 64),

        )

        fts_pool.extend(fts)

        items_pool.extend(items)

        merged = search.merge_hits(fts, items, limit=cand_limit)

        merged = _enrich_hits(con, merged)

        if team:

            merged = [h for h in merged if _hit_team_allowed(h, team)]

        all_hits.extend(merged)

        if i == 0 and len(merged) >= min_hits_to_skip_expand:

            break

    if embeddings.vector_retrieval_enabled():

        qvec = query_vec if query_vec is not None else embeddings.embed_one(search_q)

        if qvec:

            used_vector = True

            vec_hits = embeddings.vector_search(

                con,
                qvec,
                slug=slug,
                team=team,
                date_from=date_from,
                date_to=date_to,
                limit=max(cand_limit // 2, 64),

            )

            vec_pool.extend(vec_hits)

            all_hits.extend(vec_hits)

    fusion_mode = (os.environ.get("MESH_FUSION") or "rrf").strip().lower()
    if fusion_mode == "legacy":
        # 旧路径：单列表按位置融合（与历史 A/B 口径一致）
        deduped = search.merge_hits(all_hits, limit=cand_limit)
    else:
        if team:
            fts_pool = [h for h in fts_pool if _hit_team_allowed(h, team)]
        deduped = search.merge_hits(fts_pool, items_pool, vec_pool, limit=cand_limit)

    deduped = _enrich_hits(con, deduped)

    ranked = rerank_hits(

        deduped, search_q, limit=final_limit,

        seed_chunk_ids=seed_chunk_ids, seed_item_ids=seed_item_ids,

        scope_meta={

            "context_slug": slug or "",

            "slug": slug or "",

            "date_from": date_from or "",

            "date_to": date_to or "",

        },

    )

    # small-to-big：命中小子块后展开父块完整正文供生成（检索精度用子块，生成用父块）
    ranked = ingest_chunk_expand(con, ranked)

    # 钉死 slug：融合/展开后硬过滤，防止任意通道泄漏他期
    if slug:
        ranked = [h for h in ranked if (h.get("issue_slug") or "") == slug]

    # 强主体锚定：有明确专名/实体时丢掉未点名条目，避免「最近/记录」噪声顶上无关主体
    ranked, anchor_meta = retrieval_anchors.filter_hits_by_strong_anchors(ranked, search_q)

    return ranked, {
        "date_from": date_from,
        "date_to": date_to,
        "used_vector": used_vector,
        "anchor_filter": anchor_meta,
        "candidate_limit": cand_limit,
        "final_limit": final_limit,
        "n_candidates_fused": len(deduped),
        "n_after_rank": len(ranked),
    }





def retrieve(

    con,

    q: str,

    scope: AskScope,

    *,

    limit: int = 100,

    intent: dict | None = None,

    query_vec: list[float] | None = None,

    seed_chunk_ids: list[str] | None = None,

    seed_item_ids: list[str] | None = None,

) -> tuple[str, list[dict], dict]:

    """

    返回 (mode, hits, meta)。

    mode: structured | hybrid

    seed_chunk_ids / seed_item_ids: 上一轮定位种子，仅 soft boost。

    """

    search_q = (q or "").strip()

    if intent is None:

        intent = qa_structured.parse_intent(search_q)

    if intent and intent.get("type") != "error":

        structured = qa_structured.run_structured(

            con, intent, team_scope=scope.team_filter,

        )

        if structured.get("ok"):

            return "structured", [], {"structured": structured}

        hits, meta = _hybrid_recall(

            con, search_q, scope, limit=limit, query_vec=query_vec,

            seed_chunk_ids=seed_chunk_ids, seed_item_ids=seed_item_ids,

        )

        meta["structured_fallback"] = structured

        return "hybrid", hits, meta



    hits, meta = _hybrid_recall(

        con, search_q, scope, limit=limit, query_vec=query_vec,

        seed_chunk_ids=seed_chunk_ids, seed_item_ids=seed_item_ids,

    )

    return "hybrid", hits, meta





def hits_to_contexts(hits: list[dict], q: str, *, limit: int = 100) -> list[dict]:

    ctxs = search.ask_contexts_from_hits(hits, limit=limit)

    date_from, date_to = search.lexical_date_range(q)

    if date_from or date_to:

        ctxs.insert(0, {

            "期号": "",

            "章节": "检索范围",

            "标题": "时间过滤",

            "内容": f"from={date_from or '不限'} to={date_to or '至今'}",

        })

    return ctxs

