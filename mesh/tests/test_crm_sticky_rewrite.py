"""CRM 会话粘性：短追问承接上轮 Takes 话题。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import conversation as conv
from app.agent.session_state import SessionContextState


def test_sticky_rewrite_detail_followup():
    st = SessionContextState(
        last_query="思琪一共沟通了多少人",
        last_intent="crm_search",
        last_source_family="crm",
    )
    out, meta = conv.sticky_rewrite("有详细记录吗", st)
    assert meta.get("sticky") is True
    assert "Takes" in out
    assert "思琪" in out or "沟通" in out


def test_sticky_rewrite_noop_without_crm_session():
    st = SessionContextState(last_query="英文站发了什么", last_source_family="published")
    # 「有详细记录吗」仅 CRM 粘性形态；周报侧用「详细一点」等
    out, meta = conv.sticky_rewrite("有详细记录吗", st)
    assert meta.get("sticky") is False
    assert out == "有详细记录吗"


def test_sticky_rewrite_published_followup():
    st = SessionContextState(
        last_query="英文站最近发了什么",
        last_intent="ask_published",
        last_source_family="published",
        active_entities=["英文站"],
    )
    out, meta = conv.sticky_rewrite("详细一点", st)
    assert meta.get("sticky") is True
    assert meta.get("reason") == "published_followup"
    assert "英文站" in out


def test_update_state_sets_crm_source_family():
    st = SessionContextState()
    route = conv.RouteDecision(route="list", intent="crm_search")
    conv.update_state_after_turn(
        st,
        route=route,
        user_text="思琪沟通了多少人",
        answer_text="42 人",
        intent="crm_search",
        source_family="crm",
    )
    assert st.last_source_family == "crm"
    assert st.last_topic_frame == "contact"
    assert st.conversation_mode == "enterprise"


def test_followup_route_crm_detail():
    st = SessionContextState(
        last_query="思琪一共沟通了多少人",
        last_intent="crm_search",
        last_source_family="crm",
        active_entities=["思琪"],
    )
    d = conv._try_followup("有详细记录吗", st)
    assert d is not None
    assert d.intent == "crm_search"
    assert d.route == "followup"
    assert "Takes" in (d.rewritten_query or "")
