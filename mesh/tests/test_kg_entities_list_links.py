"""entities list must link by numeric id so names with / % do not 404/500."""
from __future__ import annotations

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pathlib import Path
from urllib.parse import quote

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"


class _FakeRequest:
    query_params: dict = {}
    cookies: dict = {}
    headers: dict = {}
    url = type("U", (), {"path": "/admin/kg/entities"})()


def _render(entities: list[dict]) -> str:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape())
    env.filters["urlencode"] = lambda u: quote(str(u or ""), safe="")
    tpl = env.get_template("kg/entities.html")
    return tpl.render(
        request=_FakeRequest(), user={}, perms={}, entities=entities, q="", kind="", kinds=[]
    )


def test_entities_list_links_by_db_id():
    html = _render(
        [
            {
                "id": "ent:10月超凡之旅已结束/11月5日开售",
                "db_id": 42,
                "name": "10月超凡之旅已结束/11月5日开售",
                "kind": "auto",
                "kind_label": "未分类",
                "aliases": [],
                "first_issue": "2024-08-14",
            }
        ]
    )
    assert "/admin/kg/entities/by-id/42" in html
    assert "/admin/kg/graph?focus_db_id=42" in html
    assert "/admin/kg/entities/ent%3A" not in html


def test_entities_list_falls_back_to_name_when_no_db_row():
    html = _render(
        [
            {
                "id": "ent:derived",
                "db_id": None,
                "name": "derived",
                "kind": "auto",
                "kind_label": "未分类",
                "aliases": [],
                "first_issue": "",
            }
        ]
    )
    assert "/admin/kg/entities/ent:derived" in html or "/admin/kg/entities/ent%3Aderived" in html
