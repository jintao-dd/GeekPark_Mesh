"""Entity normalize helpers: kind guess, name keys, duplicate candidates.

Read-only scoring by default; kind writes go through service.apply_entity_kind.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

# Ontology kinds we allow writing back
WRITABLE_KINDS = {"company", "person", "team", "product", "project", "issue", "auto"}


def entity_open_url(entity: dict[str, Any] | None = None, *, db_id: Any = None, eid: Any = None) -> str:
    """Prefer numeric by-id links — names with / % break path routes behind nginx."""
    did = db_id if db_id is not None else (entity or {}).get("db_id")
    if did not in (None, ""):
        return f"/admin/kg/entities/by-id/{did}"
    sid = eid if eid is not None else (entity or {}).get("id")
    return f"/admin/kg/entities/{sid}" if sid else "/admin/kg/entities"


def entity_graph_url(entity: dict[str, Any] | None = None, *, db_id: Any = None, eid: Any = None) -> str:
    did = db_id if db_id is not None else (entity or {}).get("db_id")
    if did not in (None, ""):
        return f"/admin/kg/graph?focus_db_id={did}"
    sid = eid if eid is not None else (entity or {}).get("id")
    return f"/admin/kg/graph?focus={sid}" if sid else "/admin/kg/graph"

_PERSON_SUFFIX = ("先生", "女士", "老师", "总", "博士", "教授")
_COMPANY_MARKERS = (
    "公司",
    "集团",
    "科技",
    "智能",
    "控股",
    "有限",
    "Inc",
    "Ltd",
    "LLC",
    "Corp",
    "Company",
    "Technologies",
    "Labs",
    "Studio",
)
_TEAM_MARKERS = ("团队", "编辑部", "事业部", "工作室", "部门", "小组", "Committee")
_PRODUCT_MARKERS = ("App", "OS", "平台", "助手", "产品", "SDK", "API", "Bot", "Agent")
_PROJECT_MARKERS = ("项目", "计划", "Plan", "Initiative", "专项")


def normalize_name_key(name: str) -> str:
    """Collapse whitespace / punctuation for comparison."""
    s = (name or "").strip().lower()
    s = re.sub(r"[\s\u3000\-_.·•/\\|]+", "", s)
    s = re.sub(r"[（）()【】\[\]「」『』\"'`]", "", s)
    return s


def _looks_like_person(name: str) -> bool:
    n = (name or "").strip()
    if not n or len(n) > 12:
        return False
    if any(n.endswith(s) for s in _PERSON_SUFFIX):
        return True
    # 2–3 CJK chars without company markers → likely person
    if re.fullmatch(r"[\u4e00-\u9fff]{2,3}", n):
        return True
    # Western short name: First Last
    if re.fullmatch(r"[A-Za-z][A-Za-z\-']+(?:\s+[A-Za-z][A-Za-z\-']+){0,2}", n) and len(n) <= 28:
        return True
    return False


def guess_kind(name: str, kind: str | None = None, roles: str = "") -> str:
    """Infer ontology kind. Prefer non-empty stored kind when already specific."""
    k = (kind or "").strip().lower()
    if k and k not in ("auto", "unknown", ""):
        return k if k in WRITABLE_KINDS else "auto"

    n = name or ""
    roles_l = (roles or "").lower()
    blob = f"{n} {roles_l}"

    if any(m.lower() in blob.lower() for m in _TEAM_MARKERS):
        return "team"
    if any(m.lower() in blob.lower() for m in _COMPANY_MARKERS):
        return "company"
    if any(m.lower() in blob.lower() for m in _PROJECT_MARKERS):
        return "project"
    if any(m.lower() in blob for m in _PRODUCT_MARKERS):
        return "product"
    if _looks_like_person(n):
        return "person"
    return "auto"


def name_similarity(a: str, b: str) -> float:
    ka, kb = normalize_name_key(a), normalize_name_key(b)
    if not ka or not kb:
        return 0.0
    if ka == kb:
        return 1.0
    if ka in kb or kb in ka:
        shorter, longer = (ka, kb) if len(ka) <= len(kb) else (kb, ka)
        # avoid "AI" matching everything
        if len(shorter) < 2:
            return 0.0
        return 0.72 + 0.2 * (len(shorter) / max(len(longer), 1))
    return SequenceMatcher(None, ka, kb).ratio()


def collect_name_keys(entity: dict[str, Any]) -> set[str]:
    keys = {normalize_name_key(entity.get("name") or "")}
    for a in entity.get("aliases") or []:
        keys.add(normalize_name_key(str(a)))
    return {k for k in keys if k}


def duplicate_pairs(
    entities: list[dict[str, Any]],
    *,
    min_score: float = 0.82,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """Score likely duplicate entity pairs (derived, not mock)."""
    items: list[dict[str, Any]] = []
    # Pre-index by first char / prefix to cut O(n^2) a bit
    by_prefix: dict[str, list[dict[str, Any]]] = {}
    for e in entities:
        key = normalize_name_key(e.get("name") or "")
        pref = key[:2] if len(key) >= 2 else key[:1]
        by_prefix.setdefault(pref or "_", []).append(e)

    seen: set[tuple[str, str]] = set()
    candidates: list[tuple[float, dict[str, Any], dict[str, Any]]] = []

    for bucket in by_prefix.values():
        n = len(bucket)
        for i in range(n):
            a = bucket[i]
            a_keys = collect_name_keys(a)
            for j in range(i + 1, n):
                b = bucket[j]
                if a.get("id") == b.get("id"):
                    continue
                pair = tuple(sorted((str(a.get("id")), str(b.get("id")))))
                if pair in seen:
                    continue
                b_keys = collect_name_keys(b)
                score = 0.0
                # alias / exact key overlap
                if a_keys & b_keys:
                    score = 1.0
                else:
                    score = name_similarity(a.get("name") or "", b.get("name") or "")
                    for ak in a_keys:
                        for bk in b_keys:
                            score = max(score, name_similarity(ak, bk))
                if score >= min_score:
                    seen.add(pair)
                    candidates.append((score, a, b))

    # Also catch cross-prefix containment for short names (e.g. 阿里 / 阿里巴巴) via full scan of high-degree names only
    # Skip heavy full scan — prefix buckets cover most CJK pairs sharing prefix.

    candidates.sort(key=lambda x: -x[0])
    for score, a, b in candidates[:limit]:
        items.append(
            {
                "id": f"dup-{a.get('id')}-{b.get('id')}",
                "kind": "duplicate",
                "title": f"可能重复：{a.get('name')} / {b.get('name')}",
                "priority": "high" if score >= 0.95 else "medium",
                "status": "open",
                "source": "derived",
                "score": round(score, 3),
                "entity_a": {
                    "id": a.get("id"),
                    "db_id": a.get("db_id"),
                    "name": a.get("name"),
                    "kind": a.get("kind"),
                },
                "entity_b": {
                    "id": b.get("id"),
                    "db_id": b.get("db_id"),
                    "name": b.get("name"),
                    "kind": b.get("kind"),
                },
                "actions": {
                    "open_a": entity_open_url(a),
                    "open_b": entity_open_url(b),
                    "graph_a": entity_graph_url(a),
                    "merge_keep_a": bool(a.get("db_id") and b.get("db_id")),
                },
                "can_merge": bool(a.get("db_id") and b.get("db_id")),
            }
        )
    return items


def unclassified_items(
    entities: list[dict[str, Any]],
    *,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """Entities stuck as auto/unknown — with suggested kind when guess improves."""
    out: list[dict[str, Any]] = []
    for e in entities:
        # Prefer raw DB kind — runtime guess may already upgrade display kind
        stored = (e.get("db_kind") or e.get("kind") or "auto").strip().lower()
        if stored not in ("auto", "unknown", ""):
            continue
        suggested = guess_kind(e.get("name") or "", None, e.get("roles") or "")
        out.append(
            {
                "id": f"kind-{e.get('id')}",
                "kind": "unclassified",
                "title": f"未分类实体：{e.get('name')}"
                + (f" → 建议「{suggested}」" if suggested != "auto" else ""),
                "priority": "medium" if suggested != "auto" else "low",
                "status": "open",
                "source": "derived",
                "entity": {
                    "id": e.get("id"),
                    "db_id": e.get("db_id"),
                    "name": e.get("name"),
                    "kind": stored or "auto",
                },
                "suggested_kind": suggested if suggested != "auto" else "",
                "actions": {
                    "open": entity_open_url(e),
                    "graph": entity_graph_url(e),
                },
            }
        )
        if len(out) >= limit:
            break
    return out


def weak_relation_items(
    relations: list[dict[str, Any]],
    *,
    limit: int = 40,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in relations:
        if not r.get("weak") and float(r.get("confidence") or 1) >= 0.7:
            continue
        slug = (r.get("issue_slug") or "").strip()
        # Issue console hosts weak_relations UI (#weakBox); draft resolve APIs live there.
        review = f"/admin/issue/{slug}#weakBox" if slug else ""
        out.append(
            {
                "id": f"weak-{r.get('id')}",
                "kind": "low_confidence",
                "title": f"弱关系：{(r.get('title') or '')[:48]}",
                "priority": "high" if float(r.get("confidence") or 1) < 0.5 else "medium",
                "status": "open",
                "source": "derived",
                "confidence": r.get("confidence"),
                "relation": {
                    "id": r.get("id"),
                    "source_entity": r.get("source_entity"),
                    "target_entity": r.get("target_entity"),
                    "issue_slug": slug,
                    "title": r.get("title") or "",
                },
                "actions": {
                    "graph": (
                        f"/admin/kg/graph?focus={r.get('source_entity')}"
                        + (f"&edge={r.get('id')}" if r.get("id") else "")
                    ),
                    "issue": f"/admin/issue/{slug}" if slug else "",
                    "review": review,
                },
            }
        )
        if len(out) >= limit:
            break
    return out


def orphan_items(
    entities: list[dict[str, Any]],
    relations: list[dict[str, Any]],
    *,
    limit: int = 30,
) -> list[dict[str, Any]]:
    linked: set[str] = set()
    for r in relations:
        linked.add(str(r.get("source_entity") or ""))
        linked.add(str(r.get("target_entity") or ""))
    out: list[dict[str, Any]] = []
    for e in entities:
        if e.get("merged_into"):
            continue
        eid = str(e.get("id") or "")
        if eid in linked:
            continue
        out.append(
            {
                "id": f"iso-{eid}",
                "kind": "orphan",
                "title": f"孤立实体：{e.get('name')}",
                "priority": "low",
                "status": "open",
                "source": "derived",
                "entity": {"id": eid, "db_id": e.get("db_id"), "name": e.get("name")},
                "actions": {
                    "open": entity_open_url(e),
                    "graph": entity_graph_url(e),
                },
            }
        )
        if len(out) >= limit:
            break
    return out


_DIRTY_TITLE_MARKERS = ("·", "—", "•", "|")


def looks_like_relation_title(name: str) -> bool:
    """Heuristic: entity name still looks like an unsplit relation card title."""
    n = (name or "").strip()
    if len(n) < 5:
        return False
    if any(m in n for m in _DIRTY_TITLE_MARKERS):
        return True
    if re.search(r"\s[-/]\s", n):
        return True
    return False


def dirty_name_items(
    entities: list[dict[str, Any]],
    *,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Historical dirty rows: full relation titles registered as entity names."""
    out: list[dict[str, Any]] = []
    for e in entities:
        if e.get("merged_into"):
            continue
        name = e.get("name") or ""
        if not looks_like_relation_title(name):
            continue
        suggested = [p.strip() for p in re.split(r"[·—\-|/•]", name) if len(p.strip()) >= 1]
        out.append(
            {
                "id": f"dirty-{e.get('id')}",
                "kind": "dirty_name",
                "title": f"疑似脏实体名：{name}",
                "priority": "high",
                "status": "open",
                "source": "derived",
                "entity": {
                    "id": e.get("id"),
                    "db_id": e.get("db_id"),
                    "name": name,
                    "kind": e.get("kind"),
                },
                "suggested_parts": suggested[:4],
                "actions": {
                    "open": entity_open_url(e),
                    "graph": entity_graph_url(e),
                },
            }
        )
        if len(out) >= limit:
            break
    return out
