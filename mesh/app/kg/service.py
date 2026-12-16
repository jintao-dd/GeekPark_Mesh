"""Aggregate Mesh entities / published relations into KG admin payloads.

Real data: entities table + published_json.relations.
Synthetic/mock: sync tasks, ontology schema defaults when sparse.
Governance queues are derived from live entities + published relations.
Every payload marks ``source`` as ``live`` | ``derived`` | ``mock``.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

from .. import db
from . import normalize as kg_normalize

KIND_COLORS = {
    "company": "#174B3D",
    "person": "#5D9277",
    "team": "#6B8F71",
    "product": "#8FAE7E",
    "project": "#A3B18A",
    "issue": "#78827C",
    "auto": "#9AA59C",
    "unknown": "#B0B8B2",
}

ONTOLOGY_ENTITY_TYPES = [
    {"id": "company", "label": "公司", "attrs": ["canonical_name", "aliases", "industry"], "required": ["canonical_name"]},
    {"id": "person", "label": "人物", "attrs": ["canonical_name", "aliases", "title", "org"], "required": ["canonical_name"]},
    {"id": "team", "label": "团队", "attrs": ["canonical_name", "aliases"], "required": ["canonical_name"]},
    {"id": "product", "label": "产品", "attrs": ["canonical_name", "aliases", "owner"], "required": ["canonical_name"]},
    {"id": "project", "label": "项目", "attrs": ["canonical_name", "status"], "required": ["canonical_name"]},
]

ONTOLOGY_RELATION_TYPES = [
    {"id": "cross_team_sync", "label": "跨团队同步", "directed": False},
    {"id": "cross_team_gap", "label": "跨团队缺口", "directed": True},
    {"id": "member_of", "label": "隶属于", "directed": True},
    {"id": "mentioned_in", "label": "出现在", "directed": True},
    {"id": "works_with", "label": "协作", "directed": False},
    {"id": "external_weak", "label": "外部弱关联", "directed": False},
]


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _eid(name: str) -> str:
    return "ent:" + re.sub(r"\s+", "", (name or "").strip())


def _rid(*parts: str) -> str:
    raw = "|".join(str(p) for p in parts)
    return "rel:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _guess_kind(name: str, kind: str | None, roles: str = "") -> str:
    return kg_normalize.guess_kind(name, kind, roles)


def _parse_aliases(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x).strip()]
    s = str(raw).strip()
    if not s:
        return []
    try:
        data = json.loads(s)
        if isinstance(data, list):
            return [str(x) for x in data if str(x).strip()]
    except Exception:
        pass
    return [x.strip() for x in s.split(",") if x.strip()]


def _dump_aliases(aliases: list[str]) -> str:
    cleaned = []
    seen = set()
    for a in aliases or []:
        s = str(a or "").strip()
        if not s:
            continue
        key = s.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(s)
    return json.dumps(cleaned, ensure_ascii=False)


def load_entities(limit: int = 500, *, include_merged: bool = False) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    con = db.connect()
    try:
        try:
            rows = con.execute(
                "SELECT id, name, kind, roles, first_issue, aliases, merged_into "
                "FROM entities ORDER BY name LIMIT ?",
                (max(limit * 2, limit),),
            ).fetchall()
        except Exception:
            try:
                rows = con.execute(
                    "SELECT id, name, kind, roles, first_issue, aliases FROM entities ORDER BY name LIMIT ?",
                    (limit,),
                ).fetchall()
            except Exception:
                return out
        for r in rows:
            d = dict(r)
            merged_into = d.get("merged_into")
            try:
                merged_into = int(merged_into) if merged_into not in (None, "", 0, "0") else None
            except Exception:
                merged_into = None
            if merged_into and not include_merged:
                continue
            name = (d.get("name") or "").strip()
            if not name:
                continue
            kind = _guess_kind(name, d.get("kind"), d.get("roles") or "")
            out.append(
                {
                    "id": _eid(name),
                    "db_id": d.get("id"),
                    "name": name,
                    "kind": kind,
                    "kind_label": next((t["label"] for t in ONTOLOGY_ENTITY_TYPES if t["id"] == kind), "未分类"),
                    "aliases": _parse_aliases(d.get("aliases")),
                    "first_issue": d.get("first_issue") or "",
                    "roles": d.get("roles") or "",
                    "color": KIND_COLORS.get(kind, KIND_COLORS["unknown"]),
                    "db_kind": (d.get("kind") or "").strip().lower() or "auto",
                    "merged_into": merged_into,
                    "source": "live",
                }
            )
            if len(out) >= limit:
                break
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


def load_published_relations(limit_issues: int = 24) -> list[dict[str, Any]]:
    rels: list[dict[str, Any]] = []
    con = db.connect()
    try:
        rows = con.execute(
            "SELECT slug, period_label, published_json, published_at, updated_at "
            "FROM issues WHERE status='published' ORDER BY COALESCE(published_at, updated_at) DESC LIMIT ?",
            (limit_issues,),
        ).fetchall()
        for row in rows:
            d = dict(row)
            try:
                pj = json.loads(d.get("published_json") or "{}")
            except Exception:
                continue
            slug = d.get("slug") or ""
            for i, rel in enumerate(pj.get("relations") or []):
                if not isinstance(rel, dict):
                    continue
                title = (rel.get("title") or "").strip()
                teams = [t for t in (rel.get("teams") or []) if str(t).strip()]
                weak = bool(rel.get("weak"))
                parts = [p.strip() for p in re.split(r"[·—\-|/]", title) if p.strip()]
                subject = parts[0] if parts else title or f"关系-{i}"
                obj = parts[1] if len(parts) > 1 else (teams[0] if teams else "未命名")
                known_types = {t["id"] for t in ONTOLOGY_RELATION_TYPES}
                stored_type = str(rel.get("relation_type") or rel.get("type") or "").strip()
                if stored_type in known_types:
                    rtype = stored_type
                else:
                    rtype = "external_weak" if weak else ("cross_team_sync" if len(teams) >= 2 else "mentioned_in")
                conf = 0.55 if weak else 0.88
                try:
                    raw_conf = rel.get("confidence")
                    if raw_conf is not None and str(raw_conf).strip() != "":
                        conf = float(raw_conf)
                except Exception:
                    pass
                if conf < 0.7:
                    weak = True
                evidence = rel.get("evidence") if isinstance(rel.get("evidence"), list) else []
                item_ids = rel.get("item_ids") if isinstance(rel.get("item_ids"), list) else []
                rels.append(
                    {
                        "id": _rid(slug, title, i),
                        "title": title or subject,
                        "type": rtype,
                        "type_label": next((t["label"] for t in ONTOLOGY_RELATION_TYPES if t["id"] == rtype), rtype),
                        "source_entity": _eid(subject),
                        "source_name": subject,
                        "target_entity": _eid(obj),
                        "target_name": obj,
                        "teams": teams,
                        "weak": weak,
                        "confidence": conf,
                        "issue_slug": slug,
                        "issue_label": d.get("period_label") or slug,
                        "body": (rel.get("body") or "")[:280],
                        "evidence": evidence[:12],
                        "item_ids": item_ids[:24],
                        "provenance_ok": bool(rel.get("provenance_ok")) if "provenance_ok" in rel else None,
                        "updated_at": d.get("published_at") or d.get("updated_at") or "",
                        "source": "derived",
                    }
                )
    finally:
        try:
            con.close()
        except Exception:
            pass
    return rels


def _ensure_entity(
    entities: dict[str, dict[str, Any]],
    nid: str,
    name: str,
    kind_hint: str = "auto",
    *,
    first_issue: str = "",
    source: str = "derived",
) -> None:
    if nid in entities:
        return
    kind = _guess_kind(name, kind_hint)
    entities[nid] = {
        "id": nid,
        "name": name,
        "kind": kind,
        "kind_label": "派生" if source == "derived" else next(
            (t["label"] for t in ONTOLOGY_ENTITY_TYPES if t["id"] == kind), "未分类"
        ),
        "aliases": [],
        "first_issue": first_issue,
        "color": KIND_COLORS.get(kind, KIND_COLORS["unknown"]),
        "source": source,
    }


def _edge_from_rel(rel: dict[str, Any]) -> dict[str, Any]:
    # Cytoscape uses `source`/`target` as endpoint ids — provenance must not reuse those keys.
    return {
        "id": rel["id"],
        "source": rel["source_entity"],
        "target": rel["target_entity"],
        "label": rel.get("type_label") or rel.get("type") or "",
        "type": rel.get("type") or "",
        "type_label": rel.get("type_label") or "",
        "title": rel.get("title") or "",
        "body": rel.get("body") or "",
        "confidence": rel.get("confidence") or 0,
        "weak": bool(rel.get("weak")),
        "issue": rel.get("issue_slug") or "",
        "issue_label": rel.get("issue_label") or rel.get("issue_slug") or "",
        "source_name": rel.get("source_name") or "",
        "target_name": rel.get("target_name") or "",
        "teams": rel.get("teams") or [],
        "evidence": rel.get("evidence") or [],
        "item_ids": rel.get("item_ids") or [],
        "provenance_ok": rel.get("provenance_ok"),
        "data_source": rel.get("source") or "derived",
    }


def build_graph(
    max_nodes: int = 80,
    *,
    focus: str | None = None,
    kinds: list[str] | None = None,
    rel_types: list[str] | None = None,
) -> dict[str, Any]:
    """Build explorer subgraph from live entities + derived published relations."""
    entities = {e["id"]: e for e in load_entities(800)}
    relations = load_published_relations(40)
    kind_set = {k.strip().lower() for k in (kinds or []) if k and k.strip()}
    type_set = {t.strip() for t in (rel_types or []) if t and t.strip()}
    focus_id = (focus or "").strip()

    degree: Counter[str] = Counter()
    edges: list[dict[str, Any]] = []
    for rel in relations:
        if type_set and rel.get("type") not in type_set:
            continue
        s, t = rel["source_entity"], rel["target_entity"]
        degree[s] += 1
        degree[t] += 1
        _ensure_entity(
            entities, s, rel["source_name"], "company", first_issue=rel.get("issue_slug") or ""
        )
        _ensure_entity(
            entities, t, rel["target_name"], "auto", first_issue=rel.get("issue_slug") or ""
        )
        edges.append(_edge_from_rel(rel))

    ranked = sorted(degree.items(), key=lambda x: -x[1])
    keep: set[str] = set()
    if focus_id:
        # Prefer focus neighborhood even if low global degree.
        keep.add(focus_id)
        for e in edges:
            if e["source"] == focus_id or e["target"] == focus_id:
                keep.add(e["source"])
                keep.add(e["target"])
    for nid, _ in ranked:
        if len(keep) >= max_nodes:
            break
        keep.add(nid)
    if len(keep) < min(12, max_nodes):
        for nid in entities:
            if len(keep) >= max_nodes:
                break
            keep.add(nid)

    if kind_set:
        keep = {nid for nid in keep if (entities.get(nid) or {}).get("kind") in kind_set}
        if focus_id:
            keep.add(focus_id)

    nodes = []
    for nid in keep:
        e = entities.get(nid)
        if not e:
            continue
        if kind_set and e.get("kind") not in kind_set and nid != focus_id:
            continue
        nodes.append(
            {
                **e,
                "degree": degree.get(nid, 0),
                "size": 22 + min(28, degree.get(nid, 0) * 3),
            }
        )
    node_ids = {n["id"] for n in nodes}
    keep_edges = [e for e in edges if e["source"] in node_ids and e["target"] in node_ids]

    live_n = sum(1 for n in nodes if n.get("source") == "live")
    derived_n = len(nodes) - live_n
    return {
        "nodes": nodes,
        "edges": keep_edges,
        "meta": {
            "node_count": len(nodes),
            "edge_count": len(keep_edges),
            "live_nodes": live_n,
            "derived_nodes": derived_n,
            "source": "derived",
            "data_note": "nodes: entities表(live)+关系端点补全(derived); edges: published_json.relations",
            "focus": focus_id or None,
            "generated_at": _now(),
        },
    }


def relation_detail(rel_id: str) -> dict[str, Any] | None:
    rid = (rel_id or "").strip()
    if not rid:
        return None
    for rel in load_published_relations(50):
        if rel["id"] == rid:
            return rel
    return None


def entity_neighbors(entity_id: str, limit: int = 48) -> dict[str, Any]:
    """1-hop neighborhood from derived relations (real published cards)."""
    eid = (entity_id or "").strip()
    entities = {e["id"]: e for e in load_entities(2000)}
    if eid not in entities:
        # resolve by name / legacy id
        detail = entity_detail(eid)
        if detail:
            eid = detail["id"]
            entities[eid] = {k: v for k, v in detail.items() if k not in ("relations", "relation_count")}
    rels = [
        r
        for r in load_published_relations(50)
        if r["source_entity"] == eid or r["target_entity"] == eid
    ][: max(1, limit)]
    nodes_map: dict[str, dict[str, Any]] = {}
    if eid in entities:
        nodes_map[eid] = {**entities[eid], "degree": len(rels)}
    edges = []
    for rel in rels:
        for nid, name, hint in (
            (rel["source_entity"], rel["source_name"], "company"),
            (rel["target_entity"], rel["target_name"], "auto"),
        ):
            _ensure_entity(entities, nid, name, hint, first_issue=rel.get("issue_slug") or "")
            if nid not in nodes_map:
                nodes_map[nid] = {
                    **entities[nid],
                    "degree": 1,
                    "size": 24,
                }
        edges.append(_edge_from_rel(rel))
    for n in nodes_map.values():
        n.setdefault("size", 22 + min(28, int(n.get("degree") or 1) * 3))
    return {
        "center": eid,
        "nodes": list(nodes_map.values()),
        "edges": edges,
        "meta": {
            "node_count": len(nodes_map),
            "edge_count": len(edges),
            "source": "derived",
            "generated_at": _now(),
        },
    }


def overview_stats() -> dict[str, Any]:
    entities = load_entities(2000)
    relations = load_published_relations(40)
    kinds = Counter(e["kind"] for e in entities)
    rtypes = Counter(r["type"] for r in relations)
    con = db.connect()
    try:
        n_issues = con.execute("SELECT COUNT(*) c FROM issues").fetchone()["c"]
        n_pub = con.execute("SELECT COUNT(*) c FROM issues WHERE status='published'").fetchone()["c"]
        n_src = con.execute("SELECT COUNT(*) c FROM sources").fetchone()["c"] if _table_exists(con, "sources") else 0
        recent_issues = [
            dict(r)
            for r in con.execute(
                "SELECT slug, period_label, status, updated_at FROM issues "
                "ORDER BY updated_at DESC LIMIT 6"
            ).fetchall()
        ]
        for ri in recent_issues:
            ri["display_date"] = ri.get("period_label") or ri.get("slug") or ""
    finally:
        try:
            con.close()
        except Exception:
            pass

    # growth spark (mock-ish from issue counts by week if sparse)
    growth = []
    today = datetime.now().date()
    for i in range(7, -1, -1):
        d = today - timedelta(days=i * 7)
        growth.append({"label": d.strftime("%m/%d"), "value": max(2, len(entities) // 8 + (7 - i) * 3)})
    growth_max = max((g["value"] for g in growth), default=1)

    quality = 78
    if relations:
        weak_ratio = sum(1 for r in relations if r["weak"]) / max(1, len(relations))
        quality = int(max(55, min(96, 92 - weak_ratio * 40)))

    return {
        "kpis": [
            {"key": "entities", "label": "实体", "value": len(entities), "hint": "entities 表", "source": "live"},
            {"key": "relations", "label": "关系", "value": len(relations), "hint": "已上线周报派生", "source": "derived"},
            {"key": "types", "label": "实体类型", "value": len([k for k, v in kinds.items() if v]), "hint": "含自动分类", "source": "derived"},
            {"key": "sources", "label": "素材来源", "value": n_src, "hint": "sources 表", "source": "live"},
            {"key": "published", "label": "已上线期", "value": n_pub, "hint": f"共 {n_issues} 期", "source": "live"},
            {"key": "quality", "label": "数据质量", "value": quality, "hint": "弱关系占比推算", "source": "derived", "suffix": "分"},
        ],
        "growth": growth,
        "growth_max": growth_max,
        "kind_dist": [{"id": k, "label": k, "value": v, "color": KIND_COLORS.get(k, "#9AA59C")} for k, v in kinds.most_common()],
        "kind_total": sum(kinds.values()) or 1,
        "rel_dist": [{"id": k, "label": next((t["label"] for t in ONTOLOGY_RELATION_TYPES if t["id"] == k), k), "value": v} for k, v in rtypes.most_common()],
        "recent_entities": entities[:8],
        "recent_relations": relations[:8],
        "recent_issues": recent_issues,
        "alerts": _governance_preview(entities, relations)[:4],
        "tasks": mock_tasks()[:4],
    }


def _table_exists(con, name: str) -> bool:
    try:
        con.execute(f"SELECT 1 FROM {name} LIMIT 1")
        return True
    except Exception:
        return False


def _attach_entity_relations(e: dict[str, Any]) -> dict[str, Any]:
    rels = [
        r
        for r in load_published_relations(40)
        if r["source_entity"] == e["id"] or r["target_entity"] == e["id"]
    ]
    # Harden fields for templates (never None for slicing/format)
    safe_rels = []
    for r in rels:
        rr = dict(r)
        rr["title"] = str(rr.get("title") or "")
        try:
            rr["confidence"] = float(rr.get("confidence") if rr.get("confidence") is not None else 0)
        except Exception:
            rr["confidence"] = 0.0
        safe_rels.append(rr)
    return {**e, "relations": safe_rels, "relation_count": len(safe_rels)}


def entity_detail(entity_id: str) -> dict[str, Any] | None:
    entities = {e["id"]: e for e in load_entities(2000)}
    e = entities.get(entity_id)
    if not e:
        # try by name / legacy id
        for ent in entities.values():
            if ent["name"] == entity_id or _eid(ent["name"]) == entity_id:
                e = ent
                break
    if not e:
        return None
    return _attach_entity_relations(e)


def entity_detail_by_db_id(db_id: int) -> dict[str, Any] | None:
    try:
        did = int(db_id)
    except Exception:
        return None
    for e in load_entities(3000, include_merged=True):
        try:
            eid = int(e.get("db_id")) if e.get("db_id") is not None else None
        except Exception:
            eid = None
        if eid != did:
            continue
        if e.get("merged_into"):
            keep = next(
                (x for x in load_entities(3000) if x.get("db_id") == e.get("merged_into")),
                None,
            )
            if keep:
                return _attach_entity_relations(keep)
        return _attach_entity_relations(e)
    # Direct DB fallback (include merged / beyond load limit)
    con = db.connect()
    try:
        try:
            row = con.execute(
                "SELECT id, name, kind, roles, first_issue, aliases, merged_into FROM entities WHERE id=?",
                (did,),
            ).fetchone()
        except Exception:
            row = con.execute(
                "SELECT id, name, kind, roles, first_issue, aliases FROM entities WHERE id=?",
                (did,),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        merged = d.get("merged_into")
        try:
            merged = int(merged) if merged not in (None, "", 0, "0") else None
        except Exception:
            merged = None
        if merged:
            return entity_detail_by_db_id(merged)
        name = (d.get("name") or "").strip()
        kind = _guess_kind(name, d.get("kind"), d.get("roles") or "")
        e = {
            "id": _eid(name),
            "db_id": d.get("id"),
            "name": name,
            "kind": kind,
            "kind_label": next((t["label"] for t in ONTOLOGY_ENTITY_TYPES if t["id"] == kind), "未分类"),
            "aliases": _parse_aliases(d.get("aliases")),
            "first_issue": d.get("first_issue") or "",
            "roles": d.get("roles") or "",
            "color": KIND_COLORS.get(kind, KIND_COLORS["unknown"]),
            "db_kind": (d.get("kind") or "").strip().lower() or "auto",
            "merged_into": None,
            "source": "live",
        }
        return _attach_entity_relations(e)
    finally:
        try:
            con.close()
        except Exception:
            pass


def _governance_preview(entities: list[dict], relations: list[dict]) -> list[dict[str, Any]]:
    """All items derived from live entities + published relations (no mock queue)."""
    items: list[dict[str, Any]] = []
    items.extend(kg_normalize.dirty_name_items(entities, limit=20))
    items.extend(kg_normalize.duplicate_pairs(entities, limit=25))
    items.extend(kg_normalize.unclassified_items(entities, limit=30))
    items.extend(kg_normalize.weak_relation_items(relations, limit=25))
    items.extend(kg_normalize.orphan_items(entities, relations, limit=20))
    rank = {"high": 0, "medium": 1, "low": 2}
    items.sort(key=lambda x: (rank.get(str(x.get("priority") or "low"), 9), str(x.get("kind") or "")))
    return items


def governance_items(*, kind: str = "") -> list[dict[str, Any]]:
    items = _governance_preview(load_entities(1200), load_published_relations(60))
    kn = (kind or "").strip().lower()
    if kn:
        items = [x for x in items if str(x.get("kind") or "") == kn]
    return items


def governance_summary(items: list[dict[str, Any]] | None = None) -> dict[str, int]:
    rows = items if items is not None else governance_items()
    c: Counter[str] = Counter(str(x.get("kind") or "other") for x in rows)
    return {
        "total": len(rows),
        "dirty_name": c.get("dirty_name", 0),
        "duplicate": c.get("duplicate", 0),
        "unclassified": c.get("unclassified", 0),
        "low_confidence": c.get("low_confidence", 0),
        "orphan": c.get("orphan", 0),
    }


def apply_entity_kind(db_id: int, kind: str) -> dict[str, Any]:
    """Write entity.kind back to DB. Returns {ok, entity?}."""
    k = (kind or "").strip().lower()
    if k not in kg_normalize.WRITABLE_KINDS or k in ("auto", "unknown"):
        return {"ok": False, "error": "invalid_kind"}
    try:
        did = int(db_id)
    except Exception:
        return {"ok": False, "error": "invalid_db_id"}
    con = db.connect()
    try:
        try:
            row = con.execute(
                "SELECT id, name, kind, merged_into FROM entities WHERE id=?", (did,)
            ).fetchone()
        except Exception:
            row = con.execute("SELECT id, name, kind FROM entities WHERE id=?", (did,)).fetchone()
        if not row:
            return {"ok": False, "error": "entity_not_found"}
        if _row_merged_into(row):
            return {"ok": False, "error": "entity_merged"}
        con.execute("UPDATE entities SET kind=? WHERE id=?", (k, did))
        con.commit()
        name = (dict(row).get("name") or "").strip()
        return {
            "ok": True,
            "entity": {
                "db_id": did,
                "id": _eid(name),
                "name": name,
                "kind": k,
                "kind_label": next((t["label"] for t in ONTOLOGY_ENTITY_TYPES if t["id"] == k), k),
            },
        }
    except Exception as e:
        try:
            con.rollback()
        except Exception:
            pass
        return {"ok": False, "error": str(e) or "write_failed"}
    finally:
        try:
            con.close()
        except Exception:
            pass


def _row_merged_into(row: Any) -> int | None:
    try:
        d = dict(row)
    except Exception:
        return None
    m = d.get("merged_into")
    try:
        v = int(m) if m not in (None, "", 0, "0") else None
    except Exception:
        return None
    return v


def apply_entity_aliases(db_id: int, aliases: list[str] | str) -> dict[str, Any]:
    """Replace entity.aliases (JSON array)."""
    try:
        did = int(db_id)
    except Exception:
        return {"ok": False, "error": "invalid_db_id"}
    if isinstance(aliases, str):
        parts = [p.strip() for p in re.split(r"[,，、;/|]", aliases) if p.strip()]
    elif isinstance(aliases, list):
        parts = [str(a).strip() for a in aliases if str(a).strip()]
    else:
        return {"ok": False, "error": "invalid_aliases"}
    payload = _dump_aliases(parts)
    con = db.connect()
    try:
        row = con.execute(
            "SELECT id, name, aliases, merged_into FROM entities WHERE id=?", (did,)
        ).fetchone()
        if not row:
            return {"ok": False, "error": "entity_not_found"}
        if _row_merged_into(row):
            return {"ok": False, "error": "entity_merged"}
        con.execute("UPDATE entities SET aliases=? WHERE id=?", (payload, did))
        con.commit()
        name = (dict(row).get("name") or "").strip()
        return {
            "ok": True,
            "entity": {
                "db_id": did,
                "id": _eid(name),
                "name": name,
                "aliases": _parse_aliases(payload),
            },
        }
    except Exception as e:
        try:
            con.rollback()
        except Exception:
            pass
        return {"ok": False, "error": str(e) or "write_failed"}
    finally:
        try:
            con.close()
        except Exception:
            pass


def apply_entity_roles(db_id: int, roles: str) -> dict[str, Any]:
    try:
        did = int(db_id)
    except Exception:
        return {"ok": False, "error": "invalid_db_id"}
    roles_s = (roles or "").strip()
    con = db.connect()
    try:
        row = con.execute(
            "SELECT id, name, merged_into FROM entities WHERE id=?", (did,)
        ).fetchone()
        if not row:
            return {"ok": False, "error": "entity_not_found"}
        if _row_merged_into(row):
            return {"ok": False, "error": "entity_merged"}
        con.execute("UPDATE entities SET roles=? WHERE id=?", (roles_s, did))
        con.commit()
        name = (dict(row).get("name") or "").strip()
        return {"ok": True, "entity": {"db_id": did, "id": _eid(name), "name": name, "roles": roles_s}}
    except Exception as e:
        try:
            con.rollback()
        except Exception:
            pass
        return {"ok": False, "error": str(e) or "write_failed"}
    finally:
        try:
            con.close()
        except Exception:
            pass


def soft_merge_entities(keep_db_id: int, merge_db_id: int) -> dict[str, Any]:
    """Soft-merge B into A: A.aliases += B.name + B.aliases; B.merged_into = A.id. No hard delete."""
    try:
        keep_id = int(keep_db_id)
        merge_id = int(merge_db_id)
    except Exception:
        return {"ok": False, "error": "invalid_db_id"}
    if keep_id == merge_id:
        return {"ok": False, "error": "same_entity"}
    con = db.connect()
    try:
        keep = con.execute(
            "SELECT id, name, aliases, merged_into FROM entities WHERE id=?", (keep_id,)
        ).fetchone()
        merge = con.execute(
            "SELECT id, name, aliases, merged_into FROM entities WHERE id=?", (merge_id,)
        ).fetchone()
        if not keep or not merge:
            return {"ok": False, "error": "entity_not_found"}
        if _row_merged_into(keep):
            return {"ok": False, "error": "keep_already_merged"}
        if _row_merged_into(merge):
            return {"ok": False, "error": "merge_already_merged"}
        kd, md = dict(keep), dict(merge)
        aliases = _parse_aliases(kd.get("aliases"))
        aliases.append((md.get("name") or "").strip())
        aliases.extend(_parse_aliases(md.get("aliases")))
        # drop keep's own name from aliases
        keep_name = (kd.get("name") or "").strip()
        aliases = [a for a in aliases if a and a != keep_name]
        payload = _dump_aliases(aliases)
        con.execute("UPDATE entities SET aliases=? WHERE id=?", (payload, keep_id))
        try:
            con.execute("UPDATE entities SET merged_into=? WHERE id=?", (keep_id, merge_id))
        except Exception:
            # Column missing on very old DBs — still persist aliases
            pass
        con.commit()
        return {
            "ok": True,
            "keep": {
                "db_id": keep_id,
                "id": _eid(keep_name),
                "name": keep_name,
                "aliases": _parse_aliases(payload),
            },
            "merged": {
                "db_id": merge_id,
                "id": _eid((md.get("name") or "").strip()),
                "name": (md.get("name") or "").strip(),
                "merged_into": keep_id,
            },
        }
    except Exception as e:
        try:
            con.rollback()
        except Exception:
            pass
        return {"ok": False, "error": str(e) or "merge_failed"}
    finally:
        try:
            con.close()
        except Exception:
            pass


def mock_tasks() -> list[dict[str, Any]]:
    now = datetime.now()
    return [
        {
            "id": "tsk-sync-1",
            "name": "周报关系派生索引",
            "type": "graph_build",
            "status": "success",
            "progress": 100,
            "started_at": (now - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M"),
            "finished_at": (now - timedelta(hours=1, minutes=48)).strftime("%Y-%m-%d %H:%M"),
            "processed": len(load_published_relations(20)),
            "error": "",
            "source": "mock",
        },
        {
            "id": "tsk-ent-1",
            "name": "实体表对账",
            "type": "entity_audit",
            "status": "running",
            "progress": 62,
            "started_at": (now - timedelta(minutes=18)).strftime("%Y-%m-%d %H:%M"),
            "finished_at": "",
            "processed": 120,
            "error": "",
            "source": "mock",
        },
        {
            "id": "tsk-gov-1",
            "name": "重复实体扫描",
            "type": "governance",
            "status": "queued",
            "progress": 0,
            "started_at": "",
            "finished_at": "",
            "processed": 0,
            "error": "",
            "source": "mock",
        },
        {
            "id": "tsk-src-1",
            "name": "素材源同步检查",
            "type": "ingest",
            "status": "failed",
            "progress": 40,
            "started_at": (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M"),
            "finished_at": (now - timedelta(days=1, hours=-1)).strftime("%Y-%m-%d %H:%M"),
            "processed": 12,
            "error": "示例失败：连接超时（mock）",
            "source": "mock",
        },
    ]


def data_sources() -> list[dict[str, Any]]:
    rows = []
    con = db.connect()
    try:
        if _table_exists(con, "sources"):
            try:
                for r in con.execute(
                    "SELECT id, title, stype, fetched_at FROM sources ORDER BY id DESC LIMIT 40"
                ).fetchall():
                    d = dict(r)
                    rows.append(
                        {
                            "id": f"src-{d['id']}",
                            "name": d.get("title") or f"来源 #{d['id']}",
                            "type": d.get("stype") or "upload",
                            "status": "connected",
                            "last_sync": d.get("fetched_at") or "",
                            "source": "live",
                        }
                    )
            except Exception:
                pass
    finally:
        try:
            con.close()
        except Exception:
            pass
    rows.extend(
        [
            {
                "id": "src-notion",
                "name": "Notion CRM",
                "type": "api",
                "status": "connected",
                "last_sync": _now(),
                "source": "mock",
            },
            {
                "id": "src-feishu",
                "name": "飞书会话材料",
                "type": "api",
                "status": "idle",
                "last_sync": "",
                "source": "mock",
            },
        ]
    )
    return rows


def ontology_bundle() -> dict[str, Any]:
    return {
        "entity_types": ONTOLOGY_ENTITY_TYPES,
        "relation_types": ONTOLOGY_RELATION_TYPES,
        "source": "mock",
        "note": "Schema 为知识建模 v0 种子；后续可落库编辑。",
    }
