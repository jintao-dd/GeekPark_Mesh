"""硅谷小纸条批次：通讯录全员 / 多选同题 / 审核决定。"""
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


def _fake_directory(people):
    def fake_dir(*, force=False):
        return [], people

    return fake_dir


def test_list_people_uses_feishu_directory_not_mesh_users(svb_db, monkeypatch):
    con = svb_db
    uid = _user(con, display="甲", open_id="ou_a")
    _user(con, display="Mesh幽灵账号", team="编辑部", open_id="")  # 无 open_id，不应进通讯录名单
    presets.create_preset(
        con,
        title="默认",
        question_template="默认题",
        scope="company",
        channel=presets.CHANNEL_SV_NOTE,
    )
    con.commit()
    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.load_directory",
        _fake_directory(
            [
                {"name": "甲", "open_id": "ou_a", "department_ids": []},
                {"name": "仅通讯录乙", "open_id": "ou_dir_only", "department_ids": []},
            ]
        ),
    )
    out = sv_note_batches.list_people(con, page=1, page_size=10)
    assert out["total"] == 2
    assert out["page_size"] == 10
    assert out.get("audience_source") == "feishu_directory"
    assert "飞书通讯录" in (out.get("scope_label") or "")
    oids = {p.get("feishu_open_id") for p in out["people"]}
    assert oids == {"ou_a", "ou_dir_only"}
    hit = next(p for p in out["people"] if p["feishu_open_id"] == "ou_a")
    assert hit["id"] == uid
    assert hit["effective_label"] == "默认题"
    assert hit["has_mesh_user"] is True
    only_dir = next(p for p in out["people"] if p["feishu_open_id"] == "ou_dir_only")
    assert only_dir["id"] is None
    assert only_dir["has_mesh_user"] is False


def test_ensure_directory_user_then_personal(svb_db):
    con = svb_db
    u, created = sv_note_batches.ensure_mesh_user_from_directory(
        con, open_id="ou_new", display="新同学", team="编辑部"
    )
    assert created is True
    assert u["id"]
    assert u["feishu_open_id"] == "ou_new"
    u2, created2 = sv_note_batches.ensure_mesh_user_from_directory(
        con, open_id="ou_new", display="忽略"
    )
    assert created2 is False
    assert u2["id"] == u["id"]
    r = sv_note_batches.batch_assign_presets(
        con,
        people=[{"open_id": "ou_dir2", "display": "乙", "team": "研发"}],
        title="交叉",
        question_template="乙的题",
    )
    assert r["ok"]
    assert r["ensured"] == 1
    assert r["created"] == 1
    row = con.execute(
        "SELECT id FROM users WHERE feishu_open_id=?", ("ou_dir2",)
    ).fetchone()
    assert row
    rows, src = presets.resolve_sv_effective_presets(
        con, {"id": int(row["id"]), "team": "研发"}
    )
    assert src == "user"
    assert rows[0]["question_template"] == "乙的题"


def test_list_people_select_keys(svb_db, monkeypatch):
    con = svb_db
    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.load_directory",
        _fake_directory(
            [
                {"name": "甲", "open_id": "ou_a", "department_ids": []},
                {"name": "乙", "open_id": "ou_b", "department_ids": []},
            ]
        ),
    )
    keys = sv_note_batches.list_people_select_keys(con, q="")
    assert keys["total"] == 2
    assert set(keys["select_keys"]) == {"ou_a", "ou_b"}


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
    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.load_directory",
        _fake_directory([{"name": "丙", "open_id": "ou_c", "department_ids": []}]),
    )
    gen = sv_note_batches.generate_batch(
        con, open_ids=["ou_c"], require_review=True, created_by=1
    )
    assert gen["ok"]
    bid = gen["batch_id"]
    con.commit()
    drafts = sv_note_batches.list_drafts(con, bid, status="pending")
    assert drafts["total"] >= 1
    assert drafts["drafts"][0]["user_id"] == uid
    dec = sv_note_batches.decide_drafts(
        con, bid, action="approve", all_pending=True
    )
    assert dec["ok"]
    con.commit()
    approved = sv_note_batches.list_drafts(con, bid, status="approved")
    assert approved["total"] >= 1


def test_generate_company_uses_directory(svb_db, monkeypatch):
    con = svb_db
    presets.create_preset(
        con,
        title="默认",
        question_template="题",
        scope="company",
        channel=presets.CHANNEL_SV_NOTE,
    )
    _user(con, display="幽灵", team="编辑部", open_id="")  # 不应进批次
    con.commit()
    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.load_directory",
        _fake_directory(
            [
                {"name": "甲", "open_id": "ou_a", "department_ids": []},
                {"name": "乙", "open_id": "ou_b", "department_ids": []},
            ]
        ),
    )
    monkeypatch.setattr(
        "app.push_service._build_body_from_presets",
        lambda con, user, effective, *, answer_cache=None: (
            "▶︎ x",
            [int(effective[0]["id"])],
            "",
            {},
        ),
    )
    monkeypatch.setattr(
        "app.push_service.wrap_push_body",
        lambda display, body, con=None: body,
    )
    gen = sv_note_batches.generate_batch(con, require_review=True, created_by=1)
    assert gen["ok"]
    drafts = sv_note_batches.list_drafts(con, gen["batch_id"])
    assert drafts["total"] == 2
    oids = {d["feishu_open_id"] for d in drafts["drafts"]}
    assert oids == {"ou_a", "ou_b"}


def test_send_includes_pending_drafts(svb_db, monkeypatch):
    """勾选审核：草稿待发状态可直接发送，不必先点通过。"""
    con = svb_db
    presets.create_preset(
        con,
        title="默认",
        question_template="题",
        scope="company",
        channel=presets.CHANNEL_SV_NOTE,
    )
    con.commit()
    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.load_directory",
        _fake_directory([{"name": "甲", "open_id": "ou_a", "department_ids": []}]),
    )
    monkeypatch.setattr(
        "app.push_service._build_body_from_presets",
        lambda con, user, effective, *, answer_cache=None: (
            "▶︎ x",
            [int(effective[0]["id"])],
            "",
            {},
        ),
    )
    monkeypatch.setattr(
        "app.push_service.wrap_push_body",
        lambda display, body, con=None: body,
    )
    monkeypatch.setattr("app.push_service.formal_enabled", lambda: True)
    sent: list[dict] = []

    def fake_send(*, receive_id, receive_id_type, msg_type, content):
        sent.append({"receive_id": receive_id})
        return {"message_id": f"om_{receive_id}"}

    monkeypatch.setattr("app.agent.feishu_api.send_message", fake_send)
    gen = sv_note_batches.generate_batch(
        con, open_ids=["ou_a"], require_review=True, created_by=1
    )
    assert gen["ok"]
    pending = sv_note_batches.list_drafts(con, gen["batch_id"], status="pending")
    assert pending["total"] == 1
    out = sv_note_batches.send_approved(
        con, gen["batch_id"], operator_user_id=1, mode="formal"
    )
    assert out["ok"]
    assert out["n_sent"] == 1
    assert len(sent) == 1
    sent_rows = sv_note_batches.list_drafts(con, gen["batch_id"], status="sent")
    assert sent_rows["total"] == 1


def test_generate_without_review_auto_sends(svb_db, monkeypatch):
    """不勾审核：生成后自动通过并正式发送，不再多一步点发送。"""
    con = svb_db
    presets.create_preset(
        con,
        title="默认",
        question_template="题",
        scope="company",
        channel=presets.CHANNEL_SV_NOTE,
    )
    con.commit()
    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.load_directory",
        _fake_directory([{"name": "甲", "open_id": "ou_a", "department_ids": []}]),
    )
    monkeypatch.setattr(
        "app.push_service._build_body_from_presets",
        lambda con, user, effective, *, answer_cache=None: (
            "▶︎ x",
            [int(effective[0]["id"])],
            "",
            {},
        ),
    )
    monkeypatch.setattr(
        "app.push_service.wrap_push_body",
        lambda display, body, con=None: body,
    )
    monkeypatch.setattr("app.push_service.formal_enabled", lambda: True)
    sent: list[dict] = []

    def fake_send(*, receive_id, receive_id_type, msg_type, content):
        sent.append({"receive_id": receive_id, "msg_type": msg_type})
        return {"message_id": f"om_{receive_id}"}

    monkeypatch.setattr("app.agent.feishu_api.send_message", fake_send)
    gen = sv_note_batches.generate_batch(
        con, open_ids=["ou_a"], require_review=False, created_by=1
    )
    assert gen["ok"]
    assert gen.get("require_review") is False
    assert gen.get("auto_sent") is True
    assert gen.get("send", {}).get("n_sent") == 1
    assert len(sent) == 1
    assert sent[0]["receive_id"] == "ou_a"
    drafts = sv_note_batches.list_drafts(con, gen["batch_id"], status="sent")
    assert drafts["total"] == 1


def test_generate_without_review_blocks_when_formal_off(svb_db, monkeypatch):
    """免审直发仍受正式开闸约束；未开闸则草稿已通过但不发。"""
    con = svb_db
    presets.create_preset(
        con,
        title="默认",
        question_template="题",
        scope="company",
        channel=presets.CHANNEL_SV_NOTE,
    )
    con.commit()
    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.load_directory",
        _fake_directory([{"name": "甲", "open_id": "ou_a", "department_ids": []}]),
    )
    monkeypatch.setattr(
        "app.push_service._build_body_from_presets",
        lambda con, user, effective, *, answer_cache=None: (
            "▶︎ x",
            [int(effective[0]["id"])],
            "",
            {},
        ),
    )
    monkeypatch.setattr(
        "app.push_service.wrap_push_body",
        lambda display, body, con=None: body,
    )
    monkeypatch.setattr("app.push_service.formal_enabled", lambda: False)
    gen = sv_note_batches.generate_batch(
        con, open_ids=["ou_a"], require_review=False, created_by=1
    )
    assert gen["ok"]
    assert gen.get("auto_sent") is False
    assert "开闸" in str(gen.get("send", {}).get("error") or "")
    approved = sv_note_batches.list_drafts(con, gen["batch_id"], status="approved")
    assert approved["total"] == 1
