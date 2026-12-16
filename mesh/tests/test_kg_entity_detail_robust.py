"""Entity detail routes must survive names with / % # and null relation fields."""
from __future__ import annotations

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pathlib import Path

from app.kg import normalize as kg_normalize
from app.kg import service

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"


class _FakeRequest:
    query_params: dict = {}
    cookies: dict = {}
    headers: dict = {}
    url = type("U", (), {"path": "/admin/kg/entities/x"})()


def _env() -> Environment:
    from urllib.parse import quote

    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape()
    )
    env.filters["urlencode"] = lambda u: quote(str(u or ""), safe="")
    return env


def _render(entity: dict) -> str:
    tpl = _env().get_template("kg/entity_detail.html")
    return tpl.render(request=_FakeRequest(), user={}, perms={}, entity=entity)


def _base(**kw):
    e = {
        "id": "ent:test",
        "name": "test",
        "kind": "auto",
        "kind_label": "未分类",
        "db_kind": "auto",
        "source": "live",
        "db_id": 1,
        "aliases": [],
        "first_issue": "2024-08-14",
        "roles": "",
        "relation_count": 0,
        "relations": [],
    }
    e.update(kw)
    return e


def test_entity_detail_renders_with_null_title_and_confidence():
    e = _base(
        relation_count=1,
        relations=[
            {"source_name": None, "target_name": "b", "title": None, "id": "rel:1", "confidence": None}
        ],
    )
    html = _render(e)
    # edge id is urlencoded inside the href; must not raise on None title/confidence
    assert "edge=rel%3A1" in html


def test_entity_detail_renders_without_db_row():
    html = _render(_base(db_id=None, source="derived"))
    assert "无库行" in html


def test_entity_detail_link_uses_db_id_for_tricky_names():
    e = _base(name="10月超凡之旅已结束/11月5日开售", id="ent:10月超凡之旅已结束/11月5日开售", db_id=42)
    html = _render(e)
    assert "/admin/kg/graph?focus_db_id=42" in html
    assert "/admin/kg/entities/by-id/42" not in html  # header CTA goes to graph; list links use by-id


def test_open_url_prefers_db_id():
    assert kg_normalize.entity_open_url({"db_id": 7, "id": "ent:a/b"}) == "/admin/kg/entities/by-id/7"
    assert kg_normalize.entity_open_url({"db_id": None, "id": "ent:x"}) == "/admin/kg/entities/ent:x"
    assert kg_normalize.entity_graph_url({"db_id": 7, "id": "ent:a/b"}) == "/admin/kg/graph?focus_db_id=7"


def test_attach_entity_relations_hardens_fields(monkeypatch):
    monkeypatch.setattr(
        service,
        "load_published_relations",
        lambda *a, **k: [
            {"id": "rel:1", "title": None, "confidence": None, "source_entity": "ent:x", "target_entity": "ent:y"}
        ],
    )
    out = service._attach_entity_relations({"id": "ent:x", "name": "x"})
    assert out["relations"][0]["title"] == ""
    assert out["relations"][0]["confidence"] == 0.0
    assert out["relation_count"] == 1
