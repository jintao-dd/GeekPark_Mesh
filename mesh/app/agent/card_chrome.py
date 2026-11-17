"""飞书答卡交互足（快捷追问 / 反馈）灰度。

默认只给自测名单看；测完设 MESH_CARD_CHROME_PUBLIC=1 全员可见。
名单：MESH_CARD_CHROME_ALLOWLIST（逗号分隔 open_id / 显示名），缺省=杜锦涛。
"""
from __future__ import annotations

import os
from typing import Any


def chrome_public() -> bool:
    raw = (os.environ.get("MESH_CARD_CHROME_PUBLIC") or "0").strip().lower()
    return raw in ("1", "true", "yes", "on")


def allowlist_tokens() -> list[str]:
    raw = (os.environ.get("MESH_CARD_CHROME_ALLOWLIST") or "").strip()
    if raw:
        return [x.strip() for x in raw.replace("；", ",").split(",") if x.strip()]
    try:
        from ..presets import PUSH_TEST_DISPLAY, PUSH_TEST_OPEN_ID

        return [PUSH_TEST_OPEN_ID, PUSH_TEST_DISPLAY, "杜锦涛"]
    except Exception:
        return ["ou_fd65363b8ed1e5ddb93dd56e86a35b9b", "杜锦涛"]


def show_card_chrome(*, open_id: str = "", display: str = "") -> bool:
    """是否展示追问按钮 + 反馈区。"""
    if chrome_public():
        return True
    oid = (open_id or "").strip()
    disp = (display or "").strip()
    for tok in allowlist_tokens():
        t = (tok or "").strip()
        if not t:
            continue
        if oid and t == oid:
            return True
        if disp and (t == disp or (len(t) >= 2 and (t in disp or disp.endswith(t)))):
            return True
    return False


def viewer_from_payload(payload: dict[str, Any] | None) -> dict[str, str]:
    p = payload or {}
    return {
        "open_id": str(p.get("feishu_open_id") or "").strip(),
        "display": str(p.get("display") or p.get("sender_name") or "").strip(),
    }
