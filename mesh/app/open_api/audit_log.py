"""Open API 全量请求日志（JSONL 文件 + 结构化 logger）。

质量台 /admin/qa 只存摘要；完整 materials 写到这里，便于事后审计。
目录：MESH_OPEN_API_LOG_DIR 或 {MESH_DATA_DIR|data}/logs/open_api/YYYY-MM-DD.jsonl
可用 MESH_OPEN_API_FULL_LOG=0 关闭写文件（仍打一行 info 摘要）。
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

_log = logging.getLogger("mesh.open_api.audit")


def _enabled() -> bool:
    raw = (os.environ.get("MESH_OPEN_API_FULL_LOG") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _log_dir() -> Path:
    override = (os.environ.get("MESH_OPEN_API_LOG_DIR") or "").strip()
    if override:
        return Path(override)
    root = Path(os.environ.get("MESH_DATA_DIR") or os.environ.get("MESH_DB_DIR") or "data")
    return root / "logs" / "open_api"


def write_open_audit(
    *,
    principal_label: str,
    principal_note: str = "",
    key_id: str = "",
    tool: str,
    channel: str,
    question: str,
    result: dict[str, Any] | None,
    latency_ms: float | int | None = None,
    error: str = "",
) -> str | None:
    """写一条完整审计记录。返回写入路径（失败则 None）。"""
    res = result if isinstance(result, dict) else {}
    n = int(res.get("n") or len(res.get("materials") or []) or 0)
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "ts_unix": time.time(),
        "principal": principal_label or "",
        "note": principal_note or "",
        "key_id": key_id or "",
        "tool": tool or "",
        "channel": channel or "",
        "question": question or "",
        "latency_ms": int(latency_ms) if latency_ms is not None else None,
        "error": (error or "")[:500],
        "ok": bool(res.get("ok", not error)),
        "n": n,
        "scope_mode": res.get("scope_mode"),
        "sources": res.get("sources"),
        "params": res.get("params"),
        "result": res,  # 含 materials 全量
    }
    _log.info(
        "open_audit principal=%s note=%s tool=%s n=%s latency_ms=%s q=%s",
        principal_label or "-",
        (principal_note or "-")[:40],
        tool,
        n,
        record["latency_ms"],
        (question or "")[:80],
    )
    if not _enabled():
        return None
    try:
        day = time.strftime("%Y-%m-%d")
        d = _log_dir()
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{day}.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return str(path)
    except Exception as e:
        _log.warning("open_audit write failed: %s", e)
        return None
