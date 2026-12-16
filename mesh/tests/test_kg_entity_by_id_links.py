"""Entity detail links must use numeric by-id to survive names with / % #."""
from __future__ import annotations

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pathlib import Path
from urllib.parse import quote

from app.kg.normalize import entity_graph_url, entity_open_url
from app.kg import service


def _env():
    root = Path(__file__).resolve().parents[1] / "app" / "templates"
    env = Environment(loader=FileSystemLoader(str(root)), autoescape=select_autoescape())
    env.filters["urlencode"] = lambda u: quote(str(u or ""), safe="")
    return env


class _Req:
    query_params = {}
    url = type("U", (), {"path": "/admin/kg/entities"})()
    cookies = {}
    headers = {}


def test_entity_url_helpers_prefer_db_id():
    e = {"id": "ent:3D生成/世界模型", "db_id": 42, "name": "3D生成/世界模型"}
    assert entity_open_url(e) == "/admin/kg/entities/by-id/42"
    assert entity_graph_url(e) == "/admin/kg/graph?focus_db_id=42"
    assert "/世界模型" not in entity_open_url(e)


def test_entities_list_template_uses_by_id():
    env = _env()
    t = env.get_template("kg/entities.html")
    e = {
        "id": "ent:3D生成/世界模型",
        "name": "3D生成/世界模型",
        "kind": "auto",
        "kind_label": "未分类",
        "db_id": 42,
        "aliases": [],
        "first_issue": "2024-08-14",
    }
    html = t.render(request=_Req(), user={}, perms={}, entities=[e], q="", kind="", kinds=["auto"])
    assert "/admin/kg/entities/by-id/42" in html
    assert "focus_db_id=42" in html
    assert "ent%3A" not in html  # should not path-encode name when db_id present


def test_entity_detail_template_survives_null_title_confidence():
    env = _env()
    t = env.get_template("kg/entity_detail.html")
    entity = {
        "id": "ent:x",
        "name": "x",
        "kind": "auto",
        "kind_label": "未分类",
        "db_kind": "auto",
        "source": "live",
        "db_id": 9,
        "aliases": [],
        "first_issue": "",
        "roles": "",
        "relation_count": 1,
        "relations": [
            {
                "source_name": "a",
                "target_name": "b",
                "title": None,
                "id": "rel:1",
                "confidence": None,
            }
        ],
    }
    # Mimic service hardening
    for r in entity["relations"]:
        r["title"] = str(r.get("title") or "")
        r["confidence"] = float(r.get("confidence") or 0)
    html = t.render(request=_Req(), user={}, perms={}, entity=entity)
    assert "focus_db_id=9" in html


def test_attach_entity_relations_hardens_none(monkeypatch):
    monkeypatch.setattr(
        service,
        "load_published_relations",
        lambda *_a, **_k: [
            {
                "id": "rel:1",
                "source_entity": "ent:a",
                "target_entity": "ent:b",
                "title": None,
                "confidence": None,
                "source_name": "a",
                "target_name": "b",
            }
        ],
    )
    out = service._attach_entity_relations(
        {"id": "ent:a", "name": "a", "db_id": 1, "kind": "auto"}
    )
    assert out["relations"][0]["title"] == ""
    assert out["relations"][0]["confidence"] == 0.0
