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
