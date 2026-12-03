"""各部门材料 × CRM 对照 / 通知（Preview 后）。"""
from __future__ import annotations

import sqlite3

import pytest

from app import crm_dept_notify as mod


def _con():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        """CREATE TABLE issues(
             id INTEGER PRIMARY KEY, slug TEXT, period_label TEXT, draft_json TEXT
           )"""
    )
    con.execute(
        """CREATE TABLE items(
             id INTEGER PRIMARY KEY,
             issue_id INTEGER,
             owner_team TEXT,
             entities TEXT,
             primary_name TEXT,
             text TEXT,
             channel TEXT,
             source_label TEXT,
             blocked INTEGER DEFAULT 0,
             merged_into INTEGER
           )"""
    )
    con.execute(
        """CREATE TABLE crm_people(
             id INTEGER PRIMARY KEY,
             notion_id TEXT UNIQUE,
             display_name TEXT,
             aliases TEXT,
             headline TEXT,
             sector TEXT,
             location TEXT,
             company_names TEXT,
             last_touched TEXT
           )"""
    )
    con.execute(
        """CREATE TABLE crm_companies(
             id INTEGER PRIMARY KEY,
             notion_id TEXT UNIQUE,
             name TEXT,
             aliases TEXT,
             one_liner TEXT,
             sector TEXT,
             stage TEXT
           )"""
    )
    con.execute(
        "INSERT INTO issues(id, slug, period_label, draft_json) VALUES (1,'2026-12-03','12.03', '{}')"
    )
    con.execute(
        """INSERT INTO crm_people(notion_id, display_name, aliases, headline, sector, location, last_touched)
           VALUES ('p1','韩乾源','','BD','AI','北京','2026-11-01')"""
    )
    con.execute(
        """INSERT INTO crm_companies(notion_id, name, aliases, one_liner, sector, stage)
           VALUES ('c1','破壳创智','Poké','机器人','具身智能','A轮')"""
    )
    return con


def test_compare_groups_by_team_and_skips_crm_channel():
    con = _con()
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, primary_name, text, channel, source_label, blocked)
           VALUES
           (1,1,'编辑部','["韩乾源"]','韩乾源','编辑部见了韩乾源','weekly','笔记',0),
           (2,1,'商业化','["破壳创智"]','破壳创智','商业化提到破壳创智','weekly','纪要',0),
           (3,1,'硅谷 BD 团队','["韩乾源"]','韩乾源','CRM 回声','crm','硅谷 BD 团队创业者数据库',0)
        """
    )
    out = mod.compare_issue_items(con, 1)
    assert out["hit_count"] == 2
    assert out["team_count"] == 2
    assert "编辑部" in out["teams"]
    assert "商业化" in out["teams"]
    assert out["teams"]["编辑部"]["hits"][0]["crm_kind"] == "person"
    assert out["teams"]["商业化"]["hits"][0]["crm_name"] == "破壳创智"


def test_notify_goes_to_test_open_id(monkeypatch):
    con = _con()
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'编辑部','["韩乾源"]','见了韩乾源','weekly',0)"""
    )
    compare = mod.compare_issue_items(con, 1)
    text = mod.render_notify_text(compare, slug="2026-12-03", period_label="12.03")
    assert "编辑部" in text and "韩乾源" in text and "CRM 联动" in text

    captured = {}

    def _cap(*, open_id, text):
        captured["open_id"] = open_id
        captured["text"] = text
        return {"ok": True}

    monkeypatch.setattr(mod, "send_feishu_text", _cap)
    monkeypatch.setattr(mod, "notify_open_ids", lambda: ["ou_test_me"])
    res = mod.notify_compare(compare, slug="2026-12-03", period_label="12.03")
    assert res["status"] == "sent"
    assert captured["open_id"] == "ou_test_me"
    assert "韩乾源" in captured["text"]


def test_run_for_issue_attaches_draft_sidecar(monkeypatch):
    con = _con()
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'编辑部','["破壳创智"]','谈了破壳创智','weekly',0)"""
    )
    monkeypatch.setattr(mod, "notify_compare", lambda *a, **k: {"status": "skipped", "reason": "test"})
    import app.notion_crm as notion_crm

    monkeypatch.setattr(notion_crm, "ensure_crm_schema", lambda con: None)
    out = mod.run_for_issue(
        con, slug="2026-12-03", issue_id=1, period_label="12.03", draft={"lead": "x"}, notify=True
    )
    assert out["compare"]["hit_count"] == 1
    assert out["draft"]["_crm_dept_compare"]["hit_count"] == 1
    assert out["draft"]["_crm_dept_compare"]["teams"]["编辑部"]["hits"][0]["crm_name"] == "破壳创智"


def test_disabled_skips_notify(monkeypatch):
    monkeypatch.setenv("MESH_CRM_DEPT_NOTIFY", "0")
    compare = {"teams": {"编辑部": {"hit_count": 1, "hits": [{"crm_name": "x"}]}}, "hit_count": 1, "team_count": 1}
    assert mod.notify_compare(compare, slug="s")["status"] == "skipped"
