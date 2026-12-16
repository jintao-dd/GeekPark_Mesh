"""个人使用偏好 — 默认关零影响；开启后读写/注入/反馈。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import usage_prefs as up


@pytest.fixture()
def mem_db():
    import sqlite3

    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    up.ensure_schema(con)
    yield con
    con.close()


def test_disabled_by_default(monkeypatch, mem_db):
    monkeypatch.delenv("MESH_USAGE_PREF", raising=False)
    assert up.enabled() is False
    assert up.get_pref(mem_db, feishu_open_id="ou_x") is None
    assert (
        up.observe_turn(
            mem_db,
            feishu_open_id="ou_x",
            teams=["编辑部"],
            entities=["面壁智能"],
        )
        is False
    )
    assert (
        up.apply_feedback(
            mem_db,
            feishu_open_id="ou_x",
            feedback="good",
            question="面壁智能最近怎么样",
        )
        is False
    )
    n = mem_db.execute("SELECT COUNT(*) c FROM user_usage_prefs").fetchone()["c"]
    assert n == 0
    ident = SimpleNamespace(
        feishu_open_id="ou_x",
        channel="feishu_dm",
        person={},
    )
    assert up.prompt_block_for(ident, con=mem_db) == ""


def test_enabled_observe_and_prompt(monkeypatch, mem_db):
    monkeypatch.setenv("MESH_USAGE_PREF", "1")
    assert up.enabled() is True
    ok = up.observe_turn(
        mem_db,
        feishu_open_id="ou_alice",
        mesh_user_id=42,
        teams=["编辑部", "商业化团队"],
        entities=["面壁智能", "智谱"],
        style_hint="用户偏好更短、少解释",
    )
    assert ok is True
    pref = up.get_pref(mem_db, feishu_open_id="ou_alice")
    assert pref is not None
    assert "编辑部" in pref.focus_teams
    assert "面壁智能" in pref.focus_entities
    assert pref.style == "short"
    ident = SimpleNamespace(
        feishu_open_id="ou_alice",
        channel="feishu_dm",
        person={},
    )
    block = up.prompt_block_for(ident, con=mem_db)
    assert "个人使用偏好" in block
    assert "非 ACL" in block or "非本轮事实" in block
    assert "编辑部" in block
    assert "面壁智能" in block


def test_push_channel_skips_personal_block(monkeypatch, mem_db):
    monkeypatch.setenv("MESH_USAGE_PREF", "1")
    up.observe_turn(
        mem_db,
        feishu_open_id="ou_bob",
        teams=["投资团队"],
        entities=["宇树"],
    )
    ident = SimpleNamespace(
        feishu_open_id="ou_bob",
        channel="push",
        person={},
    )
    assert up.prompt_block_for(ident, con=mem_db) == ""


def test_feedback_good_and_bad(monkeypatch, mem_db):
    monkeypatch.setenv("MESH_USAGE_PREF", "1")
    up.apply_feedback(
        mem_db,
        feishu_open_id="ou_carol",
        feedback="good",
        question="英文站最近发了什么",
        teams=["英文站"],
    )
    pref = up.get_pref(mem_db, feishu_open_id="ou_carol")
    assert pref is not None
    assert "英文站" in pref.focus_teams or "英文站" in pref.boost_keywords or pref.focus_entities
    up.apply_feedback(
        mem_db,
        feishu_open_id="ou_carol",
        feedback="bad",
        question="乱答了一堆",
        note="堆砌名单",
    )
    pref2 = up.get_pref(mem_db, feishu_open_id="ou_carol")
    assert pref2 is not None
    assert pref2.neg_notes
    assert any("堆砌" in n or "乱答" in n for n in pref2.neg_notes)


def test_reset_pref(monkeypatch, mem_db):
    monkeypatch.setenv("MESH_USAGE_PREF", "1")
    up.observe_turn(
        mem_db, feishu_open_id="ou_dave", teams=["社群"], entities=["Founder"]
    )
    assert up.get_pref(mem_db, feishu_open_id="ou_dave") is not None
    assert up.reset_pref(mem_db, feishu_open_id="ou_dave") is True
    # 行已删；get 在开关开时返回 None
    assert up.get_pref(mem_db, feishu_open_id="ou_dave") is None


def test_set_feedback_noop_when_disabled(monkeypatch, mem_db):
    """qa_log.set_feedback 在开关关时不得写 prefs。"""
    monkeypatch.delenv("MESH_USAGE_PREF", raising=False)
    from app import qa_log

    qa_log.ensure_schema(mem_db)
    mem_db.execute(
        "INSERT INTO agent_qa_log(question, answer_text, feishu_open_id, channel) "
        "VALUES(?,?,?,?)",
        ("面壁怎么样", "答", "ou_eve", "feishu_dm"),
    )
    tid = mem_db.execute("SELECT id FROM agent_qa_log LIMIT 1").fetchone()["id"]
    assert qa_log.set_feedback(mem_db, tid, feedback="good", note="ok", by="t") is True
    n = mem_db.execute("SELECT COUNT(*) c FROM user_usage_prefs").fetchone()["c"]
    assert n == 0


def test_set_feedback_writes_when_enabled(monkeypatch, mem_db):
    monkeypatch.setenv("MESH_USAGE_PREF", "1")
    from app import qa_log

    qa_log.ensure_schema(mem_db)
    mem_db.execute(
        "INSERT INTO agent_qa_log(question, answer_text, feishu_open_id, channel) "
        "VALUES(?,?,?,?)",
        ("智谱相关有吗", "有", "ou_frank", "feishu_dm"),
    )
    tid = mem_db.execute("SELECT id FROM agent_qa_log LIMIT 1").fetchone()["id"]
    assert qa_log.set_feedback(mem_db, tid, feedback="good", by="t") is True
    pref = up.get_pref(mem_db, feishu_open_id="ou_frank")
    assert pref is not None
    assert not pref.is_empty()
