"""Work memory for planner — no utterance routing."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.supervisor.plan import work_memory_block
from app.agent.supervisor.verify import verify
from app.agent.supervisor.types import TaskGraph, TieredEnvelope


def test_work_memory_includes_identity_people_and_history():
    ident = SimpleNamespace(
        display_hint="测试",
        primary_team="品牌创意团队",
        feishu_open_id="ou_x",
        status="bound",
        person={"name": "测试"},
    )
    session = SimpleNamespace(
        active_entities=["张鹏"],
        active_team="硅谷 BD 团队",
        last_query="最近和老板相关的事情有哪些？",
        recent_turns=[
            {"role": "user", "text": "最近和老板相关的事情有哪些？"},
            {"role": "assistant", "text": "周报这边没查到。"},
        ],
        pending_write=None,
    )
    people = [SimpleNamespace(alias="老板", canonical="张鹏")]
    block = work_memory_block(identity=ident, session=session, resolved_people=people)
    assert "张鹏" in block
    assert "老板" in block
    assert "品牌创意团队" in block
    assert "上一问" in block
    assert "周报这边没查到" in block


def test_work_memory_ignores_answer_chrome_entities():
    ident = SimpleNamespace(
        display_hint="杜锦涛",
        primary_team="品牌创意团队",
        feishu_open_id="ou_x",
        status="bound",
        person={"name": "杜锦涛"},
    )
    session = SimpleNamespace(
        active_entities=["已上线周报", "缺的那一块", "10:30–12:00", "张鹏"],
        active_team="品牌创意团队",
        last_query="和我相关的呢？",
        recent_turns=[],
        pending_write=None,
    )
    block = work_memory_block(identity=ident, session=session, resolved_people=[])
    assert "已上线周报" not in block
    assert "缺的那一块" not in block
    assert "张鹏" in block


def test_verify_empty_with_unused_crm_wants_replan():
    graph = TaskGraph(goal="g", mode="work", band="simple")
    envs = [
        TieredEnvelope(
            step_id="s1",
            worker="org",
            tool="feishu.search",
            ok=True,
            tier="feishu_live",
            text="",
            need_replan=True,
            replan_reason="empty_result",
            payload={"empty": True, "resource_type": "directory"},
        )
    ]
    v = verify(envs, graph=graph)
    assert v["want_replan"] is True
    assert "crm.search" in v["unused_sources"]
    assert v["replan_reason"] == "empty_with_unused_sources"


def test_verify_goal_uncovered_company_needs_published():
    """Batch4：company scope 无周报贡献且未用 ask.published → 目标未覆盖。"""
    graph = TaskGraph(
        goal="英文站发了什么",
        mode="work",
        band="ordinary",
        retrieve_scope="company",
        need_urls=True,
        steps=[],
    )
    envs = [
        TieredEnvelope(
            step_id="s1",
            worker="org",
            tool="feishu.search",
            ok=True,
            tier="feishu_live",
            text="- 群里聊了发稿节奏",
            payload={"n_hits": 1},
        )
    ]
    v = verify(envs, graph=graph)
    assert v["want_replan"] is True
    assert v["replan_reason"] == "goal_uncovered_company_need_published"
    assert "ask.published" in v["unused_sources"]


def test_ensure_ask_when_colleague_and_crm_only():
    """点名内部同事但计划只有 CRM → 强制补 ask.published。"""
    from app.agent.supervisor.plan import ensure_ask_for_resolved_colleagues
    from app.agent.supervisor.types import PlanStep
    from app.agent.supervisor.workers import resolve_worker

    crm_args = {"query": "连冉和mike", "mode": "take"}
    steps = [
        PlanStep(
            id="s1",
            worker=resolve_worker("crm.search", crm_args),
            tool="crm.search",
            args=crm_args,
            parallel_group="evidence",
        )
    ]
    people = [SimpleNamespace(canonical="连冉", alias="连冉", source="roster")]
    out, info = ensure_ask_for_resolved_colleagues(
        steps, "想了解下连冉和mike的近期沟通详情", resolved_people=people
    )
    assert info.get("ask_ensured") is True
    assert "连冉" in (info.get("colleagues") or [])
    tools = [s.tool for s in out]
    assert "ask.published" in tools
    assert "crm.search" in tools


def test_ensure_ask_skips_when_ask_already_present():
    from app.agent.supervisor.plan import ensure_ask_for_resolved_colleagues
    from app.agent.supervisor.types import PlanStep
    from app.agent.supervisor.workers import resolve_worker

    args = {"query": "连冉"}
    steps = [
        PlanStep(
            id="s1",
            worker=resolve_worker("ask.published", args),
            tool="ask.published",
            args=args,
        )
    ]
    people = [SimpleNamespace(canonical="连冉", alias="连冉")]
    out, info = ensure_ask_for_resolved_colleagues(
        steps, "连冉最近沟通", resolved_people=people
    )
    assert info.get("ask_ensured") is False
    assert len(out) == 1


def test_ensure_feishu_for_source_record():
    from app.agent.supervisor.plan import (
        ensure_feishu_for_source_record,
        strip_feishu_unless_live_asked,
    )
    from app.agent.supervisor.types import PlanStep
    from app.agent.supervisor.workers import resolve_worker

    ask_args = {"query": "原始记录地址"}
    steps = [
        PlanStep(
            id="s1",
            worker=resolve_worker("ask.published", ask_args),
            tool="ask.published",
            args=ask_args,
        )
    ]
    out, info = ensure_feishu_for_source_record(
        steps, "我想要原始记录信息或者地址", need_source_record=True
    )
    assert info.get("feishu_ensured") is True
    assert any(s.tool == "feishu.search" for s in out)
    # need_source_record 时 strip 不得剥掉飞书现搜
    kept = strip_feishu_unless_live_asked(
        out, "小宇宙周报要点", keep_for_source_record=True
    )
    assert any(s.tool == "feishu.search" for s in kept)
    stripped = strip_feishu_unless_live_asked(
        out, "小宇宙周报要点", keep_for_source_record=False
    )
    assert all(s.tool != "feishu.search" for s in stripped)


def test_ensure_feishu_skipped_when_flag_off():
    from app.agent.supervisor.plan import ensure_feishu_for_source_record
    from app.agent.supervisor.types import PlanStep
    from app.agent.supervisor.workers import resolve_worker

    steps = [
        PlanStep(
            id="s1",
            worker=resolve_worker("ask.published", {"query": "x"}),
            tool="ask.published",
            args={"query": "x"},
        )
    ]
    out, info = ensure_feishu_for_source_record(
        steps, "想了解沟通详情", need_source_record=False
    )
    assert info.get("feishu_ensured") is False
    assert len(out) == 1
