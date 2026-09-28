# -*- coding: utf-8 -*-
"""飞书私聊 Agent 灰度闸：未放行用户友好拒绝（可流式上屏）。

默认开启（MESH_AGENT_DM_CANARY=1），仅允许名单内同事进大脑；
MESH_AGENT_DM_CANARY=0 关闭闸门（全员可用）。
名单：MESH_AGENT_DM_ALLOWLIST=杜锦涛,张山山（逗号分隔，可写 display / username / open_id）。
"""
from __future__ import annotations

import os
from typing import Any

# 灰度默认放行：你（杜锦涛）+ 张山山
_DEFAULT_ALLOW = ("杜锦涛", "张山山")


def canary_enabled() -> bool:
    raw = (os.environ.get("MESH_AGENT_DM_CANARY") or "1").strip().lower()
    return raw in ("1", "true", "yes", "on")


def allowlist_tokens() -> list[str]:
    raw = (os.environ.get("MESH_AGENT_DM_ALLOWLIST") or "").strip()
    if not raw:
        return list(_DEFAULT_ALLOW)
    return [x.strip() for x in raw.replace("；", ",").split(",") if x.strip()]


def _tokens_match(token: str, *, display: str, username: str, open_id: str) -> bool:
    t = (token or "").strip()
    if not t:
        return False
    if t == open_id:
        return True
    if t == display or t == username:
        return True
    # 短名：山山 / 锦涛
    if len(t) >= 2 and (t in display or display.endswith(t)):
        return True
    return False


def is_allowed(
    *,
    display: str = "",
    username: str = "",
    open_id: str = "",
) -> bool:
    if not canary_enabled():
        return True
    d = (display or "").strip()
    u = (username or "").strip()
    oid = (open_id or "").strip()
    for tok in allowlist_tokens():
        if _tokens_match(tok, display=d, username=u, open_id=oid):
            return True
    return False


def resolve_user_hints(con, payload: dict[str, Any] | None) -> dict[str, str]:
    """从 payload / users 表取称呼线索。"""
    p = payload or {}
    oid = str(p.get("feishu_open_id") or "").strip()
    display = str(p.get("display") or p.get("sender_name") or "").strip()
    username = ""
    if con is not None and oid:
        try:
            row = con.execute(
                "SELECT display, username FROM users WHERE feishu_open_id=? LIMIT 1",
                (oid,),
            ).fetchone()
            if row:
                display = str(row["display"] or display or "").strip()
                username = str(row["username"] or "").strip()
        except Exception:
            pass
    return {"display": display, "username": username, "open_id": oid}


def friendly_nick(display: str) -> str:
    try:
        from ..push_service import friendly_name

        return friendly_name(display or "") or "同事"
    except Exception:
        d = (display or "").strip()
        if not d:
            return "同事"
        if len(d) >= 3:
            return d[1:]
        return d


def refuse_text(*, display: str = "") -> str:
    nick = friendly_nick(display)
    return (
        f"你好啊👋{nick}，Mesh Agent 技术正在加速灰度测试中，请期待…\n"
        f"有周报相关的事可以先看 What's New；开放后我再陪你聊～"
    )


def maybe_refuse(con, payload: dict[str, Any] | None) -> tuple[bool, str]:
    """若应拦截：返回 (True, 友好拒文)；放行：(False, \"\")."""
    if not canary_enabled():
        return False, ""
    hints = resolve_user_hints(con, payload)
    if is_allowed(
        display=hints["display"],
        username=hints["username"],
        open_id=hints["open_id"],
    ):
        return False, ""
    return True, refuse_text(display=hints["display"])
