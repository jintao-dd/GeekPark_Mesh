"""LLM sampling overrides (push determinism, etc.)."""
from __future__ import annotations

import contextvars
import os
from typing import Any

_PUSH_DET = contextvars.ContextVar("mesh_llm_push_det", default=False)


def set_push_deterministic(enabled: bool = True):
    return _PUSH_DET.set(bool(enabled))


def reset_push_deterministic(token) -> None:
    _PUSH_DET.reset(token)


def is_push_deterministic() -> bool:
    return bool(_PUSH_DET.get())


def request_sampling_fields() -> dict[str, Any]:
    """Merge into provider chat payload. Push 强制 temperature=0。"""
    if _PUSH_DET.get():
        return {"temperature": 0}
    raw = (os.environ.get("MESH_LLM_TEMPERATURE") or "").strip()
    if not raw:
        return {}
    try:
        return {"temperature": float(raw)}
    except ValueError:
        return {}
