"""KG admin HTTP routes (Jinja pages + graph JSON)."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import auth
from . import islands as kg_islands
from . import service

router = APIRouter(prefix="/admin/kg", tags=["kg-admin"])
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))
templates.env.filters["urlencode"] = lambda u: quote(str(u or ""), safe="")


def _ctx(request: Request, **kw):
    u = auth.current_user(request)
    base = {
        "request": request,
        "user": u,
        "perms": auth.perms(u),
    }
    base.update(kw)
    return base


def _require_editor(request: Request):
    auth.require(request, "editor")


def _split_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [p.strip() for p in str(raw).split(",") if p.strip()]


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def kg_overview(request: Request):
    _require_editor(request)
    stats = service.overview_stats()
    return templates.TemplateResponse(
        "kg/overview.html",
        _ctx(request, stats=stats),
    )


@router.get("/graph", response_class=HTMLResponse)
def kg_graph(
    request: Request,
    focus: str = "",
    focus_db_id: int = 0,
    kinds: str = "",
    rel_types: str = "",
    legacy: str = "",
):
    _require_editor(request)
    focus_id = unquote(focus or "").strip()
    if not focus_id and focus_db_id:
        ent = service.entity_detail_by_db_id(int(focus_db_id))
        if ent:
            focus_id = ent.get("id") or ""
    kind_list = _split_csv(kinds)
    type_list = _split_csv(rel_types)
    graph = service.build_graph(focus=focus_id or None, kinds=kind_list or None, rel_types=type_list or None)
    node_kinds = sorted({n.get("kind") for n in graph.get("nodes") or [] if n.get("kind")})
    edge_types = sorted({e.get("type") for e in graph.get("edges") or [] if e.get("type")})
    graph_island = kg_islands.island_entry("graph")
    force_legacy = str(legacy or "").strip() in {"1", "true", "yes", "legacy"}
    use_legacy = force_legacy or not graph_island.get("ok")
    fallback_reason = ""
    if force_legacy:
        fallback_reason = "query_legacy"
    elif not graph_island.get("ok"):
        fallback_reason = "island_build_missing"
    bootstrap = {
        "graph": graph,
        "kinds": node_kinds,
        "edgeTypes": service.ONTOLOGY_RELATION_TYPES,
        "kindColors": service.KIND_COLORS,
        "focus": focus_id,
        "kindsSelected": kind_list,
        "relTypesSelected": type_list,
    }
    return templates.TemplateResponse(
        "kg/graph.html",
        _ctx(
            request,
            graph=graph,
            kinds=node_kinds,
            edge_types=edge_types,
            kind_colors=service.KIND_COLORS,
            focus=focus_id,
            rel_types_selected=type_list,
            kinds_selected=kind_list,
            ontology_rel_types=service.ONTOLOGY_RELATION_TYPES,
            graph_island=graph_island,
            use_legacy=use_legacy,
            fallback_reason=fallback_reason,
            graph_bootstrap=bootstrap,
        ),
    )


@router.get("/api/graph")
def kg_graph_api(
    request: Request,
    focus: str = "",
    focus_db_id: int = 0,
    kinds: str = "",
    rel_types: str = "",
    max_nodes: int = 80,
):
    _require_editor(request)
    mn = max(12, min(200, int(max_nodes or 80)))
    focus_id = unquote(focus or "").strip()
    if not focus_id and focus_db_id:
        ent = service.entity_detail_by_db_id(int(focus_db_id))
        if ent:
            focus_id = ent.get("id") or ""
    return JSONResponse(
        service.build_graph(
            mn,
            focus=focus_id or None,
            kinds=_split_csv(kinds) or None,
            rel_types=_split_csv(rel_types) or None,
        )
    )


@router.get("/api/entity")
def kg_entity_api(request: Request, id: str = "", db_id: int = 0):
    _require_editor(request)
    entity = None
    if db_id:
        entity = service.entity_detail_by_db_id(int(db_id))
    if not entity:
        eid = unquote(id or "").strip()
        if eid:
            entity = service.entity_detail(eid)
    if not entity:
        return JSONResponse({"ok": False, "error": "entity_not_found"}, status_code=404)
    return JSONResponse({"ok": True, "entity": entity})


@router.get("/api/neighbors")
def kg_entity_neighbors_api(request: Request, id: str = "", limit: int = 48):
    _require_editor(request)
    eid = unquote(id or "").strip()
    lim = max(1, min(120, int(limit or 48)))
    payload = service.entity_neighbors(eid, limit=lim)
    if not payload.get("nodes"):
        return JSONResponse({"ok": False, "error": "entity_not_found", **payload}, status_code=404)
    return JSONResponse({"ok": True, **payload})


@router.get("/api/relation")
def kg_relation_api(request: Request, id: str = ""):
    _require_editor(request)
    rid = unquote(id or "").strip()
    rel = service.relation_detail(rid)
    if not rel:
        return JSONResponse({"ok": False, "error": "relation_not_found"}, status_code=404)
    return JSONResponse({"ok": True, "relation": rel})


@router.get("/entities", response_class=HTMLResponse)
def kg_entities(request: Request, q: str = "", kind: str = ""):
    _require_editor(request)
    qn = (q or "").strip().lower()
    kn = (kind or "").strip().lower()
    entities = service.load_entities(800)
    kinds = sorted({e["kind"] for e in entities})
    if qn:
        entities = [
            e
            for e in entities
            if qn in e["name"].lower()
            or any(qn in a.lower() for a in e.get("aliases") or [])
        ]
    if kn:
        entities = [e for e in entities if e["kind"] == kn]
    return templates.TemplateResponse(
        "kg/entities.html",
        _ctx(request, entities=entities, q=q, kind=kn, kinds=kinds),
    )


@router.get("/entities/by-id/{db_id:int}", response_class=HTMLResponse)
def kg_entity_by_db_id(request: Request, db_id: int):
    """Numeric PK detail — avoids path-encoding breakage for names with / % # etc."""
    _require_editor(request)
    entity = service.entity_detail_by_db_id(db_id)
    if not entity:
        return RedirectResponse("/admin/kg/entities", status_code=302)
    return templates.TemplateResponse(
        "kg/entity_detail.html",
        _ctx(request, entity=entity),
    )


@router.get("/entities/{entity_id:path}", response_class=HTMLResponse)
def kg_entity_detail(request: Request, entity_id: str):
    _require_editor(request)
    eid = unquote(entity_id or "").strip()
    # Legacy/name links: if value is pure digits, treat as db_id
    if eid.isdigit():
        entity = service.entity_detail_by_db_id(int(eid))
    else:
        entity = service.entity_detail(eid)
    if not entity:
        return RedirectResponse("/admin/kg/entities", status_code=302)
    return templates.TemplateResponse(
        "kg/entity_detail.html",
        _ctx(request, entity=entity),
    )


@router.get("/relations", response_class=HTMLResponse)
def kg_relations(request: Request, q: str = "", type: str = ""):
    _require_editor(request)
    qn = (q or "").strip().lower()
    typ = (type or "").strip()
    relations = service.load_published_relations(50)
    if qn:
        relations = [
            r
            for r in relations
            if qn in (r.get("title") or "").lower()
            or qn in (r.get("source_name") or "").lower()
            or qn in (r.get("target_name") or "").lower()
        ]
    if typ:
        relations = [r for r in relations if r.get("type") == typ]
    return templates.TemplateResponse(
        "kg/relations.html",
        _ctx(
            request,
            relations=relations,
            q=q,
            typ=typ,
            types=service.ONTOLOGY_RELATION_TYPES,
        ),
    )


@router.get("/ontology", response_class=HTMLResponse)
def kg_ontology(request: Request):
    _require_editor(request)
    return templates.TemplateResponse(
        "kg/ontology.html",
        _ctx(request, ontology=service.ontology_bundle()),
    )


@router.get("/sources", response_class=HTMLResponse)
def kg_sources(request: Request):
    _require_editor(request)
    return templates.TemplateResponse(
        "kg/sources.html",
        _ctx(request, sources=service.data_sources()),
    )


@router.get("/governance", response_class=HTMLResponse)
def kg_governance(request: Request, kind: str = ""):
    _require_editor(request)
    kn = (kind or "").strip().lower()
    items = service.governance_items(kind=kn)
    summary = service.governance_summary(items if not kn else service.governance_items())
    return templates.TemplateResponse(
        "kg/governance.html",
        _ctx(
            request,
            items=items,
            summary=summary,
            kind_filter=kn,
            entity_kinds=service.ONTOLOGY_ENTITY_TYPES,
        ),
    )


@router.post("/api/entity/kind")
async def kg_apply_entity_kind(request: Request):
    """Apply suggested/manual kind writeback for an entity row."""
    _require_editor(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    db_id = body.get("db_id")
    kind = body.get("kind") or ""
    result = service.apply_entity_kind(db_id, kind)
    status = 200 if result.get("ok") else 400
    return JSONResponse(result, status_code=status)


@router.post("/api/entity/aliases")
async def kg_apply_entity_aliases(request: Request):
    _require_editor(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    result = service.apply_entity_aliases(body.get("db_id"), body.get("aliases") or [])
    return JSONResponse(result, status_code=200 if result.get("ok") else 400)


@router.post("/api/entity/roles")
async def kg_apply_entity_roles(request: Request):
    _require_editor(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    result = service.apply_entity_roles(body.get("db_id"), body.get("roles") or "")
    return JSONResponse(result, status_code=200 if result.get("ok") else 400)


@router.post("/api/entity/merge")
async def kg_soft_merge_entities(request: Request):
    """Soft-merge merge_db_id into keep_db_id (aliases + merged_into). No hard delete."""
    _require_editor(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    result = service.soft_merge_entities(body.get("keep_db_id"), body.get("merge_db_id"))
    return JSONResponse(result, status_code=200 if result.get("ok") else 400)


@router.get("/tasks", response_class=HTMLResponse)
def kg_tasks(request: Request):
    _require_editor(request)
    return templates.TemplateResponse(
        "kg/tasks.html",
        _ctx(request, tasks=service.mock_tasks()),
    )


@router.get("/settings", response_class=HTMLResponse)
def kg_settings(request: Request):
    _require_editor(request)
    return templates.TemplateResponse("kg/settings.html", _ctx(request))


@router.get("/lab", response_class=HTMLResponse)
def kg_islands_lab(request: Request):
    """Engineering lab: mount Vue smoke island. Not a product surface."""
    _require_editor(request)
    # Dev/rebuild may refresh files without process restart
    kg_islands.clear_manifest_cache()
    smoke = kg_islands.island_entry("smoke")
    return templates.TemplateResponse(
        "kg/lab.html",
        _ctx(request, smoke=smoke),
    )
