"""跨 worker 的 Ask 限流（落库滑动窗口计数）。"""
from __future__ import annotations

import os
import time

from . import db

_MAX = int(os.environ.get("MESH_ASK_RATE_PER_MIN", "40") or "40")


def _limit_for(key: str, override: int | None = None) -> int:
    if override is not None:
        return int(override)
    # 对外 Open API 单独桶默认更宽；可用 MESH_OPEN_API_RATE_PER_MIN 覆盖
    if str(key or "").startswith("open:"):
        raw = (os.environ.get("MESH_OPEN_API_RATE_PER_MIN") or "").strip()
        if raw.isdigit():
            return int(raw)
        return 120
    return _MAX


def _ensure(con) -> None:
    dialect = getattr(con, "dialect", "sqlite")
    if dialect == "postgresql":
        con.execute(
            """CREATE TABLE IF NOT EXISTS ask_rate_hits(
              rate_key TEXT NOT NULL,
              hit_at DOUBLE PRECISION NOT NULL
            )"""
        )
    else:
        con.execute(
            """CREATE TABLE IF NOT EXISTS ask_rate_hits(
              rate_key TEXT NOT NULL,
              hit_at REAL NOT NULL
            )"""
        )
    try:
        con.execute("CREATE INDEX IF NOT EXISTS idx_ask_rate_key ON ask_rate_hits(rate_key, hit_at)")
    except Exception:
        pass


def allow(key: str, *, limit: int | None = None) -> bool:
    max_n = _limit_for(key, limit)
    if max_n <= 0:
        return True
    now = time.time()
    window = now - 60.0
    con = db.connect()
    try:
        _ensure(con)
        con.execute("DELETE FROM ask_rate_hits WHERE hit_at < ?", (window,))
        n = con.execute(
            "SELECT COUNT(*) c FROM ask_rate_hits WHERE rate_key=? AND hit_at >= ?",
            (key, window),
        ).fetchone()["c"]
        if int(n or 0) >= max_n:
            with db.write_lock():
                db.commit_retry(con)
            return False
        con.execute("INSERT INTO ask_rate_hits(rate_key, hit_at) VALUES(?,?)", (key, now))
        with db.write_lock():
            db.commit_retry(con)
        return True
    except Exception:
        # 限流表异常时不阻断问答
        return True
    finally:
        con.close()
