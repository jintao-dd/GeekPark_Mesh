# -*- coding: utf-8 -*-
from __future__ import annotations

import os

import pytest

from app.agent import dm_canary
from app import push_service


def test_normalize_audience_multi_teams():
    n = push_service._normalize_audience(
        {"kind": "team", "teams": ["编辑部", "社群", "编辑部"]}
    )
    assert n["kind"] == "team"
    assert n["teams"] == ["编辑部", "社群"]
    assert n["team"] == ""  # 多部门时单字段留空
    # 兼容旧单字段
    n2 = push_service._normalize_audience({"kind": "team", "team": "商业化团队"})
    assert n2["teams"] == ["商业化团队"]
    assert n2["team"] == "商业化团队"


def test_dm_canary_allowlist(monkeypatch):
    monkeypatch.setenv("MESH_AGENT_DM_CANARY", "1")
    monkeypatch.setenv("MESH_AGENT_DM_ALLOWLIST", "杜锦涛,张山山")
    assert dm_canary.is_allowed(display="杜锦涛", open_id="ou_x") is True
    assert dm_canary.is_allowed(display="张山山", open_id="ou_y") is True
    assert dm_canary.is_allowed(display="山总", open_id="") is False
    assert dm_canary.is_allowed(display="某同事", open_id="ou_z") is False
    text = dm_canary.refuse_text(display="张三丰")
    assert "你好啊👋" in text
    assert "三丰" in text or "张三丰" in text
    assert "灰度" in text


def test_dm_canary_off(monkeypatch):
    monkeypatch.setenv("MESH_AGENT_DM_CANARY", "0")
    assert dm_canary.is_allowed(display="路人甲") is True


def test_dm_canary_maybe_refuse(monkeypatch):
    monkeypatch.setenv("MESH_AGENT_DM_CANARY", "1")
    monkeypatch.setenv("MESH_AGENT_DM_ALLOWLIST", "杜锦涛,张山山")
    blocked, text = dm_canary.maybe_refuse(
        None, {"feishu_open_id": "ou_other", "display": "测试同事甲"}
    )
    assert blocked is True
    assert "你好啊👋" in text
    assert "Mesh Agent" in text
    ok, empty = dm_canary.maybe_refuse(
        None, {"feishu_open_id": "ou_a", "display": "杜锦涛"}
    )
    assert ok is False
    assert empty == ""
