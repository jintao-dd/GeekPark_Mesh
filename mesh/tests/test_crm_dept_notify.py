"""各部门材料 × CRM 对照 / 通知（Preview 后）。"""
from __future__ import annotations

import datetime
import sqlite3

import pytest

from app import crm_dept_notify as mod


@pytest.fixture(autouse=True)
def _no_live_direction_llm(monkeypatch):
    monkeypatch.setenv("MESH_CRM_DEPT_DIRECTION_LLM", "0")
    monkeypatch.setenv("MESH_CRM_DEPT_COPY_LLM", "0")
    monkeypatch.setenv("MESH_CRM_DEPT_CARD", "0")
    monkeypatch.setenv("MESH_CRM_DEPT_DOC_POLISH", "0")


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
        """CREATE TABLE crm_takes(
             id INTEGER PRIMARY KEY,
             notion_id TEXT UNIQUE,
             name TEXT,
             person_names TEXT,
             verdict TEXT,
             scenario TEXT,
             last_reviewed TEXT,
             is_prospect TEXT,
             last_edited_time TEXT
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
           (3,1,'硅谷 BD 团队','["韩乾源"]','韩乾源','见了韩乾源','weekly','行程',0),
           (4,1,'硅谷 BD 团队','["韩乾源"]','韩乾源','CRM 回声','crm','硅谷 BD 团队创业者数据库',0)
        """
    )
    out = mod.compare_issue_items(con, 1)
    assert out["hit_count"] == 2
    assert out["team_count"] == 2
    assert "编辑部" in out["teams"]
    assert "商业化" in out["teams"]
    assert out["teams"]["编辑部"]["hits"][0]["crm_kind"] == "person"
    assert out["teams"]["商业化"]["hits"][0]["crm_name"] == "破壳创智"
    assert "硅谷 BD 团队" not in out["teams"]


def test_notify_goes_to_test_open_id(monkeypatch):
    con = _con()
    con.execute(
        """INSERT INTO crm_takes(notion_id, name, person_names, verdict, scenario, last_reviewed, is_prospect, last_edited_time)
           VALUES ('t-han','韩乾源','韩乾源','值得继续跟，适合做采访','约下次','2026-11-02','否','2026-11-02')"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'编辑部','["韩乾源"]','见了韩乾源，想约稿','weekly',0)"""
    )
    compare = mod.compare_issue_items(con, 1)
    text = mod.render_notify_text(compare, slug="2026-12-03", period_label="12.03")
    assert "编辑部" in text and "韩乾源" in text and "海外联动" in text

    captured = []

    def _cap_card(**kw):
        captured.append(kw)
        return {"ok": True}

    monkeypatch.setenv("MESH_CRM_DEPT_SYNC_LLM", "0")
    monkeypatch.setattr(mod, "send_feishu_card", _cap_card)
    monkeypatch.setattr(mod, "send_feishu_card_to_chat", _cap_card)
    monkeypatch.setattr(mod, "notify_open_ids", lambda: ["ou_test_me"])
    monkeypatch.setattr(mod, "notify_chat_ids", lambda: ["oc_test_group"])
    res = mod.notify_compare(compare, slug="2026-12-03", period_label="12.03", con=con)
    assert res["status"] == "sent"
    assert any(x.get("open_id") == "ou_test_me" for x in captured)
    assert any(x.get("chat_id") == "oc_test_group" for x in captured)
    blob = str(captured)
    assert "韩乾源" in blob
    assert "通过并发送" in blob
    draft = mod.load_review(con, "2026-12-03", "编辑部")
    assert draft.get("status") == "draft" and "韩乾源" in (draft.get("body") or "")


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


def test_five_layers_direction_overseas_gap_and_sync():
    con = _con()
    con.execute(
        """INSERT INTO crm_takes(notion_id, name, person_names, verdict, scenario, last_reviewed, is_prospect, last_edited_time)
           VALUES ('t1','韩乾源','韩乾源','值得继续跟','具身智能','2026-12-02','是','2026-12-02T00:00:00Z')"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES
           (1,1,'编辑部','["韩乾源","未见公司"]','编辑部见了韩乾源，也提到未见公司','weekly',0),
           (2,1,'商业化','[]','商业化想了解具身智能方向的公司','weekly',0)
        """
    )

    def _watch(text):
        if "想了解" in (text or "") and "具身智能" in (text or ""):
            return {"watch": True, "conditions": ["具身智能"], "llm": "ok"}
        return {"watch": False, "conditions": [], "llm": "ok"}

    out = mod.compare_issue_items(con, 1, classify_watch=_watch, now=datetime.datetime(2026, 12, 3))
    edit = out["teams"]["编辑部"]
    assert edit["mentioned"][0]["crm_name"] == "韩乾源"
    assert "值得继续跟" in (edit["mentioned"][0].get("overseas") or "")
    assert any(g["name"] == "未见公司" for g in edit["missing"])
    assert not any(s.get("crm_name") == "韩乾源" for s in edit["sync"])
    biz = out["teams"]["商业化"]
    assert biz["directions"]
    assert biz["directions"][0]["sector"] == "具身智能"
    assert any(s["crm_name"] == "破壳创智" for s in biz["directions"][0]["subjects"])
    assert any("韩乾源" in str(s.get("crm_name")) for s in biz["sync"])
    text = mod.render_notify_text(out, slug="2026-12-03", period_label="12.03")
    assert "韩乾源" in text and "给编辑部" in text and "给思琪" in text and "值得继续跟" in text
    assert "编辑部见了韩乾源" in text
    assert "人 ·" not in text
    assert "行业 · " not in text and "还没有档案" not in text and "海外也在看" not in text
    assert "商业化" not in text


def test_llm_watch_false_suppresses_direction():
    con = _con()
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'商业化','[]','报道里出现具身智能，但不是在找','weekly',0)"""
    )

    def _no(text):
        return {"watch": False, "conditions": [], "llm": "ok"}

    out = mod.compare_issue_items(con, 1, classify_watch=_no)
    assert out["teams"]["商业化"]["directions"][0]["sector"] == "具身智能"


def test_real_items_schema_without_primary_name():
    """线上 items 没有 primary_name。查这个列会让整段对照被吞掉。"""
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        """CREATE TABLE items(
             id INTEGER PRIMARY KEY, issue_id INTEGER, owner_team TEXT,
             entities TEXT, text TEXT, channel TEXT, source_label TEXT,
             blocked INTEGER, merged_into INTEGER
           )"""
    )
    con.execute(
        """CREATE TABLE crm_people(
             notion_id TEXT, display_name TEXT, aliases TEXT, headline TEXT,
             sector TEXT, location TEXT, company_names TEXT, last_touched TEXT
           )"""
    )
    con.execute(
        """CREATE TABLE crm_companies(
             notion_id TEXT, name TEXT, aliases TEXT, one_liner TEXT, sector TEXT, stage TEXT
           )"""
    )
    con.execute(
        "INSERT INTO crm_people(notion_id, display_name, sector) VALUES ('p1','韩乾源','AI')"
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'编辑部','["韩乾源"]','见了韩乾源','weekly',0)"""
    )
    out = mod.compare_issue_items(con, 1)
    assert out["hit_count"] == 1
    assert out["teams"]["编辑部"]["mentioned"][0]["crm_name"] == "韩乾源"


def test_false_friends_do_not_link():
    con = _con()
    con.execute(
        """INSERT INTO crm_people(notion_id, display_name, sector)
           VALUES ('p2','Ada','Agent')"""
    )
    con.execute(
        """INSERT INTO crm_takes(notion_id, name, person_names, verdict, scenario, last_reviewed)
           VALUES ('t2','别人','别人','农场合作 farm','别的赛道','2026-12-02')"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES
           (1,1,'编辑部','["Ada","阿里巴巴","没写进正文"]','这篇在谈 adapter 和阿里巴巴','weekly',0),
           (2,1,'商业化','[]','只是提到智能这两个字','weekly',0)
        """
    )
    out = mod.compare_issue_items(con, 1, now=datetime.datetime(2026, 12, 3))
    edit = out["teams"].get("编辑部") or {"mentioned": [], "missing": []}
    names = [h["crm_name"] for h in edit["mentioned"]]
    assert "Ada" not in names
    assert "破壳创智" not in names
    assert not any(g["name"] == "没写进正文" for g in edit["missing"])
    biz = out["teams"].get("商业化") or {"directions": []}
    sectors = [d["sector"] for d in biz["directions"]]
    assert "具身智能" not in sectors
    assert "智能" not in sectors


def test_short_sector_word_does_not_auto_match():
    con = _con()
    con.execute("UPDATE crm_companies SET sector='消费/出海' WHERE notion_id='c1'")
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'商业化','[]','我们在谈消费','weekly',0)"""
    )
    out = mod.compare_issue_items(
        con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"}
    )
    assert "商业化" not in out["teams"] or not out["teams"]["商业化"].get("directions")


def test_our_side_without_second_dot_and_merged():
    con = _con()
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, source_label, blocked) VALUES
           (1,1,'编辑部','["连冉","韩乾源"]','见了韩乾源','weekly','编辑部沟通记录 · 连冉',0),
           (2,1,'编辑部','["张勇毅","韩乾源"]','又见了韩乾源','weekly','编辑部沟通记录 · 张勇毅',0)"""
    )
    out = mod.compare_issue_items(
        con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"}
    )
    hit = out["teams"]["编辑部"]["mentioned"][0]
    assert hit["crm_name"] == "韩乾源"
    assert hit["our_side"] == ["连冉", "张勇毅"]
    assert all(g["name"] not in ("连冉", "张勇毅") for g in out["teams"]["编辑部"]["missing"])


def test_our_side_does_not_spread_to_another_company():
    con = _con()
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, source_label, blocked) VALUES
           (1,1,'编辑部','["连冉","韩乾源","破壳创智"]','见了韩乾源和破壳创智','weekly','编辑部沟通记录 · 连冉',0),
           (2,1,'编辑部','["张勇毅","韩乾源"]','又见了韩乾源','weekly','编辑部沟通记录 · 张勇毅',0)"""
    )
    out = mod.compare_issue_items(
        con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"}
    )
    by_name = {h["crm_name"]: h["our_side"] for h in out["teams"]["编辑部"]["mentioned"]}
    assert by_name["韩乾源"] == ["连冉", "张勇毅"]
    assert by_name["破壳创智"] == ["连冉"]


def test_sector_tag_in_text_matches_without_model():
    con = _con()
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'商业化','[]','报道里写了具身智能','weekly',0)"""
    )
    out = mod.compare_issue_items(con, 1)
    assert out["teams"]["商业化"]["directions"][0]["sector"] == "具身智能"


def test_take_scenario_and_edit_time_are_not_sector_or_sync():
    con = _con()
    con.execute(
        """INSERT INTO crm_takes(notion_id, name, person_names, verdict, scenario, last_reviewed, last_edited_time)
           VALUES ('t9','路人','路人','旧判断','拜访','2026-01-01','2026-12-02T00:00:00Z')"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'编辑部','["阿里","阿里巴巴"]','今天拜访了阿里巴巴','weekly',0)"""
    )

    def _watch(text):
        return {"watch": True, "conditions": ["拜访"], "llm": "ok"}

    out = mod.compare_issue_items(con, 1, classify_watch=_watch, now=datetime.datetime(2026, 12, 3))
    edit = out["teams"]["编辑部"]
    assert not edit["directions"]
    assert not edit["sync"]
    assert [g["name"] for g in edit["missing"]] == ["阿里巴巴"]


def test_bilingual_names_match_without_splitting_short_english():
    con = _con()
    con.execute("DELETE FROM crm_people")
    con.execute(
        """INSERT INTO crm_people(notion_id, display_name, aliases) VALUES
           ('p-mix','Bob Fu 傅丰元',''),
           ('p-order','James Zhou','周剑'),
           ('p-mid','Ziyue Zac Wu',''),
           ('p-slash','香宁','香宁 / Xiangning')"""
    )
    con.execute(
        """INSERT INTO crm_companies(notion_id, name, aliases) VALUES
           ('c-suf','破壳创智有限公司','')"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked) VALUES
           (1,1,'编辑部','["傅丰元","Bob","Zhou James","Xiangning","破壳创智","Wu Ziyue"]',
            '见了傅丰元、Bob、Zhou James、Xiangning、破壳创智和 Wu Ziyue','weekly',0)"""
    )
    out = mod.compare_issue_items(con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"})
    names = {h["crm_name"] for h in out["teams"]["编辑部"]["mentioned"]}
    assert "Bob Fu 傅丰元" in names
    assert "James Zhou" in names
    assert "Ziyue Zac Wu" in names
    assert "香宁" in names
    assert "破壳创智有限公司" in names
    matched_as = {h["matched_as"] for h in out["teams"]["编辑部"]["mentioned"]}
    assert "Bob" not in matched_as


def test_event_names_are_not_compared():
    con = _con()
    con.execute(
        """INSERT INTO crm_companies(notion_id, name) VALUES ('c-ces','CES')"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked) VALUES
           (1,1,'编辑部','["IF 2027","CES","极客公园创新大会","破壳创智"]',
            '编辑部参加了 IF 2027、CES 和极客公园创新大会，并见了破壳创智','weekly',0)"""
    )
    out = mod.compare_issue_items(
        con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"}
    )
    edit = out["teams"]["编辑部"]
    assert [h["crm_name"] for h in edit["mentioned"]] == ["破壳创智"]
    missing = {g["name"] for g in edit["missing"]}
    assert "IF 2027" not in missing
    assert "CES" not in missing
    assert "极客公园创新大会" not in missing


def test_short_nickname_needs_chinese_name():
    con = _con()
    con.execute("DELETE FROM crm_people")
    con.execute(
        "INSERT INTO crm_people(notion_id, display_name, aliases) VALUES ('p-nick','孙佳鹏','Jaby')"
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked) VALUES
           (1,1,'编辑部','["Jaby"]','今天见到 Jaby','weekly',0),
           (2,1,'商业化','["Jaby","孙佳鹏"]','Jaby，也就是孙佳鹏','weekly',0)"""
    )
    out = mod.compare_issue_items(con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"})
    assert "编辑部" not in out["teams"] or not out["teams"]["编辑部"].get("mentioned")
    assert out["teams"]["商业化"]["mentioned"][0]["crm_name"] == "孙佳鹏"


def test_feishu_only_lists_two_sided_contact():
    con = _con()
    con.execute("UPDATE crm_people SET last_touched='' WHERE notion_id='p1'")
    con.execute(
        """INSERT INTO crm_people(notion_id, display_name, last_touched, company_names)
           VALUES ('p2','周明','2026-11-20','破壳创智')"""
    )
    con.execute(
        """INSERT INTO crm_companies(notion_id, name, aliases, one_liner, sector, stage)
           VALUES ('c2','腾讯','','','消费','')"""
    )
    con.execute(
        """INSERT INTO crm_takes(notion_id, name, person_names, verdict, scenario, last_reviewed, is_prospect, last_edited_time)
           VALUES ('t-only','李四','李四','继续跟','拜访','2026-12-01','否','2026-12-01')"""
    )
    con.execute(
        """INSERT INTO crm_people(notion_id, display_name, last_touched)
           VALUES ('p3','李四','')"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked) VALUES
           (1,1,'编辑部','["韩乾源","未见公司"]','见了韩乾源，也提到未见公司','weekly',0),
           (2,1,'商业化','["破壳创智","腾讯"]','见了破壳创智，也提到腾讯，具身智能','weekly',0),
           (3,1,'编辑部','["周明","李四"]','见了周明。李四这边想谈一个内容合作','weekly',0)"""
    )
    out = mod.compare_issue_items(
        con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"}
    )
    edit = out["teams"]["编辑部"]
    assert {h["crm_name"] for h in edit["mentioned"]} >= {"韩乾源", "周明", "李四"}
    assert edit["mentioned"][0]["touched"] is False or any(
        h["crm_name"] == "韩乾源" and h["touched"] is False for h in edit["mentioned"]
    )
    text = mod.render_notify_text(out, slug="2026-12-03", period_label="12.03")
    assert "李四" in text and "继续跟" in text and "给思琪" in text
    assert "周明" not in text and "破壳创智" not in text
    assert "韩乾源" not in text and "腾讯" not in text and "未见公司" not in text
    assert "行业 · " not in text and "还没有档案" not in text and "海外也在看" not in text


def test_notify_layout_states_both_sides():
    compare = {
        "teams": {
            "Global Partnership 团队": {
                "mentioned": [
                    {
                        "crm_kind": "person",
                        "crm_name": "Yu Su",
                        "touched": True,
                        "our_side": ["连冉"],
                        "dept_matter": "连冉这周在跟 Yu Su 聊 NeoCognition 的内容合作，想约一次深访。",
                        "progress": {
                            "owner": "思琪（Lilyann）",
                            "verdict": "在朋友家 party 认识。公司已出隐身，正在看内容合作。",
                            "scenario": "内容合作",
                            "reviewed": "2026-09-21",
                            "body": "4 月 $40M 种子轮，产品还在早期。\n| 09-22 | 找合适时机请他参加闭门 panel | 待完成 |\n资料 https://example.com/yu",
                        },
                    }
                ]
            }
        }
    }
    text = mod.render_notify_text(compare, slug="2026-12-02", period_label="2026.12.2")
    assert "给连冉" in text and "给思琪" in text
    assert "想约一次深访" in text
    assert "思琪 9月21日" in text
    assert "公司已出隐身" in text and "4 月 $40M 种子轮" in text
    assert "待完成" in text and "https://example.com/yu" in text
    assert "| 09-22 |" not in text and "人 ·" not in text
    card = mod.render_notify_card(compare, slug="2026-12-02", period_label="2026.12.2")
    assert card["header"]["title"]["content"] == "海外联动"
    body = "\n".join(el.get("content") or "" for el in card["body"]["elements"])
    assert "**Yu Su**" in body and "想约一次深访" in body and "https://example.com/yu" in body
    colleague = mod.render_colleague_text(
        compare, team="Global Partnership 团队", slug="2026-12-02", period_label="2026.12.2"
    )
    assert "给思琪" not in colleague and "可以接上" not in colleague
    assert "Yu Su" in colleague and "https://example.com/yu" in colleague and "找思琪" in colleague
    plan = mod.render_plan_text(
        compare, team="Global Partnership 团队", slug="2026-12-02", period_label="2026.12.2"
    )
    assert "Yu Su" in plan and "https://example.com/yu" in plan
    assert "闭门" in plan
    assert "4 月 $40M 种子轮" not in plan
    assert "还没做完" in plan
    assert "可以接上" not in plan and "两边都接触过" not in plan
    thin = mod.render_plan_text(
        {
            "teams": {
                "编辑部": {
                    "mentioned": [
                        {
                            "crm_kind": "person",
                            "crm_name": "Andrew Dai",
                            "touched": True,
                            "dept_matter": "1月10日可线下见面",
                            "progress": {"verdict": "待约见面", "reviewed": "2026-10-14"},
                        }
                    ]
                }
            }
        },
        team="编辑部",
        slug="s",
        period_label="s",
    )
    assert thin == ""
    laid = mod._lay_out_people(
        "Henry Yin 6号在 LV 聚。Andrew Dai 1月10日见面。Yu Su 也是1月10日。",
        ["Henry Yin", "Andrew Dai", "Yu Su"],
    )
    assert "\n\n**Andrew Dai**" in laid and "\n\n**Yu Su**" in laid


def test_doc_summary_keeps_title_and_matching_sentence(monkeypatch):
    monkeypatch.setattr(
        mod,
        "_read_feishu_doc",
        lambda token: ("8.24 见面", "闲聊天气。他答应把 deck 发给思琪。今天午饭吃了面。"),
    )
    lines = mod._doc_summaries(["https://geek.feishu.cn/docx/abc"], "等deck")
    text = "\n".join(lines)
    assert "8.24 见面" in text and "deck" in text and "午饭" not in text
    monkeypatch.setattr(
        mod,
        "_read_feishu_doc",
        lambda token: (
            "8.24 见面",
            "他答应把 deck 发给思琪。中间闲聊了很久而且超过十二个字。陆川团队也可以一起引荐过去。",
        ),
    )
    both = "\n".join(mod._doc_summaries(["https://geek.feishu.cn/docx/abc"], "等deck，还要引荐陆川"))
    assert "deck" in both and "陆川" in both
    notes = mod._valuable_notes(
        [
            {
                "verdict": "公司出隐身，$40M 种子轮由 Cambium 领投。",
                "reviewed": "2026-09-21",
                "body": "邀请参加前沿社闭门会，尚未完成",
            }
        ]
    )
    joined = " ".join(note["text"] for note in notes)
    assert "闭门" in joined and "$40M" not in joined
    monkeypatch.setattr(mod, "_read_feishu_doc", lambda token: ("", ""))
    assert mod._doc_summaries(["https://geek.feishu.cn/docx/abc"], "等deck") == []
    assert mod._grounded("介绍给 Mandy 团队", "介绍给 Mandy 团队，这步还没做")
    assert not mod._grounded("编辑部在调研多模态选题", "OpenAI手机选型用联发科")
    kept = mod._lay_out_people("先把 Yu Su 邀进闭门会，再约 Henry Yin。", ["Yu Su", "Henry Yin"])
    assert "先把 Yu Su 邀进闭门会" in kept and "\n\n**Yu Su**" not in kept


def test_doc_polish_rejects_facts_that_are_not_in_the_note(monkeypatch):
    assert "不是已经发出" in mod._DOC_POLISH_SYSTEM
    assert "不要加人" in mod._DOC_POLISH_SYSTEM
    assert "不要用文档标题上的日期" in mod._DOC_POLISH_SYSTEM
    item = {
        "title": "8.24 Sunnyvale",
        "speaker": "Bodi",
        "clause": "我把 deck 发给你",
        "prior": "问（Lilyann）：也可以给我发一下你们的 deck",
    }
    assert mod._sentence_from_slots(
        item, {"who": "Bodi", "to": "Lilyann", "act": "promise_send", "what": "deck", "when": ""}
    ) == "Bodi 答应把 deck 发给思琪"
    assert mod._sentence_from_slots(
        item, {"who": "", "to": "Lilyann", "act": "promise_send", "what": "deck", "when": ""}
    ) == "Bodi 答应把 deck 发给思琪"
    assert mod._sentence_from_slots(
        item, {"who": "张鹏", "to": "思琪", "act": "promise_send", "what": "deck", "when": ""}
    ) == ""
    assert mod._sentence_from_slots(
        item, {"who": "Bodi", "to": "思琪", "act": "promise_send", "what": "合同", "when": ""}
    ) == ""
    event = {
        "title": "8.24 Sunnyvale",
        "speaker": "Lilyann",
        "clause": "他们下一场应该是在 10 月的 Tech Week",
        "prior": "",
    }
    assert mod._sentence_from_slots(
        event, {"who": "思琪", "to": "", "act": "next_event", "what": "Tech Week", "when": "下周三"}
    ) == ""
    assert mod._sentence_from_slots(
        event, {"who": "思琪", "to": "", "act": "next_event", "what": "Tech Week", "when": "10 月"}
    ) == "当时说到，下一场是 10 月的 Tech Week"
    monkeypatch.setenv("MESH_CRM_DEPT_DOC_POLISH", "1")
    monkeypatch.setattr(
        mod,
        "_polish_slots",
        lambda item: {"who": "张鹏", "to": "思琪", "act": "promise_send", "what": "deck", "when": ""},
    )
    fallen = mod._polished_clause(
        "8.24",
        "答（Bodi）：我把 deck 发给你",
        "我把 deck 发给你",
        "问（Lilyann）：发一下你们的 deck",
    )
    assert fallen == "Bodi 说：我把 deck 发给你"


def test_card_keeps_one_dept_sentence_and_splits_next_steps(monkeypatch):
    assert mod._dept_clause(
        {"dept_matter": "CES 期间会去 LV，后去深圳；目前约定 6 号或 7 号晚上在 LV 聚。后面还有很长的背景。"}
    ) == "目前约定 6 号或 7 号晚上在 LV 聚"
    assert mod._dept_clause(
        {"dept_matter": "OpenAI手机选型用联发科，高通与联发科为SKU定制芯片；内部预期回落。"}
    ) == "OpenAI手机选型用联发科"
    notes = mod._valuable_notes(
        [
            {
                "verdict": "",
                "reviewed": "2026-09-22",
                "body": "Next steps（两项）：1) 安排本月 28 号在北京和我们创始人见一面。2) 引荐他给硬谷101。",
            }
        ]
    )
    text = " ".join(note["text"] for note in notes)
    assert "北京" in text and "硬谷" in text and "两项" not in text
    assert notes and all(note["kind"] == "next" for note in notes)
    monkeypatch.setattr(
        mod,
        "_read_feishu_doc",
        lambda token: (
            "8.24 见面",
            "答（Bodi）：明白明白，行，那没问题，我把 deck 发给你。",
        ),
    )
    summary = "\n".join(mod._doc_summaries(["https://geek.feishu.cn/docx/abc"], "等deck"))
    assert "我把 deck 发给你" in summary and "明白明白" not in summary
    merged = mod._valuable_notes(
        [
            {
                "verdict": "",
                "reviewed": "2026-09-22",
                "body": "Next steps：1) 安排本月 28 号在北京和我们创始人见一面。\n9/28 在北京安排他与我们创始人见一面 · 尚未",
            }
        ]
    )
    beijing = [note for note in merged if "北京" in note["text"]]
    assert len(beijing) == 1 and beijing[0]["kind"] == "open"


def test_review_save_and_approve_sends_test_receiver(monkeypatch):
    con = _con()
    sent = []
    chats = []
    monkeypatch.setattr(mod, "send_feishu_card", lambda **kw: sent.append(kw) or {"ok": True})
    monkeypatch.setattr(
        mod, "send_feishu_card_to_chat", lambda **kw: chats.append(kw) or {"ok": True}
    )
    monkeypatch.setattr(mod, "notify_open_ids", lambda: ["ou_test_receiver"])
    monkeypatch.setattr(mod, "notify_chat_ids", lambda: ["oc_test_group"])
    body = "给编辑部\n\n**韩乾源**\n原来的话。\n\n**李四**\n另一段。"
    mod.save_review(con, "2026-12-02", "编辑部", body, "draft")
    saved = mod.save_review_people(
        con,
        "2026-12-02",
        "编辑部",
        ["**韩乾源**\n改过的话。", "**李四**\n另一段。"],
        by="ou_test",
    )
    assert saved["ok"] is True
    stored = mod.load_review(con, "2026-12-02", "编辑部")["body"]
    assert "改过的话" in stored and "原来的话" not in stored
    card = mod.render_review_card(team="编辑部", slug="2026-12-02", body=stored, status="draft")
    assert "通过并发送" in str(card)
    assert "开发群" in str(card) or "测试接收人" in str(card)
    assert "open_url" in str(card)
    url = mod.review_page_url("2026-12-02", "编辑部")
    assert "/admin/crm-dept/2026-12-02/review?" in url and "team=" in url
    owner_card = mod.render_owner_card(team="编辑部", slug="2026-12-02", body=stored)
    assert "mesh_fb_good" in str(owner_card) and "crm_dept_sync" in str(owner_card)
    approved = mod.approve_review(con, "2026-12-02", "编辑部", by="ou_test")
    assert approved["ok"] is True and approved["sent"] is True
    assert approved["owner"] == "ou_test_receiver"
    assert approved["chats"] == ["oc_test_group"]
    assert len(sent) == 1 and sent[0]["open_id"] == "ou_test_receiver"
    assert len(chats) == 1 and chats[0]["chat_id"] == "oc_test_group"
    assert "改过的话" in str(sent[0]["card"]) and "改过的话" in str(chats[0]["card"])
    assert mod.load_review(con, "2026-12-02", "编辑部")["status"] == "approved"
    again = mod.approve_review(con, "2026-12-02", "编辑部", by="ou_test")
    assert again.get("duplicate") is True and again.get("sent") is False
    assert len(sent) == 1 and len(chats) == 1


def test_company_mention_links_the_one_person_in_crm():
    con = _con()
    con.execute("UPDATE crm_people SET company_names='破壳创智' WHERE notion_id='p1'")
    con.execute(
        """INSERT INTO crm_takes(notion_id, name, person_names, verdict, scenario, last_reviewed, is_prospect, last_edited_time)
           VALUES ('t-han','韩乾源','韩乾源','值得继续跟','试点','2026-11-02','否','2026-11-02')"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'商业化','["破壳创智"]','这周在跟破壳创智谈试点','weekly',0)"""
    )
    out = mod.compare_issue_items(
        con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"}
    )
    hit = out["teams"]["商业化"]["mentioned"][0]
    assert hit["crm_name"] == "破壳创智"
    assert hit["related_person"] == "韩乾源"
    text = mod.render_notify_text(out, slug="s", period_label="s")
    assert "破壳创智" in text and "韩乾源" in text and "试点" in text
    assert "给商业化" in text and "给思琪" in text


def test_interaction_names_count_as_contact():
    con = _con()
    con.execute("UPDATE crm_people SET last_touched='' WHERE notion_id='p1'")
    con.execute(
        """CREATE TABLE crm_interactions(
             id INTEGER PRIMARY KEY,
             notion_id TEXT,
             title TEXT,
             people_names TEXT
           )"""
    )
    con.execute(
        "INSERT INTO crm_interactions(notion_id, title, people_names) VALUES ('i1','见面','韩乾源')"
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'编辑部','["韩乾源"]','见了韩乾源','weekly',0)"""
    )
    out = mod.compare_issue_items(
        con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"}
    )
    hit = out["teams"]["编辑部"]["mentioned"][0]
    assert hit["crm_name"] == "韩乾源" and hit["touched"] is True
    text = mod.render_notify_text(out, slug="s", period_label="s")
    assert "韩乾源" not in text


def test_our_side_is_recorded_not_matched():
    con = _con()
    con.execute(
        """INSERT INTO crm_takes(notion_id, name, person_names, verdict, scenario, last_reviewed, is_prospect, last_edited_time)
           VALUES ('t-han','韩乾源','韩乾源','值得继续跟','约稿','2026-11-02','否','2026-11-02')"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, source_label, blocked) VALUES
           (1,1,'编辑部','["连冉","韩乾源"]','我方：连冉 见了韩乾源，想约一篇稿','weekly',
            '编辑部沟通记录 · 连冉 · 与韩乾源的对话',0)"""
    )
    out = mod.compare_issue_items(con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"})
    edit = out["teams"]["编辑部"]
    assert [h["crm_name"] for h in edit["mentioned"]] == ["韩乾源"]
    assert edit["mentioned"][0]["our_side"] == ["连冉"]
    assert all(g["name"] != "连冉" for g in edit["missing"])
    text = mod.render_notify_text(out, slug="s", period_label="s")
    assert "给连冉" in text and "想约一篇稿" in text
    assert "给思琪" in text and "值得继续跟" in text and "连冉" in text


def test_published_and_event_archive_are_out_of_scope():
    con = _con()
    con.execute(
        """ALTER TABLE items ADD COLUMN stype TEXT"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked, stype) VALUES
           (1,1,'编辑部','["韩乾源"]','见了韩乾源','weekly',0,'T5'),
           (2,1,'商业化','["破壳创智"]','见了破壳创智','weekly',0,'T1')"""
    )
    out = mod.compare_issue_items(con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"})
    assert "编辑部" not in out["teams"]
    assert out["teams"]["商业化"]["mentioned"][0]["crm_name"] == "破壳创智"


def test_duifang_in_source_label_is_not_our_side():
    con = _con()
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, source_label, blocked) VALUES
           (1,1,'编辑部','["韩乾源"]','见了韩乾源','weekly','编辑部沟通记录 · 与韩乾源的对话',0)"""
    )
    out = mod.compare_issue_items(
        con, 1, classify_watch=lambda text: {"watch": False, "conditions": [], "llm": "ok"}
    )
    hit = out["teams"]["编辑部"]["mentioned"][0]
    assert hit["crm_name"] == "韩乾源"
    assert hit["our_side"] == []


def _sample_compare(sides):
    return {
        "counts": {"mentioned": 1, "directions": 0, "missing": 0, "sync": 0},
        "hit_count": 1,
        "signal_count": 1,
        "teams": {
            "编辑部": {
                "mentioned": [{
                    "crm_name": "韩乾源",
                    "crm_kind": "person",
                    "touched": True,
                    "our_side": sides,
                    "dept_matter": "见了韩乾源",
                    "progress": {"verdict": "适合做采访，值得继续跟", "reviewed": "2026-11-02"},
                }],
                "directions": [],
                "missing": [],
                "sync": [],
            }
        },
    }


def test_new_colleague_sends_again_but_whitespace_does_not(monkeypatch):
    con = _con()
    sent = []
    monkeypatch.setenv("MESH_CRM_DEPT_SYNC_LLM", "0")
    monkeypatch.setattr(mod, "send_feishu_card", lambda **kw: sent.append(1) or {"ok": True})
    monkeypatch.setattr(mod, "send_feishu_card_to_chat", lambda **kw: sent.append(1) or {"ok": True})
    monkeypatch.setattr(mod, "notify_open_ids", lambda: ["ou_test"])
    monkeypatch.setattr(mod, "notify_chat_ids", lambda: [])
    first = mod.notify_compare(_sample_compare(["连冉"]), slug="s", period_label="s", con=con)
    second = mod.notify_compare(_sample_compare(["连冉", "张勇毅"]), slug="s", period_label="s", con=con)
    third = mod.notify_compare(_sample_compare(["张勇毅", "连冉 "]), slug="s", period_label="s", con=con)
    assert first["status"] == "sent"
    assert second["status"] == "sent"
    assert third["status"] == "skipped"
    assert len(sent) == 2


def test_unchanged_compare_does_not_notify_twice(monkeypatch):
    con = _con()
    con.execute(
        """INSERT INTO crm_takes(notion_id, name, person_names, verdict, scenario, last_reviewed, is_prospect, last_edited_time)
           VALUES ('t-han','韩乾源','韩乾源','值得继续跟，适合做采访','约稿','2026-11-02','否','2026-11-02')"""
    )
    con.execute(
        """INSERT INTO items(id, issue_id, owner_team, entities, text, channel, blocked)
           VALUES (1,1,'编辑部','["韩乾源"]','见了韩乾源','weekly',0)"""
    )
    sent = []
    monkeypatch.setenv("MESH_CRM_DEPT_SYNC_LLM", "0")
    monkeypatch.setattr(mod, "send_feishu_card", lambda **kw: sent.append(kw) or {"ok": True})
    monkeypatch.setattr(mod, "send_feishu_card_to_chat", lambda **kw: sent.append(kw) or {"ok": True})
    monkeypatch.setattr(mod, "notify_open_ids", lambda: ["ou_test"])
    monkeypatch.setattr(mod, "notify_chat_ids", lambda: [])
    compare = mod.compare_issue_items(con, 1)
    first = mod.notify_compare(compare, slug="2026-12-03", period_label="12.03", con=con)
    second = mod.notify_compare(compare, slug="2026-12-03", period_label="12.03", con=con)
    assert first["status"] == "sent"
    assert second["status"] == "skipped"
    assert second["reason"] == "unchanged"
    assert len(sent) == 1


def test_disabled_skips_notify(monkeypatch):
    monkeypatch.setenv("MESH_CRM_DEPT_NOTIFY", "0")
    compare = {"teams": {"编辑部": {"hit_count": 1, "hits": [{"crm_name": "x"}]}}, "hit_count": 1, "team_count": 1}
    assert mod.notify_compare(compare, slug="s")["status"] == "skipped"
