"""群会话按人隔离 + 主队 active_team 每轮刷新。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import session_state as sstore
from app.agent.supervisor import loop as loopmod


def test_group_session_key_isolates_speakers():
    chat = "oc_team_chat"
    a = sstore.session_key_of(
        channel="feishu_group", chat_id=chat, feishu_open_id="ou_editor"
    )
    b = sstore.session_key_of(
        channel="feishu_group", chat_id=chat, feishu_open_id="ou_invest"
    )
    assert a == "grp:oc_team_chat:ou:ou_editor"
    assert b == "grp:oc_team_chat:ou:ou_invest"
    assert a != b
    # 无 open_id 时仍可用群键（兼容）
    assert sstore.session_key_of(channel="feishu_group", chat_id=chat) == "grp:oc_team_chat"


def test_pending_key_stays_group_wide():
    """写确认仍按群，不因会话按人隔离而丢 pending。"""
    pk = sstore.pending_key_of(
        channel="feishu_group", chat_id="oc_x", feishu_open_id="ou_a"
    )
    assert pk == "pend:grp:oc_x"


def test_remember_org_scope_does_not_overwrite_mesh_team():
    session = SimpleNamespace(active_team="编辑部")
    env = SimpleNamespace(
        tool="feishu.search",
        payload={"resource_type": "directory", "keyword": "创新技术"},
    )
    loopmod._remember_org_scope(session, [env])
    assert session.active_team == "编辑部"


def test_remember_org_scope_sets_when_empty():
    session = SimpleNamespace(active_team="")
    env = SimpleNamespace(
        tool="feishu.search",
        payload={"resource_type": "directory", "keyword": "创新技术"},
    )
    loopmod._remember_org_scope(session, [env])
    assert session.active_team == "创新技术"
