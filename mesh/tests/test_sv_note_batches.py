"""硅谷小纸条批次：列表 / 多选同题 / 审核决定。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app import db, presets, sv_note_batches


@pytest.fixture()
def svb_db(tmp_path, monkeypatch):
    path = str(tmp_path / "sv_batches.db")
    monkeypatch.setenv("MESH_DB", path)
    monkeypatch.delenv("MESH_DB_URL", raising=False)
    import app.db_conn as db_conn

    db_conn.DB_PATH = path
    db_conn.MESH_DB_URL = ""
    db.DB_PATH = path
    db.init_db(seed=False)
    con = db.connect()
    db.migrate(con)
    db.ensure_sv_note_schema(con)
    con.commit()
    yield con
    con.close()


def _user(con, *, display, team="硅谷 BD 团队", open_id=""):
    return db.insert_id(
        con,
        """INSERT INTO users(username, display, role, team, pw_hash, feishu_open_id)
           VALUES (?,?,?,?,?,?)""",
        (display, display, "viewer", team, "x", open_id or None),
    )


def test_ensure_schema_and_list_people(svb_db):
    con = svb_db
    uid = _user(con, display="甲", open_id="ou_a")
    other = _user(con, display="编辑路人", team="编辑部", open_id="ou_x")
    presets.create_preset(
        con,
        title="默认",
        question_template="默认题",
        scope="company",
        channel=presets.CHANNEL_SV_NOTE,
    )
    con.commit()
    out = sv_note_batches.list_people(con, page=1, page_size=10)
    assert out["total"] >= 2
    assert out["page_size"] == 10
    assert out.get("scope_label") == "公司全员"
    ids = {p["id"] for p in out["people"]}
    assert uid in ids and other in ids
    hit = next(p for p in out["people"] if p["id"] == uid)
    assert hit["effective_source"] == "company"
    assert hit["effective_label"] == "默认题"
    assert hit["has_open_id"] is True


def test_batch_assign_creates_personal(svb_db):
    con = svb_db
    a = _user(con, display="A", open_id="ou_1")
    b = _user(con, display="B", open_id="ou_2")
    con.commit()
    r = sv_note_batches.batch_assign_presets(
        con,
        user_ids=[a, b],
        title="交叉",
        question_template="个人交叉题",
        created_by=1,
    )
    assert r["ok"]
    assert r["created"] == 2
    con.commit()
    rows, src = presets.resolve_sv_effective_presets(con, {"id": a, "team": "硅谷 BD 团队"})
    assert src == "user"
    assert rows[0]["question_template"] == "个人交叉题"


def test_decide_approve_all_pending(svb_db, monkeypatch):
    con = svb_db
    uid = _user(con, display="丙", open_id="ou_c")
    presets.create_preset(
        con,
        title="默认",
        question_template="题",
        scope="company",
        channel=presets.CHANNEL_SV_NOTE,
    )
    con.commit()

    def fake_build(con, user, effective, *, answer_cache=None):
        return ("▶︎ 测试正文", [int(effective[0]["id"])], "", {})

    monkeypatch.setattr(
        "app.push_service._build_body_from_presets", fake_build
    )
    monkeypatch.setattr(
        "app.push_service.wrap_push_body",
        lambda display, body, con=None: f"Hi，{display}\n{body}",
    )
    gen = sv_note_batches.generate_batch(
        con, user_ids=[uid], require_review=True, created_by=1
    )
    assert gen["ok"]
    bid = gen["batch_id"]
    con.commit()
    drafts = sv_note_batches.list_drafts(con, bid, status="pending")
    assert drafts["total"] >= 1
    dec = sv_note_batches.decide_drafts(
        con, bid, action="approve", all_pending=True
    )
    assert dec["ok"]
    con.commit()
    approved = sv_note_batches.list_drafts(con, bid, status="approved")
    assert approved["total"] >= 1
