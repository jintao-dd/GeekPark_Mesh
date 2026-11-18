"""团队对外称呼清洗。

约定：禁止稿面出现「GP团队 / GP 团队」；统一写「Global Partnership 团队」。
「GP 工作周报」等文件/来源名不在此列（不含「团队」二字）。
"""
from __future__ import annotations

import re
from typing import Any

GP_TEAM_CANON = "Global Partnership 团队"

# 「GP团队」「GP 团队」「GP　团队」等 → 全称；不碰「GP工作周报」「破壳GP」
_GP_TEAM_RE = re.compile(r"GP\s*团队")

# 整段恰好是短称时（团队芯片）
_GP_TEAM_EXACT = {
    "GP",
    "GP团队",
    "GP 团队",
    "Global Partnership",
    "Global Parknership",  # 常见笔误
    "Global Parknership 团队",
}


def scrub_gp_team_text(text: str) -> str:
    if not text or "GP" not in text and "Parknership" not in text:
        return text
    s = str(text)
    if s.strip() in _GP_TEAM_EXACT:
        return GP_TEAM_CANON
    # 建议归属「→ GP」/「→ GP团队」
    m = re.match(r"^(→|->)\s*(.*)$", s.strip())
    if m:
        rest = scrub_gp_team_text(m.group(2))
        return f"{m.group(1)} {rest}".replace("→  ", "→ ").replace("->  ", "-> ")
    out = _GP_TEAM_RE.sub(GP_TEAM_CANON, s)
    out = out.replace("Global Parknership 团队", GP_TEAM_CANON)
    out = out.replace("Global Parknership", "Global Partnership")
    return out


def scrub_issue_labels(obj: Any) -> Any:
    """递归清洗 issue JSON 中的 GP 团队短称（就地改写并返回同一对象）。"""
    if isinstance(obj, str):
        return scrub_gp_team_text(obj)
    if isinstance(obj, list):
        for i, v in enumerate(obj):
            obj[i] = scrub_issue_labels(v)
        return obj
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            # 内部审计字段不强制改，避免噪音；其余字符串/嵌套都洗
            if str(k).startswith("_") and k not in (
                "_relations_reader",
                "_relations_backlog",
            ):
                continue
            obj[k] = scrub_issue_labels(v)
        return obj
    return obj
