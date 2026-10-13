"""复合 whoami 不得短路；和我相关必须钉 self + ask.published。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import conversation as conv
from app.agent.supervisor import plan as plan_mod
from app.agent.supervisor.types import PlanStep


def test_whoami_only_pure():
    assert conv.is_whoami_only("我是谁")
    assert conv.is_whoami_only("我是谁？")
    assert conv.is_whoami_only("who am i")
    # 身份问之外还有其它内容 → 不短路（原话完整进 Ask，不做内容审查）
    assert not conv.is_whoami_only("我是谁？你是不是傻子？")


def test_whoami_compound_with_ask_not_only():
    q = "我是谁？你是不是傻子？我想了解所有发生的和我相关的事情"
    assert not conv.is_whoami_only(q)
    # route_message 也不该 meta/whoami
    r = conv.route_message(q)
    assert r.intent != "whoami"
    assert r.route != "meta"


def test_sticky_self_and_ensure_ask():
    scope = plan_mod.sticky_self_retrieve_scope(
        "最近和我相关的事情多吗？有多少是和思琪交叉的？", "company"
    )
    assert scope == "self"
    steps = [
        PlanStep(
            id="c1",
            worker="crm",
            tool="crm.search",
            args={"query": "思琪", "mode": "auto"},
        )
    ]
    out, info = plan_mod.ensure_self_ask_steps(
        steps,
        retrieve_scope="self",
        user_text="最近和我相关的事情多吗？有多少是和思琪交叉的？",
    )
    assert info.get("ask_ensured") is True
    tools = [s.tool for s in out]
    assert "ask.published" in tools
    assert "crm.search" in tools
    ask = next(s for s in out if s.tool == "ask.published")
    assert (ask.args or {}).get("retrieve_scope") == "self"


def test_crm_query_terms_still_ok():
    from app.agent import crm_search as cs

    assert "硬件" in cs._crm_query_terms("出海 / AI硬件")


def test_self_scope_expands_teammates(monkeypatch):
    """和我相关：宽召回扩队友，再靠准入排序；不在源头掐源。"""
    from app.agent.models import IdentityResult
    from app.agent.supervisor import workers
    from app.agent.supervisor.types import PlanStep

    def fake_our_team(team, *, limit=24):
        return (["赵思琪", "Sean Shen", "杜锦涛"][:limit], team)

    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.our_team_members",
        fake_our_team,
    )
    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={
            "query": "我想了解所有发生的和我相关的事情",
            "retrieve_scope": "self",
        },
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(
            status="bound",
            feishu_open_id="ou_x",
            primary_team="品牌创意团队",
            display_hint="杜锦涛",
        ),
        context=None,
        user_text="我想了解所有发生的和我相关的事情",
    )
    names = args.get("person_names") or []
    assert "杜锦涛" in names
    assert "赵思琪" in names
    assert args.get("prefer_person") == "杜锦涛"
    assert args.get("prefer_team") == "品牌创意团队"


def test_materials_block_drops_unrelated_crm_when_focus_people():
    """问内部同事时：CRM 未点名焦点人，不进成文材料。"""
    from app.agent.supervisor import mouth
    from app.agent.supervisor.types import TieredEnvelope

    envs = [
        TieredEnvelope(
            step_id="c1",
            worker="crm",
            tool="crm.search",
            ok=True,
            tier="crm_prior",
            text="Thomas Shou 专访准备；Edgar Chiu panel",
        ),
        TieredEnvelope(
            step_id="a1",
            worker="published",
            tool="ask.published",
            ok=True,
            tier="published",
            text="万东峰 社群 workshop 推进中",
        ),
    ]
    body = mouth.materials_block(envs, focus_people=["万东峰", "郭冀昂"])
    assert "已上线周报" in body
    assert "万东峰" in body
    assert "Thomas Shou" not in body
    assert "未点名本问关注的同事" in body


def test_named_scope_broadens_person_team_company(monkeypatch):
    """点名同事：扩其队队友 + broaden_company，不收窄到单队桶。"""
    from app.agent.models import IdentityResult
    from app.agent.supervisor import workers
    from app.agent.supervisor.types import PlanStep

    monkeypatch.setattr(
        "app.agent.person_resolve.teams_for_people",
        lambda names: ["商业化", "人力行政组"],
    )
    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.our_team_members",
        lambda team, *, limit=24: (
            (["郭冀昂", "史蒙苏"][:limit], team)
            if "商业化" in team
            else (["李名扬"][:limit], team)
        ),
    )
    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={
            "query": "公司最近有郭老师或者名扬可能需要关注的事情吗",
            "retrieve_scope": "entity",
            "person_names": ["郭冀昂", "李名扬"],
        },
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(
            status="bound",
            primary_team="品牌创意团队",
            display_hint="杜锦涛",
        ),
        context=None,
        user_text="公司最近有郭老师或者名扬可能需要关注的事情吗",
        resolved_names=["郭冀昂", "李名扬"],
    )
    assert args.get("broaden_company") is True
    assert args.get("apply_team_focus") is False
    teams = args.get("expand_teams") or []
    assert "商业化" in teams
    names = args.get("person_names") or []
    assert "郭冀昂" in names and "李名扬" in names

