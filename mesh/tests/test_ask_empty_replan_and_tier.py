"""ask 未命中 empty + source_tier 按证据主导。"""
from __future__ import annotations

from app.agent.supervisor.loop import dominant_source_tier
from app.agent.supervisor.types import TieredEnvelope


def test_dominant_tier_ignores_empty_feishu_call():
    envs = [
        TieredEnvelope(
            step_id="a",
            worker="published",
            tool="ask.published",
            ok=True,
            tier="published",
            text="编辑部本周跟进了破壳",
            payload={"n_hits": 2, "materials": "编辑部：破壳"},
        ),
        TieredEnvelope(
            step_id="b",
            worker="feishu",
            tool="feishu.search",
            ok=True,
            tier="feishu_live",
            text="飞书 doc 这边这轮没查到相关结果。",
            payload={"empty": True, "n_hits": 0},
        ),
    ]
    assert dominant_source_tier(envs, ["ask.published", "feishu.search"]) == "published"


def test_dominant_tier_pure_crm():
    envs = [
        TieredEnvelope(
            step_id="c",
            worker="crm",
            tool="crm.search",
            ok=True,
            tier="crm_prior",
            text="Akshay：已视频通话",
            payload={"n_hits": 1, "source_tier": "crm_prior"},
        ),
    ]
    assert dominant_source_tier(envs, ["crm.search"]) == "crm_prior"


def test_dominant_tier_all_empty_falls_back_tools():
    envs = [
        TieredEnvelope(
            step_id="a",
            worker="published",
            tool="ask.published",
            ok=True,
            tier="published",
            text="未在已上线周报中找到与问题直接相关的记录。",
            payload={"empty": True, "n_hits": 0},
            need_replan=True,
            replan_reason="empty_result",
        ),
    ]
    assert dominant_source_tier(envs, ["feishu.search"]) == "feishu_live"


def test_orchestrated_true_empty_gets_no_hit_ux():
    from app.agent.feishu_reply import format_display_text
    from app.agent.models import AgentAnswer

    ans = AgentAnswer(
        text="未在已上线周报中找到与问题直接相关的记录。",
        intent="ask_published",
        context={},
        trace={"orchestrator": {"band": "simple"}, "source_tier": "published"},
        evidence_refs=[],
    )
    text = format_display_text(
        ans,
        payload={
            "orchestrated": True,
            "supervised": True,
            "source_tier": "published",
            "empty": True,
            "n_hits": 0,
            "columns": {},
        },
    )
    assert "这期周报里我没找到能直接回答的内容" in text
