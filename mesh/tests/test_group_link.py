"""群→CRM 联动：判定单测不发飞书。"""
from __future__ import annotations

import sqlite3

import pytest

from app import group_link


@pytest.fixture(autouse=True)
def _no_live_llm(monkeypatch):
    monkeypatch.setattr(group_link, "_expand_languages", lambda conds, labels=None: {})
    monkeypatch.setattr(group_link, "_direction_conditions", lambda text: [])
    monkeypatch.setattr(group_link, "_keep_same_direction", lambda conds, extra: extra)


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


def test_echo_text_skips_chat_and_vague():
    assert group_link.render_echo({"kind": "none", "status": "none"}, []) == ""
    vague = group_link.render_echo(
        {
            "kind": "seek",
            "status": "none",
            "reason": "没有可检索的方向",
            "quote": "这样的人还有吗？",
        },
        [],
    )
    assert vague == ""


def test_echo_named_and_seek_zero():
    named = group_link.render_echo(
        {
            "kind": "named",
            "status": "matched",
            "surface": "Ted Xiao",
            "quote": "有没有人认识 Ted Xiao？",
        },
        [{"crm_name": "Ted Xiao", "fact": "Ted Xiao，也叫 tedxiao。Prometheus 的 Founding Member。还没有沟通记录。"}],
    )
    assert named.startswith("Ted Xiao")
    assert "群联动" not in named
    assert "对上了 CRM" not in named
    assert "还没有沟通记录" in named
    assert named.endswith("测试记录")
    assert "没有私聊" not in named
    assert "14 天" not in named
    empty = group_link.render_echo(
        {
            "kind": "seek",
            "status": "none",
            "reason": "CRM 没有符合条件的人",
            "quote": "有没有海外做硬件的人",
            "conditions_json": '["海外", "硬件"]',
        },
        [],
    )
    assert "现在没有同时符合的人" in empty
    assert empty.endswith("测试记录")
    assert "14 天" not in empty


def test_seek_drops_conditions_not_in_message():
    con = _con()
    row = _msg(con, "有人能对接上吗")
    out = group_link.process_message(
        con,
        row,
        classify=lambda *a: {
            "kind": "seek",
            "quote": "有人能对接上吗",
            "conditions": ["机器人"],
        },
    )
    assert out["status"] == "none"
    assert out["reason"] == "没有可检索的方向" if "reason" in out else True
    saved = con.execute("SELECT reason FROM group_link_judgments").fetchone()
    assert saved["reason"] == "没有可检索的方向"


def test_continue_intro_stays_on_last_person():
    con = _con()
    con.execute(
        "INSERT INTO crm_people(display_name, aliases, headline, company_names) VALUES (?,?,?,?)",
        ("Ted Xiao", "tedxiao", "Founding Member of Technical Staff", "Prometheus"),
    )
    first = _msg(con, "有没有人认识 Ted Xiao？", mid=1)
    group_link.process_message(
        con,
        first,
        classify=lambda *a: {"kind": "named", "quote": "Ted Xiao", "surface": "Ted Xiao"},
    )
    second = _msg(con, "有人能对接上吗", mid=2)
    out = group_link.process_message(
        con,
        second,
        classify=lambda *a: {
            "kind": "continue",
            "quote": "有人能对接上吗",
            "continue_as": "intro",
            "conditions": ["机器人"],
        },
    )
    assert out["kind"] == "continue"
    assert out["reason"] == "intro"
    saved = con.execute(
        "SELECT surface, reason FROM group_link_judgments WHERE log_id=2"
    ).fetchone()
    assert saved["surface"] == "Ted Xiao"
    text = group_link.render_echo(
        {"kind": "continue", "status": "matched", "reason": "intro", "surface": "Ted Xiao"},
        [{"crm_name": "Ted Xiao"}],
    )
    assert "不是再找一批人" in text
    assert text.endswith("测试记录")


def test_named_brief_and_repeat():
    con = _con()
    con.execute(
        "INSERT INTO crm_companies(name, sector, stage, one_liner) VALUES (?,?,?,?)",
        ("Prometheus", "机器人", "种子", "做机器人基础模型"),
    )
    con.execute(
        "INSERT INTO crm_people(display_name, aliases, headline, company_names, location) VALUES (?,?,?,?,?)",
        ("Ted Xiao", "tedxiao", "Founding Member", "Prometheus", "United States"),
    )
    first = _msg(con, "有没有人认识 Ted Xiao？", mid=1)
    out = group_link.process_message(
        con,
        first,
        classify=lambda *a: {"kind": "named", "quote": "Ted Xiao", "surface": "Ted Xiao"},
    )
    assert out["status"] == "matched"
    fact = con.execute("SELECT fact FROM group_link_candidates WHERE log_id=1").fetchone()["fact"]
    assert "也叫 tedxiao" in fact
    assert "做机器人基础模型" in fact
    assert "还没有沟通记录" in fact
    assert "United States" in fact
    second = _msg(con, "再问一次 Ted Xiao", mid=2)
    again = group_link.process_message(
        con,
        second,
        classify=lambda *a: {"kind": "named", "quote": "Ted Xiao", "surface": "Ted Xiao"},
    )
    assert again["reason"] == "repeat"
    text = group_link.render_echo(
        {"kind": "named", "status": "matched", "reason": "repeat", "surface": "Ted Xiao"},
        [{"crm_name": "Ted Xiao", "why": "repeat"}],
    )
    assert "还是 Ted Xiao" in text


def test_two_surfaces():
    con = _con()
    con.execute(
        "INSERT INTO crm_people(display_name, headline, company_names) VALUES (?,?,?)",
        ("Ted Xiao", "工程师", "Prometheus"),
    )
    con.execute(
        "INSERT INTO crm_companies(name, sector, one_liner) VALUES (?,?,?)",
        ("Hark", "硬件", "做硬件"),
    )
    row = _msg(con, "Ted Xiao 和 Hark 都怎么样")
    out = group_link.process_message(
        con,
        row,
        classify=lambda *a: {
            "kind": "named",
            "quote": "Ted Xiao 和 Hark",
            "surfaces": ["Ted Xiao", "Hark"],
        },
    )
    assert out["status"] == "matched"
    assert out["n"] == 2


def test_named_match_ignores_case():
    con = _con()
    con.execute(
        "INSERT INTO crm_companies(name, one_liner) VALUES (?,?)",
        ("Minimax", "做基模"),
    )
    row = _msg(con, "MiniMax 近期是不是有模型？")
    out = group_link.process_message(
        con,
        row,
        classify=lambda *a: {"kind": "named", "quote": "MiniMax", "surface": "MiniMax"},
    )
    assert out["status"] == "matched"
    name = con.execute("SELECT crm_name FROM group_link_candidates").fetchone()["crm_name"]
    assert name == "Minimax"


def test_named_keeps_archive_without_details():
    con = _con()
    con.execute(
        "INSERT INTO crm_companies(name, one_liner, sector, stage) VALUES (?,?,?,?)",
        ("Minimax", "", "", ""),
    )
    con.execute(
        "INSERT INTO crm_companies(name, one_liner) VALUES (?,?)",
        ("某基金 (Early MiniMax & Kimi)", "投早期"),
    )
    con.execute(
        "INSERT INTO crm_people(display_name) VALUES (?)",
        ("空档案的人",),
    )
    company = _msg(con, "MiniMax 近期是不是有模型？", mid=1)
    out = group_link.process_message(
        con,
        company,
        classify=lambda *a: {"kind": "named", "quote": "MiniMax", "surface": "MiniMax"},
    )
    assert out["status"] == "matched"
    fact = con.execute(
        "SELECT crm_name, fact FROM group_link_candidates WHERE log_id=1"
    ).fetchone()
    assert fact["crm_name"] == "Minimax"
    assert "还没有赛道、阶段或介绍" in fact["fact"]

    person = _msg(con, "空档案的人是谁", mid=2)
    named = group_link.process_message(
        con,
        person,
        classify=lambda *a: {"kind": "named", "quote": "空档案的人", "surface": "空档案的人"},
    )
    assert named["status"] == "matched"
    person_fact = con.execute(
        "SELECT fact FROM group_link_candidates WHERE log_id=2"
    ).fetchone()["fact"]
    assert "还没有沟通记录" in person_fact


def test_chinese_direction_matches_english_sector(monkeypatch):
    monkeypatch.setattr(
        group_link,
        "_expand_languages",
        lambda conds, labels=None: {"软件": ["software", "notaword"]} if "软件" in conds else {},
    )
    con = _con()
    con.execute(
        "INSERT INTO crm_people(display_name, headline, sector) VALUES (?,?,?)",
        ("Ada", "builds devtools", "Software"),
    )
    row = _msg(con, "可以多接触一下软件相关的")
    out = group_link.process_message(
        con,
        row,
        classify=lambda *a: {
            "kind": "seek",
            "quote": "可以多接触一下软件相关的",
            "conditions": ["软件相关的"],
        },
    )
    assert out["status"] == "matched"
    name = con.execute("SELECT crm_name FROM group_link_candidates").fetchone()["crm_name"]
    assert name == "Ada"


def test_new_direction_is_not_tied_to_previous_person(monkeypatch):
    monkeypatch.setattr(
        group_link,
        "_direction_conditions",
        lambda text: ["AI领域"] if "AI领域" in text else [],
    )
    monkeypatch.setattr(
        group_link,
        "_expand_languages",
        lambda conds, labels=None: {"AI": ["AI"]} if "AI" in conds else {},
    )
    con = _con()
    con.execute(
        "INSERT INTO crm_people(display_name, headline) VALUES (?,?)",
        ("Zhiqiang Xie", "Research Scientist at Meta"),
    )
    con.execute(
        "INSERT INTO crm_people(display_name, headline, sector) VALUES (?,?,?)",
        ("Ada", "works on models", "AI"),
    )
    named = _msg(con, "Zhiqiang Xie", mid=1)
    group_link.process_message(
        con,
        named,
        classify=lambda *a: {"kind": "named", "quote": "Zhiqiang Xie", "surface": "Zhiqiang Xie"},
    )
    follow = _msg(con, "AI领域的也行", mid=2)
    out = group_link.process_message(
        con,
        follow,
        classify=lambda *a: {
            "kind": "continue",
            "quote": "AI领域的也行",
            "continue_as": "similar",
            "conditions": [],
        },
    )
    assert out["kind"] == "seek"
    assert out["status"] == "matched"
    saved = con.execute(
        "SELECT kind, reason FROM group_link_judgments WHERE log_id=2"
    ).fetchone()
    assert saved["kind"] == "seek"
    assert saved["reason"] != "档案里没有能找同类的方向"
    names = [r["crm_name"] for r in con.execute(
        "SELECT crm_name FROM group_link_candidates WHERE log_id=2"
    )]
    assert names == ["Ada"]


def test_short_english_does_not_match_inside_a_word(monkeypatch):
    monkeypatch.setattr(
        group_link,
        "_expand_languages",
        lambda conds, labels=None: {"AI": ["AI"]} if "AI" in conds else {},
    )
    con = _con()
    con.execute(
        "INSERT INTO crm_people(display_name, headline, sector) VALUES (?,?,?)",
        ("Ada", "works on models", "AI"),
    )
    con.execute(
        "INSERT INTO crm_people(display_name, headline, last_touched) VALUES (?,?,?)",
        ("Bea", "available for a campaign", "2026-11-20"),
    )
    row = _msg(con, "AI领域的也行")
    out = group_link.process_message(
        con,
        row,
        classify=lambda *a: {
            "kind": "seek",
            "quote": "AI领域的也行",
            "conditions": ["AI领域"],
        },
    )
    assert out["status"] == "matched"
    names = [r["crm_name"] for r in con.execute("SELECT crm_name FROM group_link_candidates")]
    assert names == ["Ada"]


def test_language_list_is_not_truncated(monkeypatch):
    seen = {}

    def expand(conds, labels=None):
        seen["labels"] = list(labels or [])
        return {"海外": ["Silicon Valley"]} if "海外" in conds else {}

    monkeypatch.setattr(group_link, "_expand_languages", expand)
    con = _con()
    for i in range(401):
        con.execute(
            "INSERT INTO crm_people(display_name, sector) VALUES (?,?)",
            (f"P{i}", f"Sector{i:04d}"),
        )
    con.execute(
        "INSERT INTO crm_people(display_name, location) VALUES (?,?)",
        ("Cara", "Silicon Valley"),
    )
    row = _msg(con, "想找海外的人")
    out = group_link.process_message(
        con,
        row,
        classify=lambda *a: {
            "kind": "seek",
            "quote": "想找海外的人",
            "conditions": ["海外"],
        },
    )
    assert "Sector0400" in seen["labels"]
    assert "Silicon Valley" in seen["labels"]
    assert len(seen["labels"]) > 400
    assert out["status"] == "matched"
    name = con.execute("SELECT crm_name FROM group_link_candidates").fetchone()["crm_name"]
    assert name == "Cara"


def test_similar_uses_company_written_in_headline():
    con = _con()
    con.execute(
        "INSERT INTO crm_companies(name, sector) VALUES (?,?)",
        ("Meta", "AI"),
    )
    con.execute(
        "INSERT INTO crm_people(display_name, headline) VALUES (?,?)",
        ("Zhiqiang Xie", "Research Scientist at Meta"),
    )
    con.execute(
        "INSERT INTO crm_people(display_name, company_names) VALUES (?,?)",
        ("Ada", "Meta"),
    )
    first = _msg(con, "Zhiqiang Xie", mid=1)
    group_link.process_message(
        con,
        first,
        classify=lambda *a: {"kind": "named", "quote": "Zhiqiang Xie", "surface": "Zhiqiang Xie"},
    )
    follow = _msg(con, "这样的人还有吗", mid=2)
    out = group_link.process_message(
        con,
        follow,
        classify=lambda *a: {
            "kind": "continue",
            "quote": "这样的人还有吗",
            "continue_as": "similar",
        },
    )
    assert out["status"] == "matched"
    names = [r["crm_name"] for r in con.execute(
        "SELECT crm_name FROM group_link_candidates WHERE log_id=2"
    )]
    assert "Ada" in names
    assert "Zhiqiang Xie" not in names


def test_named_includes_people_mentioned_in_headline():
    con = _con()
    con.execute(
        "INSERT INTO crm_companies(name) VALUES (?)",
        ("Minimax",),
    )
    con.execute(
        "INSERT INTO crm_people(display_name, headline, company_names) VALUES (?,?,?)",
        ("Chen Ling", "Tech at MiniMax", "Other"),
    )
    row = _msg(con, "MiniMax 近期是不是有模型")
    out = group_link.process_message(
        con,
        row,
        classify=lambda *a: {"kind": "named", "quote": "MiniMax", "surface": "MiniMax"},
    )
    assert out["status"] == "matched"
    fact = con.execute("SELECT fact FROM group_link_candidates").fetchone()["fact"]
    assert "Chen Ling" in fact


def test_mentions_listed_when_no_company_row():
    con = _con()
    con.execute(
        "INSERT INTO crm_people(display_name, headline) VALUES (?,?)",
        ("Chen Ling", "Tech at MiniMax"),
    )
    con.execute(
        "INSERT INTO crm_people(display_name, headline) VALUES (?,?)",
        ("Flora Fan", "Partnerships at MiniMax"),
    )
    row = _msg(con, "MiniMax 近期是不是有模型")
    out = group_link.process_message(
        con,
        row,
        classify=lambda *a: {"kind": "named", "quote": "MiniMax", "surface": "MiniMax"},
    )
    assert out["status"] == "matched"
    assert out["n"] == 2


def test_wrong_english_label_is_dropped(monkeypatch):
    def keep(conds, extra):
        return {key: [item for item in vals if str(item).lower() != "meta"] for key, vals in extra.items()}

    monkeypatch.setattr(group_link, "_keep_same_direction", keep)
    monkeypatch.setattr(
        group_link,
        "_expand_languages",
        lambda conds, labels=None: {"软件": ["software", "Meta"]} if "软件" in conds else {},
    )
    con = _con()
    con.execute(
        "INSERT INTO crm_people(display_name, sector) VALUES (?,?)",
        ("Ada", "Software"),
    )
    con.execute(
        "INSERT INTO crm_people(display_name, sector) VALUES (?,?)",
        ("Bea", "Meta"),
    )
    row = _msg(con, "可以多接触一下软件相关的")
    out = group_link.process_message(
        con,
        row,
        classify=lambda *a: {
            "kind": "seek",
            "quote": "可以多接触一下软件相关的",
            "conditions": ["软件相关的"],
        },
    )
    names = [r["crm_name"] for r in con.execute("SELECT crm_name FROM group_link_candidates")]
    assert out["status"] == "matched"
    assert names == ["Ada"]


def test_seek_includes_company():
    con = _con()
    con.execute(
        "INSERT INTO crm_companies(name, sector, one_liner) VALUES (?,?,?)",
        ("Acme", "Software", "做开发工具"),
    )
    row = _msg(con, "可以多接触一下软件相关的")

    def expand(conds, labels=None):
        return {"软件": ["Software"]} if "软件" in conds else {}

    group_link._expand_languages = expand
    try:
        out = group_link.process_message(
            con,
            row,
            classify=lambda *a: {
                "kind": "seek",
                "quote": "可以多接触一下软件相关的",
                "conditions": ["软件相关的"],
            },
        )
    finally:
        group_link._expand_languages = lambda conds, labels=None: {}
    assert out["status"] == "matched"
    hit = con.execute("SELECT crm_kind, crm_name FROM group_link_candidates").fetchone()
    assert hit["crm_kind"] == "company"
    assert hit["crm_name"] == "Acme"


def test_similar_seek_lists_the_next_people():
    con = _con()
    for i, day in enumerate(range(1, 7), start=1):
        con.execute(
            "INSERT INTO crm_people(display_name, sector, last_touched) VALUES (?,?,?)",
            (f"P{i}", "Software", f"2026-11-{day:02d}"),
        )
    con.execute(
        "INSERT INTO crm_people(display_name, sector) VALUES (?,?)",
        ("Quiet", "Other"),
    )

    def expand(conds, labels=None):
        return {"软件": ["Software"]} if "软件" in conds else {}

    group_link._expand_languages = expand
    try:
        first = _msg(con, "可以多接触一下软件相关的", mid=1)
        group_link.process_message(
            con,
            first,
            classify=lambda *a: {
                "kind": "seek",
                "quote": "可以多接触一下软件相关的",
                "conditions": ["软件相关的"],
            },
        )
        follow = _msg(con, "这样的人还有吗", mid=2)
        out = group_link.process_message(
            con,
            follow,
            classify=lambda *a: {
                "kind": "continue",
                "quote": "这样的人还有吗",
                "continue_as": "similar",
            },
        )
    finally:
        group_link._expand_languages = lambda conds, labels=None: {}
    assert out["reason"] == "more"
    names = [r["crm_name"] for r in con.execute(
        "SELECT crm_name FROM group_link_candidates WHERE log_id=2"
    )]
    assert names == ["P1"]


def test_old_topic_is_not_reused_after_other_messages():
    con = _con()
    con.execute(
        "INSERT INTO crm_people(display_name, headline) VALUES (?,?)",
        ("Zhiqiang Xie", "Research Scientist at Meta"),
    )
    first = _msg(con, "Zhiqiang Xie", mid=1)
    group_link.process_message(
        con,
        first,
        classify=lambda *a: {"kind": "named", "quote": "Zhiqiang Xie", "surface": "Zhiqiang Xie"},
    )
    for mid, text in ((2, "哈哈"), (3, "今天忙"), (4, "先这样")):
        _msg(con, text, mid=mid)
    follow = _msg(con, "这样的人还有吗", mid=5)
    out = group_link.process_message(
        con,
        follow,
        classify=lambda *a: {
            "kind": "continue",
            "quote": "这样的人还有吗",
            "continue_as": "similar",
        },
    )
    assert out["status"] == "none"
    saved = con.execute("SELECT reason FROM group_link_judgments WHERE log_id=5").fetchone()
    assert saved["reason"] == "没有上一条可接的对象"


def test_deliver_replies_once(monkeypatch):
    con = _con()
    con.execute(
        """INSERT INTO feishu_group_msg_log(
             id, chat_id, chat_name, speaker_open_id, speaker_name, speaker_type,
             text, message_id
           ) VALUES (1,'oc',?,'ou','杜','user',?,'om_ted')""",
        (group_link.DEFAULT_CHAT, "有没有人认识 Ted Xiao？"),
    )
    row = dict(con.execute("SELECT * FROM feishu_group_msg_log WHERE id=1").fetchone())
    group_link._save_judgment(
        con, row, kind="named", quote="有没有人认识 Ted Xiao？", surface="Ted Xiao",
        conditions=[], note="", status="matched", reason="",
    )
    group_link._save_candidates(
        con, row, "named",
        [{"crm_kind": "person", "crm_name": "Ted Xiao", "fact": "Prometheus", "why": "点名"}],
    )
    con.commit()
    monkeypatch.setattr(group_link, "echo_enabled", lambda: False)
    assert group_link.deliver_echo(con, 1)["reason"] == "echo_off"
    sent = []
    monkeypatch.setattr(group_link, "echo_enabled", lambda: True)
    monkeypatch.setattr(
        group_link, "_send_reply",
        lambda message_id, text, log_id: sent.append((message_id, text, log_id)),
    )
    first = group_link.deliver_echo(con, 1)
    second = group_link.deliver_echo(con, 1)
    assert first["status"] == "sent"
    assert sent[0][0] == "om_ted"
    assert "Prometheus" in sent[0][1]
    assert "对上了 CRM" not in sent[0][1]
    assert second["reason"] == "already"


def test_review_keeps_every_chat_and_does_not_send(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        """CREATE TABLE feishu_group_msg_log(
             id INTEGER PRIMARY KEY, chat_name TEXT, speaker_name TEXT,
             speaker_type TEXT, msg_type TEXT, text TEXT,
             msg_create_time TEXT, created_at TEXT
           )"""
    )
    rows = [
        (1, "甲群", "甲", "user", "text", "找做机器人的人", "", "2026-11-26 10:00:00"),
        (2, "甲群", "甲", "user", "text", "还有传感器的", "", "2026-11-26 10:01:00"),
        (3, "乙群", "乙", "user", "image", "", "", "2026-11-27 09:00:00"),
        (4, "丙群", "丙", "user", "text", "太早了", "", "2026-11-24 23:00:00"),
    ]
    con.executemany(
        """INSERT INTO feishu_group_msg_log(
             id, chat_name, speaker_name, speaker_type, msg_type, text,
             msg_create_time, created_at
           ) VALUES (?,?,?,?,?,?,?,?)""",
        rows,
    )
    group_link.ensure_tables(con)
    con.execute(
        """INSERT INTO group_link_judgments(
             log_id, chat_id, chat_name, speaker_open_id, speaker_name,
             kind, quote, surface, conditions_json, context_note,
             status, reason, created_at
           ) VALUES (1,'','甲群','','甲','seek','找做机器人的人','','[]','','matched','','2026-11-26 10:00:01')"""
    )
    sent = []
    monkeypatch.setattr(group_link, "_send_reply", lambda *a, **k: sent.append(a))
    snap = group_link.review_snapshot(
        con,
        now=datetime(2026, 11, 27, 14, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
    )
    assert snap["groups"] == 2
    assert snap["n"] == 3
    assert snap["people"] == 2
    names = [chat["name"] for chat in snap["chats"]]
    assert names == ["甲群", "乙群"]
    jia = snap["chats"][0]
    assert jia["runs"][0]["speaker"] == "甲"
    assert len(jia["runs"][0]["messages"]) == 2
    assert jia["runs"][0]["messages"][0]["mark"] == "找人"
    assert snap["chats"][1]["runs"][0]["messages"][0]["body"] == "图片"
    assert snap["chats"][1]["runs"][0]["messages"][0]["quiet"] is True
    assert sent == []
    assert snap["follows"] == []
    assert snap["item_hits"] == []


def _follow_con():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        """CREATE TABLE feishu_group_msg_log(
             id INTEGER PRIMARY KEY, message_id TEXT, chat_name TEXT, text TEXT
           )"""
    )
    con.execute(
        """CREATE TABLE crm_people(
             notion_id TEXT PRIMARY KEY, display_name TEXT, aliases TEXT, headline TEXT,
             sector TEXT, location TEXT, company_names TEXT,
             last_touched TEXT, interaction_count TEXT
           )"""
    )
    con.execute(
        """CREATE TABLE crm_companies(
             notion_id TEXT PRIMARY KEY, name TEXT, aliases TEXT,
             one_liner TEXT, sector TEXT, stage TEXT
           )"""
    )
    con.execute(
        """CREATE TABLE crm_interactions(
             notion_id TEXT PRIMARY KEY, people_names TEXT
           )"""
    )
    con.execute(
        """CREATE TABLE crm_field_changes(
             id INTEGER PRIMARY KEY, entity_kind TEXT, notion_id TEXT,
             record_name TEXT, field TEXT, old_value TEXT, new_value TEXT,
             change_type TEXT, source_edited_at TEXT, created_at TEXT
           )"""
    )
    con.execute(
        """CREATE TABLE item_facts(
             item_id INTEGER, issue_slug TEXT, primary_name TEXT, owner_team TEXT,
             text_snippet TEXT, entities_json TEXT
           )"""
    )
    group_link.ensure_tables(con)
    return con


def test_crm_change_replies_to_open_demand_and_records_item(monkeypatch):
    con = _follow_con()
    con.execute(
        "INSERT INTO feishu_group_msg_log(id, message_id, chat_name, text) VALUES (1,'om_1','同步','软件')"
    )
    con.execute(
        """INSERT INTO group_link_demands(
             log_id, chat_id, speaker_open_id, speaker_name,
             conditions_json, quote, expires_at, created_at
           ) VALUES (1,'oc','ou','杜','["软件相关的"]','软件相关的','2099-01-01 00:00:00','2026-11-27 10:00:00')"""
    )
    con.execute(
        """INSERT INTO crm_people(
             notion_id, display_name, aliases, headline, sector, location, company_names
           ) VALUES ('p1','Ada','','','软件','','')"""
    )
    con.execute(
        """INSERT INTO item_facts(item_id, issue_slug, primary_name, owner_team, text_snippet, entities_json)
           VALUES (9,'2026-11-25','Ada','编辑部','','[]')"""
    )
    con.execute(
        """INSERT INTO crm_field_changes(
             id, entity_kind, notion_id, record_name, field, old_value, new_value, change_type, created_at
           ) VALUES (5,'people','p1','Ada','sector','','软件','update','2026-11-27 12:00:00')"""
    )
    sent = []
    monkeypatch.setattr(group_link, "echo_enabled", lambda: True)

    def _reply(**kwargs):
        sent.append(kwargs)

    monkeypatch.setattr("app.agent.feishu_api.reply_message", _reply)
    first = group_link.follow_crm_changes(con, after_id=4)
    assert first["demands"] == 1
    assert first["items"] == 1
    assert first["sent"] == 1
    assert sent[0]["message_id"] == "om_1"
    assert "Ada" in sent[0]["content"]["text"]
    assert "测试记录" in sent[0]["content"]["text"]
    assert sent[0]["uuid"].startswith("glink-d-")
    item = con.execute("SELECT owner_team, crm_name FROM group_link_item_candidates").fetchone()
    assert item["owner_team"] == "编辑部"
    assert item["crm_name"] == "Ada"
    second = group_link.follow_crm_changes(con, after_id=4)
    assert second["demands"] == 0
    assert second["items"] == 0
    assert second["sent"] == 0
    assert len(sent) == 1


def test_follow_ignores_unrelated_change_expired_demand_and_short_name(monkeypatch):
    con = _follow_con()
    con.execute(
        """INSERT INTO group_link_demands(
             log_id, chat_id, speaker_open_id, speaker_name,
             conditions_json, quote, expires_at, created_at
           ) VALUES (1,'oc','ou','杜','["软件"]','软件','2020-01-01 00:00:00','2020-01-01 00:00:00')"""
    )
    con.execute(
        """INSERT INTO crm_people(
             notion_id, display_name, sector
           ) VALUES ('p1','Ada','软件'), ('p2','AI','models')"""
    )
    con.execute(
        """INSERT INTO item_facts(item_id, issue_slug, primary_name, owner_team, text_snippet, entities_json)
           VALUES (3,'s','Other','编辑部','available now','[]')"""
    )
    con.execute(
        """INSERT INTO crm_field_changes(
             id, entity_kind, notion_id, field, change_type, created_at
           ) VALUES
           (1,'people','p1','email','update','2026-11-27 12:00:00'),
           (2,'people','p2','display_name','update','2026-11-27 12:01:00')"""
    )
    monkeypatch.setattr(group_link, "echo_enabled", lambda: True)
    out = group_link.follow_crm_changes(con, after_id=0)
    assert out["demands"] == 0
    assert out["items"] == 0
    assert con.execute("SELECT COUNT(*) AS c FROM group_link_item_candidates").fetchone()["c"] == 0


def test_follow_holds_reply_when_echo_off(monkeypatch):
    con = _follow_con()
    con.execute(
        "INSERT INTO feishu_group_msg_log(id, message_id, chat_name, text) VALUES (1,'om_1','同步','软件')"
    )
    con.execute(
        """INSERT INTO group_link_demands(
             log_id, chat_id, speaker_open_id, speaker_name,
             conditions_json, quote, expires_at, created_at
           ) VALUES (1,'oc','ou','杜','["软件"]','软件','2099-01-01 00:00:00','2026-11-27 10:00:00')"""
    )
    con.execute(
        "INSERT INTO crm_people(notion_id, display_name, sector) VALUES ('p1','Ada','软件')"
    )
    con.execute(
        """INSERT INTO crm_field_changes(
             id, entity_kind, notion_id, field, change_type, created_at
           ) VALUES (1,'people','p1','sector','update','2026-11-27 12:00:00')"""
    )
    sent = []
    monkeypatch.setattr(group_link, "echo_enabled", lambda: False)
    monkeypatch.setattr("app.agent.feishu_api.reply_message", lambda **k: sent.append(k))
    out = group_link.follow_crm_changes(con, after_id=0)
    assert out["demands"] == 1
    assert out["sent"] == 0
    assert sent == []
    delivery = con.execute("SELECT delivery FROM group_link_demand_follows").fetchone()["delivery"]
    assert delivery == "held"


def test_publish_cross_records_name_and_company_demand_once(monkeypatch):
    con = _follow_con()
    con.execute("CREATE TABLE issues(id INTEGER PRIMARY KEY, slug TEXT)")
    con.execute(
        """CREATE TABLE items(
             id INTEGER PRIMARY KEY, issue_id INTEGER, text TEXT, raw_snippet TEXT,
             entities TEXT, owner_team TEXT, team TEXT, blocked INTEGER, merged_into INTEGER
           )"""
    )
    con.execute("INSERT INTO issues(id, slug) VALUES (7,'2026-11-25')")
    con.execute(
        """INSERT INTO items(id, issue_id, text, entities, owner_team, blocked)
           VALUES
           (1, 7, '这周见了 Ada Lee', '["Ada Lee"]', '硅谷', 0),
           (2, 7, '编辑部正在了解 AI 领域相关的公司', '[]', '编辑部', 0),
           (3, 7, '活动报道里提到了 AI 硬件', '[]', '编辑部', 0)"""
    )
    con.execute(
        """INSERT INTO crm_people(notion_id, display_name, sector)
           VALUES ('p1','Ada Lee','')"""
    )
    con.execute(
        """INSERT INTO crm_companies(notion_id, name, aliases, one_liner, sector, stage)
           VALUES ('c1','Nex','','','AI','')"""
    )
    sent = []
    monkeypatch.setattr("app.agent.feishu_api.reply_message", lambda **k: sent.append(k))

    def classify(text: str) -> list[str]:
        if "正在了解" in text:
            return ["AI"]
        return []

    first = group_link.cross_published_issue(con, 7, classify=classify)
    assert first["names"] == 1
    assert first["demands"] == 1
    assert first["companies"] == 1
    rows = con.execute(
        "SELECT crm_name, owner_team, delivery FROM group_link_item_candidates ORDER BY id"
    ).fetchall()
    assert [r["crm_name"] for r in rows] == ["Ada Lee", "Nex"]
    assert rows[0]["delivery"] == "held"
    assert rows[1]["owner_team"] == "编辑部"
    second = group_link.cross_published_issue(con, 7, classify=classify)
    assert second["names"] == 0
    assert second["companies"] == 0
    assert con.execute("SELECT COUNT(*) AS c FROM group_link_item_candidates").fetchone()["c"] == 2
    assert sent == []


def test_later_company_hits_item_demand_without_sending(monkeypatch):
    con = _follow_con()
    group_link.ensure_tables(con)
    con.execute(
        """INSERT INTO group_link_item_demands(
             item_id, issue_id, issue_slug, owner_team, conditions_json, quote, created_at
           ) VALUES (2, 7, '2026-11-25', '编辑部', '["AI"]', '正在了解 AI', '2026-11-27 12:00:00')"""
    )
    con.execute(
        """INSERT INTO crm_companies(notion_id, name, aliases, one_liner, sector, stage)
           VALUES ('c2','Beta','','','AI','')"""
    )
    con.execute(
        """INSERT INTO crm_field_changes(
             id, entity_kind, notion_id, field, change_type, created_at
           ) VALUES (1,'companies','c2','sector','update','2026-11-27 13:00:00')"""
    )
    sent = []
    monkeypatch.setattr(group_link, "echo_enabled", lambda: True)
    monkeypatch.setattr("app.agent.feishu_api.reply_message", lambda **k: sent.append(k))
    out = group_link.follow_crm_changes(con, after_id=0)
    assert out["items"] == 1
    assert out["sent"] == 0
    assert sent == []
    row = con.execute(
        "SELECT crm_name, owner_team, delivery FROM group_link_item_candidates"
    ).fetchone()
    assert row["crm_name"] == "Beta"
    assert row["owner_team"] == "编辑部"
    assert row["delivery"] == "held"
    again = group_link.follow_crm_changes(con, after_id=0)
    assert again["items"] == 0
