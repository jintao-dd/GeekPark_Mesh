"""CRM stats / cross / 门控单测。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db, db_conn
from app.agent import crm_search as cs
from app.agent import crm_cross
from app.agent.feishu_reply import format_display_text
from app.agent.models import AgentAnswer


@pytest.fixture
def crm_db(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    monkeypatch.setattr(db_conn, "DB_PATH", path)
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db(seed=False)
    con = db.connect()
    con.execute(
        "INSERT INTO crm_people(notion_id, display_name, aliases, company_names, headline) VALUES(?,?,?,?,?)",
        ("p1", "Alice Zhang", "Alice", "Acme", "Acme founder · AI infra"),
    )
    con.execute(
        "INSERT INTO crm_people(notion_id, display_name, aliases, company_names) VALUES(?,?,?,?)",
        ("p2", "Bob Li", "", "Beta"),
    )
    con.execute(
        "INSERT INTO crm_companies(notion_id, name, aliases) VALUES(?,?,?)",
        ("c1", "Acme", "ACME Inc"),
    )
    con.execute(
        "INSERT INTO crm_companies(notion_id, name) VALUES(?,?)",
        ("c2", "Beta"),
    )
    con.execute(
        "INSERT INTO crm_interactions(notion_id, title, date_start, interact_type, people_names, our_side) "
        "VALUES(?,?,?,?,?,?)",
        ("i1", "meet Alice", "2026-09-10", "沟通会", "Alice Zhang", "Lilyann"),
    )
    con.execute(
        "INSERT INTO crm_interactions(notion_id, title, date_start, interact_type, people_names) "
        "VALUES(?,?,?,?,?)",
        ("i2", "prep Alice", "2026-09-09", "会前准备", "Alice Zhang"),
    )
    con.execute(
        "INSERT INTO crm_interactions(notion_id, title, date_start, interact_type, people_names) "
        "VALUES(?,?,?,?,?)",
        ("i3", "old Bob", "2024-01-01", "DM", "Bob Li"),
    )
    con.execute(
        "INSERT INTO crm_takes(notion_id, name, person_names, verdict, last_reviewed) "
        "VALUES(?,?,?,?,?)",
        ("t1", "take1", "Alice Zhang", "值得跟进", "2026-09-10"),
    )
    con.execute(
        "INSERT INTO crm_takes(notion_id, name, person_names, verdict, last_reviewed) "
        "VALUES(?,?,?,?,?)",
        ("t2", "take2", "Alice Zhang", "二次见面，继续跟进", "2026-09-12"),
    )
    con.execute(
        "INSERT INTO crm_takes(notion_id, name, person_names, verdict, last_reviewed) "
        "VALUES(?,?,?,?,?)",
        ("t3", "take3", "Dana Pre", "Pre-contact — 尚未联系。Stealth founder", "2026-09-15"),
    )
    con.execute(
        "INSERT INTO crm_takes(notion_id, name, person_names, verdict, last_reviewed) "
        "VALUES(?,?,?,?,?)",
        ("t4", "take4", "Bob Li", "旧接触备注", "2024-01-02"),
    )
    # 周报侧：Alice 在编辑部（真交叉）；Charlie 仅国内周报；
    # Echo 仅在硅谷 BD 进刊桶（应被交叉排除，不能造成假 both）
    con.execute(
        "INSERT INTO issues(slug,date_start,date_end,period_label,status,published_json) "
        "VALUES(?,?,?,?,?,?)",
        ("2026-09-08", "2026-09-01", "2026-09-08", "t", "published", "{}"),
    )
    con.execute(
        "INSERT INTO entity_team_facts(issue_slug,date_end,section,name,team,kind,snippet) "
        "VALUES(?,?,?,?,?,?,?)",
        ("2026-09-08", "2026-09-08", "接触", "Alice Zhang", "编辑部", "unknown", "国内队也在跟 Acme"),
    )
    con.execute(
        "INSERT INTO entity_team_facts(issue_slug,date_end,section,name,team,kind) "
        "VALUES(?,?,?,?,?,?)",
        ("2026-09-08", "2026-09-08", "接触", "Charlie", "编辑部", "unknown"),
    )
    con.execute(
        "INSERT INTO crm_people(notion_id, display_name, aliases, company_names) VALUES(?,?,?,?)",
        ("p3", "Echo Person", "", "EchoCo"),
    )
    con.execute(
        "INSERT INTO entity_team_facts"
        "(issue_slug,date_end,section,name,team,kind,snippet,source_hint) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (
            "2026-09-08",
            "2026-09-08",
            "接触",
            "Echo Person",
            "硅谷 BD 团队",
            "unknown",
            "Takes 进刊",
            "硅谷 BD 团队创业者数据库",
        ),
    )
    con.commit()
    yield con
    con.close()
    try:
        os.unlink(path)
    except OSError:
        pass


def test_infer_metric_archive_vs_touched():
    assert cs.infer_crm_metric("CRM一共有多少人") == "people_archive"
    assert cs.infer_crm_metric("硅谷团队近一年接触了多少人") == "people_touched"
    assert cs.infer_crm_metric("CRM有多少家公司") == "companies"


def test_is_crm_count_question():
    assert cs.is_crm_count_question("硅谷团队近一年接触了多少人")
    assert cs.is_crm_count_question("CRM一共有多少人")
    assert not cs.is_crm_count_question("编辑部接触了多少人")
    assert not cs.is_crm_count_question("硅谷团队最近周报讲了什么")


def test_stats_people_archive(crm_db):
    out = cs.stats_crm(crm_db, metric="people_archive")
    assert out["total"] == 3  # Alice, Bob, Echo Person
    assert out["sample_n"] <= out["total"]
    assert "档案" in out["text"]
    assert "不是已上线周报" in out["text"]


def test_stats_people_touched_dedup_and_window(crm_db):
    """沟通人数以 Takes 为准（排除尚未联系），不是 Interactions。"""
    out = cs.stats_crm(crm_db, metric="people_touched", date_from="2025-09-01")
    # Alice 两条 Takes → 1 人；Bob 在窗外；Dana Pre-contact 不计
    assert out["total"] == 1
    assert out["event_count"] == 2
    assert out["sample"][0]["name"] == "Alice Zhang"
    assert out["sample"][0]["events"] == 2
    assert "Takes" in out["text"]
    assert "尚未联系" in out["text"] or "排除" in out["text"]
    # Interactions 条数不应决定 total
    assert "Interactions 去重" not in (out.get("metric_label") or "")


def test_stats_people_touched_excludes_precontact(crm_db):
    out = cs.stats_crm(crm_db, metric="people_touched")
    names = {s["name"] for s in out["sample"]}
    assert "Alice Zhang" in names or out["total"] >= 2  # Alice + Bob
    assert "Dana Pre" not in names
    assert all(not cs._is_precontact_verdict(s.get("verdict") or "") for s in out["sample"])


def test_stats_companies(crm_db):
    out = cs.stats_crm(crm_db, metric="companies")
    assert out["total"] == 2


def test_search_crm_explicit_stats_mode(crm_db):
    # 意图由 planner 决定并显式传 mode=stats+metric；search_crm 只忠实执行
    out = cs.search_crm(
        crm_db,
        query="硅谷团队近一年接触了多少人",
        mode="stats",
        metric="people_touched",
    )
    assert out["mode"] == "stats"
    assert out["metric"] == "people_touched"
    assert out["total"] == 1  # Alice only in window ~1 year from today (2026)


def test_search_crm_auto_stays_auto(crm_db):
    # mode=auto 时不再用正则猜 stats；保持 auto，交给 planner 决意图
    out = cs.search_crm(crm_db, query="硅谷团队近一年接触了多少人", mode="auto")
    assert out["mode"] != "stats"


def test_cross_both(crm_db):
    out = crm_cross.cross_crm_weekly(crm_db, op="both", entity_kind="person")
    assert out["counts"]["both"] >= 1
    assert any(r.get("crm") == "Alice Zhang" for r in out["rows"])
    # 进刊回声不得造成假 both
    assert not any(r.get("crm") == "Echo Person" for r in out["rows"])
    alice = next(r for r in out["rows"] if r.get("crm") == "Alice Zhang")
    detail = alice.get("crm_detail") or {}
    assert "Acme" in (detail.get("company") or "")
    assert "AI infra" in (detail.get("headline") or "")
    assert (detail.get("last_interaction") or {}).get("date") == "2026-09-10"
    take_v = ((detail.get("take") or {}).get("verdict") or "")
    assert "跟进" in take_v  # 最新 Take（二次见面…）或旧 Take
    assert "AI infra" in out["text"]
    assert "跟进" in out["text"]
    assert "国内队也在跟" in out["text"]
    assert "进刊" in out["text"] or "排除" in out["text"]


def test_cross_crm_only(crm_db):
    out = crm_cross.cross_crm_weekly(crm_db, op="crm_only", entity_kind="person")
    names = [r["name"] for r in out["rows"]]
    assert "Bob Li" in names
    assert "Alice Zhang" not in names
    # 仅有硅谷进刊周报、无国内队提及 → 仍算仅 CRM
    assert "Echo Person" in names


def test_cross_weekly_only(crm_db):
    out = crm_cross.cross_crm_weekly(crm_db, op="weekly_only", entity_kind="person")
    names = [r["name"] for r in out["rows"]]
    assert "Charlie" in names


def test_cross_excludes_sv_bd_echo_bucket():
    assert crm_cross._is_crm_weekly_echo(
        team="硅谷 BD 团队",
        source_hint="硅谷 BD 团队创业者数据库",
    )
    assert crm_cross._is_crm_weekly_echo(team="硅谷 BD 团队", source_hint="")
    assert not crm_cross._is_crm_weekly_echo(
        team="编辑部", source_hint="", snippet="国内队接触 Alice"
    )


def test_mouth_detects_crm_cross_envelope():
    from app.agent.supervisor import mouth as mouthmod
    from app.agent.supervisor.types import TieredEnvelope

    env = TieredEnvelope(
        step_id="s1",
        worker="crm",
        tool="crm.search",
        ok=True,
        tier="crm_prior",
        text="【硅谷 CRM × 已上线周报 · 交叉】\n命中：7",
        payload={"mode": "cross", "cross_op": "both"},
    )
    assert mouthmod._envelopes_have_crm_cross([env]) is True
    assert mouthmod._envelopes_have_crm_cross(
        [
            TieredEnvelope(
                step_id="s2",
                worker="crm",
                tool="crm.search",
                ok=True,
                tier="crm_prior",
                text="档案 2 人",
                payload={"mode": "stats"},
            )
        ]
    ) is False


def test_feishu_reply_cross_footer_tiered():
    ans = AgentAnswer(
        text="两边都有 7 人，关键节点含…",
        intent="crm_search",
        evidence_refs=["crm:cross:both:7"],
        tools_called=["crm.search", "ask.published"],
        trace={"source_tier": "crm_prior", "cross_op": "both"},
    )
    display = format_display_text(
        ans, payload={"source_tier": "crm_prior", "cross_op": "both"}
    )
    assert "公司脱敏数据。Mesh 也可能会犯错。请核查重要信息。" in display
    assert "来源：" not in display


def test_feishu_reply_hides_internal_item_ids():
    ans = AgentAnswer(
        text="有相关记录。",
        intent="ask_published",
        evidence_refs=[
            "条目 1991",
            "ev:ctx:2026-09-15:4",
            "ev:2026-09-15:item:1899",
        ],
        context={"issue_ref": {"slug": "2026-09-15"}},
        trace={},
    )
    display = format_display_text(
        ans,
        payload={
            "issue": "2026-09-15",
            "claim_support": {"support": "supported", "reason": "direct"},
        },
    )
    assert "公司脱敏数据。Mesh 也可能会犯错。请核查重要信息。" in display
    assert "来源：" not in display
    assert "1991" not in display
    assert "1899" not in display
    assert "ev:ctx" not in display
    assert "条目" not in display


def test_ask_planner_suppresses_weekly_count_for_crm():
    from app import ask_planner

    plan = ask_planner.plan_retrieval("硅谷团队近一年接触了多少人")
    # 不应走周报 structured count
    assert plan.set_op != "count"


def test_feishu_reply_crm_footer_not_weekly():
    ans = AgentAnswer(
        text="结论：档案 2 人",
        intent="crm_search",
        evidence_refs=["crm:stats:people_archive:2"],
        tools_called=["crm.search"],
        trace={"source_tier": "crm_prior"},
    )
    display = format_display_text(ans, payload={"source_tier": "crm_prior"})
    assert "公司脱敏数据。Mesh 也可能会犯错。请核查重要信息。" in display
    assert "来源：" not in display
    assert "已上线周报" not in display
