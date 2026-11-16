"""硅谷小纸条：频道隔离 + 权限。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app import auth, db, presets


@pytest.fixture()
def sv_db(tmp_path, monkeypatch):
    path = str(tmp_path / "sv_push.db")
    monkeypatch.setenv("MESH_DB", path)
    monkeypatch.delenv("MESH_DB_URL", raising=False)
    import app.db_conn as db_conn

    db_conn.DB_PATH = path
    db_conn.MESH_DB_URL = ""
    db.DB_PATH = path
    db.init_db(seed=False)
    con = db.connect()
    db.migrate(con)
    yield con
    con.close()


def _user(con, *, display, team, role="viewer"):
    return db.insert_id(
        con,
        """INSERT INTO users(username, display, role, team, pw_hash)
           VALUES (?,?,?,?,?)""",
        (display, display, role, team, "x"),
    )


def test_sv_note_excluded_from_effective(sv_db):
    con = sv_db
    uid = _user(con, display="甲", team="编辑部")
    presets.create_preset(
        con, title="公司日常", question_template="日常题", scope="company"
    )
    presets.create_preset(
        con,
        title="硅谷交叉",
        question_template="交叉题",
        scope="company",
        channel=presets.CHANNEL_SV_NOTE,
    )
    con.commit()
    rows, src = presets.resolve_effective_presets(con, {"id": uid, "team": "编辑部"})
    assert src == "company"
    assert [r["title"] for r in rows] == ["公司日常"]
    sv = presets.list_sv_note_presets(con)
    assert len(sv) == 1
    assert sv[0]["title"] == "硅谷交叉"
    assert (sv[0].get("channel") or "") == presets.CHANNEL_SV_NOTE


def test_can_sv_push_by_team(monkeypatch):
    monkeypatch.delenv("MESH_SV_PUSH_TEAMS", raising=False)
    assert auth.can_sv_push({"r": "owner", "t": "编辑部"})
    assert auth.can_sv_push({"r": "viewer", "t": "硅谷 BD 团队", "team": "硅谷 BD 团队"})
    assert auth.can_sv_push({"role": "editor", "team": "海外拓展"})
    assert not auth.can_sv_push({"r": "viewer", "t": "编辑部", "team": "编辑部"})


def test_list_admin_default_hides_sv(sv_db):
    con = sv_db
    presets.create_preset(con, title="A", question_template="a", scope="company")
    presets.create_preset(
        con,
        title="B",
        question_template="b",
        scope="company",
        channel=presets.CHANNEL_SV_NOTE,
    )
    con.commit()
    company = presets.list_admin(con, scope="company")
    assert [r["title"] for r in company] == ["A"]


def test_sv_personal_overrides_default(sv_db):
    con = sv_db
    uid = _user(con, display="硅谷甲", team="硅谷 BD 团队")
    presets.create_preset(
        con,
        title="默认交叉",
        question_template="默认题",
        scope="company",
        channel=presets.CHANNEL_SV_NOTE,
    )
    presets.create_preset(
        con,
        title="甲专属",
        question_template="个人题",
        scope="user",
        user_id=uid,
        channel=presets.CHANNEL_SV_NOTE,
    )
    con.commit()
    rows, src = presets.resolve_sv_effective_presets(
        con, {"id": uid, "team": "硅谷 BD 团队"}
    )
    assert src == "user"
    assert [r["title"] for r in rows] == ["甲专属"]

    uid2 = _user(con, display="硅谷乙", team="硅谷 BD 团队")
    rows2, src2 = presets.resolve_sv_effective_presets(
        con, {"id": uid2, "team": "硅谷 BD 团队"}
    )
    assert src2 == "company"
    assert [r["title"] for r in rows2] == ["默认交叉"]
