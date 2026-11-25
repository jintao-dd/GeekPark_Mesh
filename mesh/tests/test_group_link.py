"""群→CRM 联动候选：不发飞书。"""
from __future__ import annotations

import sqlite3

from app import group_link


def _con():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        """CREATE TABLE feishu_group_msg_log(
          id INTEGER PRIMARY KEY, chat_id TEXT, chat_name TEXT,
          speaker_open_id TEXT, speaker_name TEXT, speaker_type TEXT,
          text TEXT, thread_id TEXT, message_id TEXT, root_id TEXT
        )"""
    )
    con.execute(
        """CREATE TABLE crm_people(
          id INTEGER PRIMARY KEY, display_name TEXT, aliases TEXT, headline TEXT,
          sector TEXT, location TEXT, company_names TEXT,
          last_touched TEXT, interaction_count TEXT
        )"""
    )
    con.execute(
        """CREATE TABLE crm_companies(
          id INTEGER PRIMARY KEY, name TEXT, aliases TEXT, one_liner TEXT,
          sector TEXT, stage TEXT
        )"""
    )
    group_link.ensure_tables(con)
    return con


def _msg(con, text, *, mid=1, speaker="杜锦涛"):
    con.execute(
        """INSERT INTO feishu_group_msg_log(
             id, chat_id, chat_name, speaker_open_id, speaker_name, speaker_type, text
           ) VALUES (?,?,?,?,?,?,?)""",
        (mid, "oc_1", group_link.DEFAULT_CHAT, "ou_du", speaker, "user", text),
    )
    return dict(con.execute("SELECT * FROM feishu_group_msg_log WHERE id=?", (mid,)).fetchone())


def test_seek_shortlist_and_demand():
    con = _con()
    con.execute(
        "INSERT INTO crm_people(display_name, headline, sector, location, last_touched) "
        "VALUES (?,?,?,?,?)",
        ("Ada", "做 agent 基础设施", "Agentic AI", "硅谷", "2026-11-20"),
    )
    row = _msg(con, "想了解一下 Agentic AI 相关的创业者，有什么推荐的吗？")
    out = group_link.process_message(
        con,
        row,
        classify=lambda text, ctx: {
            "kind": "seek",
            "quote": "Agentic AI 相关的创业者",
            "conditions": ["Agentic AI", "创业者"],
            "context_note": "",
        },
    )
    assert out["status"] == "matched"
    assert out["n"] == 1
    demand = con.execute("SELECT conditions_json FROM group_link_demands").fetchone()
    assert "Agentic AI" in demand["conditions_json"]
    assert "创业者" not in demand["conditions_json"]


def test_vague_seek_does_not_match():
    con = _con()
    row = _msg(con, "有没有人")
    out = group_link.process_message(
        con,
        row,
        classify=lambda text, ctx: {
            "kind": "seek",
            "quote": "有没有人",
            "conditions": ["人"],
        },
    )
    assert out["status"] == "none"
    assert con.execute("SELECT COUNT(*) AS c FROM group_link_candidates").fetchone()["c"] == 0


def test_named_unique_and_ambiguous():
    con = _con()
    con.execute(
        "INSERT INTO crm_people(display_name, aliases, headline, sector) VALUES (?,?,?,?)",
        ("黄仁勋", "老黄", "英伟达 CEO", "芯片"),
    )
    row = _msg(con, "老黄那边最近怎么样")
    out = group_link.process_message(
        con,
        row,
        classify=lambda text, ctx: {
            "kind": "named",
            "quote": "老黄那边最近怎么样",
            "surface": "老黄",
        },
    )
    assert out["status"] == "matched"
    con.execute(
        "INSERT INTO crm_people(display_name, aliases, headline) VALUES (?,?,?)",
        ("黄仁勋二号", "老黄", "另一位"),
    )
    row2 = _msg(con, "再问一次老黄", mid=2)
    out2 = group_link.process_message(
        con,
        row2,
        classify=lambda text, ctx: {
            "kind": "named",
            "quote": "再问一次老黄",
            "surface": "老黄",
        },
    )
    assert out2["status"] == "held"


def test_quote_must_be_in_current_message():
    con = _con()
    row = _msg(con, "海外的，做硬件的")
    out = group_link.process_message(
        con,
        row,
        classify=lambda text, ctx: {
            "kind": "seek",
            "quote": "有没有人可以对接",
            "conditions": ["海外", "硬件"],
        },
    )
    assert out["status"] == "held"
    assert out["reason"] == "quote"


def test_context_is_passed_and_empty_skipped():
    con = _con()
    _msg(con, "有没有人可以对接", mid=1)
    row = _msg(con, "海外的，做硬件的", mid=2)
    seen = {}

    def _clf(text, ctx):
        seen["ctx"] = ctx
        seen["text"] = text
        return {"kind": "none"}

    group_link.process_message(con, row, classify=_clf)
    assert "有没有人可以对接" in seen["ctx"]
    assert seen["text"].startswith("海外")

    empty = _msg(con, "😂😂", mid=3)
    out = group_link.process_message(con, empty, classify=lambda *a: {"kind": "seek"})
    assert out["reason"] == "empty"


def test_other_chat_skipped():
    con = _con()
    con.execute(
        """INSERT INTO feishu_group_msg_log(
             id, chat_id, chat_name, speaker_open_id, speaker_name, speaker_type, text
           ) VALUES (1,'oc','别的群','ou','甲','user','老黄')"""
    )
    row = dict(con.execute("SELECT * FROM feishu_group_msg_log WHERE id=1").fetchone())
    out = group_link.process_message(
        con, row, classify=lambda *a: {"kind": "named", "quote": "老黄", "surface": "老黄"}
    )
    assert out["reason"] == "chat"
