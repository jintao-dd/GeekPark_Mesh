"""Aggregate Mesh entities / published relations into KG admin payloads.

Real data: entities table + published_json.relations.
Synthetic/mock: governance queues, sync tasks, ontology schema defaults when sparse.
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


def _guess_kind(name: str, kind: str | None) -> str:
    k = (kind or "auto").strip().lower() or "auto"
    if k in KIND_COLORS:
        return k
    n = name or ""
    if any(x in n for x in ("团队", "编辑部", "BD", "投资")):
        return "team"
    if any(x in n for x in ("公司", "科技", "智能", "集团")):
        return "company"
    return "auto"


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


def load_entities(limit: int = 500) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    con = db.connect()
    try:
        try:
            rows = con.execute(
                "SELECT id, name, kind, roles, first_issue, aliases FROM entities ORDER BY name LIMIT ?",
                (limit,),
            ).fetchall()
        except Exception:
            return out
        for r in rows:
            d = dict(r)
            name = (d.get("name") or "").strip()
            if not name:
                continue
            kind = _guess_kind(name, d.get("kind"))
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
                    "source": "live",
                }
            )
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
                rtype = "external_weak" if weak else ("cross_team_sync" if len(teams) >= 2 else "mentioned_in")
                conf = 0.55 if weak else 0.88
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


def build_graph(max_nodes: int = 80) -> dict[str, Any]:
    entities = {e["id"]: e for e in load_entities(800)}
    relations = load_published_relations(30)
    degree: Counter[str] = Counter()
    edges: list[dict[str, Any]] = []
    for rel in relations:
        s, t = rel["source_entity"], rel["target_entity"]
        degree[s] += 1
        degree[t] += 1
        for nid, name, kind_hint in (
            (s, rel["source_name"], "company"),
            (t, rel["target_name"], "auto"),
        ):
            if nid not in entities:
                entities[nid] = {
                    "id": nid,
                    "name": name,
                    "kind": _guess_kind(name, kind_hint),
                    "kind_label": "派生",
                    "aliases": [],
                    "first_issue": rel.get("issue_slug") or "",
                    "color": KIND_COLORS.get(_guess_kind(name, kind_hint), KIND_COLORS["unknown"]),
                    "source": "derived",
                }
        edges.append(
            {
                "id": rel["id"],
                "source": s,
                "target": t,
                "label": rel["type_label"],
                "type": rel["type"],
                "confidence": rel["confidence"],
                "weak": rel["weak"],
                "issue": rel["issue_slug"],
            }
        )

    # keep densest subgraph
    ranked = sorted(degree.items(), key=lambda x: -x[1])
    keep = {nid for nid, _ in ranked[:max_nodes]}
    if len(keep) < 12:
        keep.update(list(entities.keys())[:max_nodes])
    nodes = []
    for nid in keep:
        e = entities.get(nid)
        if not e:
            continue
        nodes.append(
            {
                **e,
                "degree": degree.get(nid, 0),
                "size": 22 + min(28, degree.get(nid, 0) * 3),
            }
        )
    keep_edges = [e for e in edges if e["source"] in keep and e["target"] in keep]
    return {
        "nodes": nodes,
        "edges": keep_edges,
        "meta": {
            "node_count": len(nodes),
            "edge_count": len(keep_edges),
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


def entity_detail(entity_id: str) -> dict[str, Any] | None:
    entities = {e["id"]: e for e in load_entities(2000)}
    e = entities.get(entity_id)
    if not e:
        # try by name
        for ent in entities.values():
            if ent["name"] == entity_id or _eid(ent["name"]) == entity_id:
                e = ent
                break
    if not e:
        return None
    rels = [r for r in load_published_relations(40) if r["source_entity"] == e["id"] or r["target_entity"] == e["id"]]
    return {**e, "relations": rels, "relation_count": len(rels)}


def _governance_preview(entities: list[dict], relations: list[dict]) -> list[dict[str, Any]]:
    items = []
    # duplicates by similar names
    names = [e["name"] for e in entities]
    seen = set()
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            if a and b and (a in b or b in a) and a != b:
                key = tuple(sorted((a, b)))
                if key in seen:
                    continue
                seen.add(key)
                items.append(
                    {
                        "id": f"dup-{len(items)}",
                        "kind": "duplicate",
                        "title": f"可能重复：{a} / {b}",
                        "severity": "medium",
                        "status": "open",
                        "source": "mock",
                    }
                )
                if len(items) >= 3:
                    break
        if len(items) >= 3:
            break

    degree: Counter[str] = Counter()
    linked = set()
    for r in relations:
        degree[r["source_entity"]] += 1
        degree[r["target_entity"]] += 1
        linked.add(r["source_entity"])
        linked.add(r["target_entity"])
    orphans = [e for e in entities if e["id"] not in linked][:5]
    for e in orphans:
        items.append(
            {
                "id": f"iso-{e['id']}",
                "kind": "orphan",
                "title": f"孤立实体：{e['name']}",
                "severity": "low",
                "status": "open",
                "source": "derived",
            }
        )
    weak = [r for r in relations if r["weak"]][:5]
    for r in weak:
        items.append(
            {
                "id": f"weak-{r['id']}",
                "kind": "low_confidence",
                "title": f"低置信关系：{r['title'][:40]}",
                "severity": "medium",
                "status": "open",
                "source": "derived",
            }
        )
    return items


def governance_items() -> list[dict[str, Any]]:
    return _governance_preview(load_entities(800), load_published_relations(40))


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
