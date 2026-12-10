"""KG admin HTTP routes (Jinja pages + graph JSON)."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import auth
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
def kg_graph(request: Request):
    _require_editor(request)
    graph = service.build_graph()
    kinds = sorted({n.get("kind") for n in graph.get("nodes") or [] if n.get("kind")})
    return templates.TemplateResponse(
        "kg/graph.html",
        _ctx(
            request,
            graph=graph,
            kinds=kinds,
            kind_colors=service.KIND_COLORS,
        ),
    )


@router.get("/api/graph")
def kg_graph_api(request: Request):
    _require_editor(request)
    return JSONResponse(service.build_graph())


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


@router.get("/entities/{entity_id:path}", response_class=HTMLResponse)
def kg_entity_detail(request: Request, entity_id: str):
    _require_editor(request)
    eid = unquote(entity_id or "").strip()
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
def kg_governance(request: Request):
    _require_editor(request)
    return templates.TemplateResponse(
        "kg/governance.html",
        _ctx(request, items=service.governance_items()),
    )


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
