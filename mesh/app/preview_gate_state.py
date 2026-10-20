"""预览门禁状态。

产品约定
--------
- 「生成预览」通过后置 ``_preview_gate_ok``，允许上线。
- **人工编辑稿面**（改字、改卡、加标签）是审校正途，**不得**作废 gate、不得拦发布。
- 仅在**结构性变更**（重新挖掘、重抽、重建要点卡等）时作废 gate，须再点「生成预览」。
"""
from __future__ import annotations


def clear_preview_gate(data: dict) -> dict:
    """结构性变更后作废进预览检查标记，上线须重新「生成预览」。"""
    if not isinstance(data, dict):
        return data
    had = bool(
        data.get("_preview_gate_ok")
        or data.get("_preview_gate_at")
        or data.get("_preview_gate_stale")
    )
    data.pop("_preview_gate_ok", None)
    data.pop("_preview_gate_at", None)
    if had:
        data["_preview_gate_stale"] = True
    return data


def edit_invalidates_preview_gate(path: str) -> bool:
    """人工编辑路径是否作废 gate。

    一律否：预览页/素材页双击改字、改关系卡文案、增删标签等都不拦上线。
    结构性作废请走 ``clear_preview_gate``（挖掘 / 重跑预览管线）。
    """
    _ = path
    return False
