"""Open API Key 鉴权：环境变量 + 后台 DB（可停用）。

环境变量 MESH_OPEN_API_KEYS（逗号分隔，兼容旧部署）：
  secret
  secret:label
  secret:label|备注

后台「开放 API」页可新建 / 停用 / 改备注 / 删除 Key（只存 sha256，明文创建时展示；env Key 备注仍改 .env）。
未配置任何可用 key（env 空且 DB 无启用）→ 接口关闭（503）。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any

_log = logging.getLogger("mesh.open_api.keys")

_LABEL_RE = re.compile(r"^[\w.\-]{1,64}$", re.UNICODE)


@dataclass(frozen=True)
class OpenApiPrincipal:
    """一次成功鉴权后的调用方身份（用于审计/限流/后台展示）。"""

    key_id: str
    label: str
    note: str = ""


@dataclass(frozen=True)
class _KeyRow:
    label: str
    note: str


def _parse_entry(part: str) -> tuple[str, str, str] | None:
    """→ (secret, label, note) 或 None。"""
    part = (part or "").strip()
    if not part:
        return None
    if ":" not in part:
        secret, rest = part, ""
    else:
        secret, rest = part.split(":", 1)
        secret, rest = secret.strip(), rest.strip()
    if not secret:
        return None
    note = ""
    label = rest
    if "|" in rest:
        label, note = rest.split("|", 1)
        label, note = label.strip(), note.strip()
    if not label:
        label = "key_" + hashlib.sha256(secret.encode()).hexdigest()[:8]
    return secret, label, note


def _parse_keys(raw: str) -> dict[str, _KeyRow]:
    out: dict[str, _KeyRow] = {}
    for part in (raw or "").split(","):
        parsed = _parse_entry(part)
        if not parsed:
            continue
        secret, label, note = parsed
        out[secret] = _KeyRow(label=label, note=note)
    return out


def configured_keys() -> dict[str, str]:
    """兼容旧调用：secret → label（仅 env）。"""
    return {s: row.label for s, row in _parse_keys(os.environ.get("MESH_OPEN_API_KEYS") or "").items()}


def configured_key_rows() -> dict[str, _KeyRow]:
    return _parse_keys(os.environ.get("MESH_OPEN_API_KEYS") or "")


def _hash_secret(secret: str) -> str:
    return hashlib.sha256((secret or "").encode("utf-8")).hexdigest()


def _key_id_from_secret(secret: str) -> str:
    return _hash_secret(secret)[:12]


def _key_id_from_hash(key_hash: str) -> str:
    return (key_hash or "")[:12]


def _safe_ddl(con, sql: str, *, pg: bool) -> None:
    if pg:
        try:
            con.execute("SAVEPOINT open_api_keys_ddl")
        except Exception:
            pass
    try:
        con.execute(sql)
        if pg:
            con.execute("RELEASE SAVEPOINT open_api_keys_ddl")
    except Exception as e:
        _log.debug("open_api_keys ddl: %s | %s", e, sql[:80])
        if pg:
            try:
                con.execute("ROLLBACK TO SAVEPOINT open_api_keys_ddl")
            except Exception:
                pass


def _add_column_if_missing(con, table: str, col: str, decl: str, *, pg: bool) -> None:
    if pg:
        try:
            exists = bool(
                con.execute(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name=%s AND column_name=%s",
                    (table, col),
                ).fetchone()
            )
        except Exception:
            exists = False
        if not exists:
            _safe_ddl(
                con,
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {decl}",
                pg=pg,
            )
        return
    try:
        cols = {
            (r["name"] if hasattr(r, "keys") else r[1])
            for r in con.execute(f"PRAGMA table_info({table})")
        }
    except Exception:
        return
    if col in cols:
        return
    _safe_ddl(con, f"ALTER TABLE {table} ADD COLUMN {col} {decl}", pg=pg)


def ensure_schema(con) -> None:
    pg = getattr(con, "dialect", "sqlite") == "postgresql"
    pk = "SERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY"
    # secret：后台可再显示的明文（仅 owner 页；内部运维工具）
    ddl = f"""CREATE TABLE IF NOT EXISTS open_api_keys(
      id {pk},
      key_hash TEXT UNIQUE NOT NULL,
      key_prefix TEXT NOT NULL,
      secret TEXT DEFAULT '',
      label TEXT NOT NULL,
      note TEXT DEFAULT '',
      enabled INTEGER DEFAULT 1,
      created_at TEXT,
      created_by TEXT DEFAULT '',
      revoked_at TEXT DEFAULT ''
    )"""
    _safe_ddl(con, ddl, pg=pg)
    _add_column_if_missing(con, "open_api_keys", "secret", "TEXT DEFAULT ''", pg=pg)
    _safe_ddl(
        con,
        "CREATE INDEX IF NOT EXISTS idx_open_api_keys_enabled ON open_api_keys(enabled)",
        pg=pg,
    )
    _safe_ddl(
        con,
        "CREATE INDEX IF NOT EXISTS idx_open_api_keys_label ON open_api_keys(label)",
        pg=pg,
    )


def _db_enabled_rows(con) -> list[dict[str, Any]]:
    ensure_schema(con)
    try:
        rows = con.execute(
            "SELECT id, key_hash, key_prefix, label, note, enabled, created_at, "
            "created_by, revoked_at FROM open_api_keys WHERE enabled=1"
        ).fetchall()
    except Exception as e:
        _log.debug("open_api_keys list enabled skip: %s", e)
        return []
    return [dict(r) for r in rows]


def open_api_enabled() -> bool:
    if configured_key_rows():
        return True
    try:
        from .. import db

        con = db.connect()
        try:
            rows = _db_enabled_rows(con)
            return bool(rows)
        finally:
            con.close()
    except Exception:
        return False


def resolve_api_key(raw_key: str | None, con=None) -> OpenApiPrincipal | None:
    key = (raw_key or "").strip()
    if not key:
        return None
    # 1) env
    rows = configured_key_rows()
    for secret, row in rows.items():
        if hmac.compare_digest(secret, key):
            return OpenApiPrincipal(
                key_id=_key_id_from_secret(secret),
                label=row.label,
                note=row.note or "",
            )
    # 2) DB（hash 比对）
    own = con is None
    try:
        if own:
            from .. import db

            con = db.connect()
        digest = _hash_secret(key)
        for r in _db_enabled_rows(con):
            stored = str(r.get("key_hash") or "")
            if stored and hmac.compare_digest(stored, digest):
                return OpenApiPrincipal(
                    key_id=_key_id_from_hash(stored),
                    label=str(r.get("label") or "open"),
                    note=str(r.get("note") or ""),
                )
    except Exception as e:
        _log.debug("resolve_api_key db skip: %s", e)
    finally:
        if own and con is not None:
            try:
                con.close()
            except Exception:
                pass
    return None


def extract_bearer_or_header(
    authorization: str | None, x_mesh_api_key: str | None
) -> str:
    """优先 Authorization: Bearer；其次 X-Mesh-Api-Key。"""
    auth = (authorization or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (x_mesh_api_key or "").strip()


def valid_label(label: str) -> bool:
    return bool(_LABEL_RE.match((label or "").strip()))


def create_key(
    con,
    *,
    label: str,
    note: str = "",
    created_by: str = "",
) -> tuple[bool, str, str, int | None]:
    """新建 DB Key。成功 (True, secret, "", id)；失败 (False, "", err, None)。"""
    ensure_schema(con)
    lab = (label or "").strip()
    if not valid_label(lab):
        return False, "", "label 仅限 1～64 位字母数字._-（可用中文备注写在 note）", None
    note_s = (note or "").strip()[:200]
    secret = secrets.token_urlsafe(32)
    key_hash = _hash_secret(secret)
    prefix = secret[:8] + "…"
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        con.execute(
            "INSERT INTO open_api_keys(key_hash, key_prefix, secret, label, note, enabled, "
            "created_at, created_by, revoked_at) VALUES (?,?,?,?,?,1,?,?, '')",
            (key_hash, prefix, secret, lab, note_s, now, (created_by or "")[:80]),
        )
    except Exception as e:
        msg = str(e)
        if "unique" in msg.lower() or "duplicate" in msg.lower():
            return False, "", "Key 冲突，请重试", None
        return False, "", f"写入失败：{msg[:200]}", None
    row = con.execute(
        "SELECT id FROM open_api_keys WHERE key_hash=?", (key_hash,)
    ).fetchone()
    kid = int(dict(row)["id"]) if row else None
    return True, secret, "", kid


def _parse_key_id(key_id: int | str) -> int | None:
    try:
        return int(key_id)
    except (TypeError, ValueError):
        return None


def revoke_key(con, key_id: int) -> tuple[bool, str]:
    ensure_schema(con)
    kid = _parse_key_id(key_id)
    if kid is None:
        return False, "无效 id"
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    cur = con.execute(
        "UPDATE open_api_keys SET enabled=0, revoked_at=? WHERE id=? AND enabled=1",
        (now, kid),
    )
    n = getattr(cur, "rowcount", None)
    if n == 0:
        return False, "未找到可停用的 Key（可能已停用）"
    return True, ""


def enable_key(con, key_id: int) -> tuple[bool, str]:
    ensure_schema(con)
    kid = _parse_key_id(key_id)
    if kid is None:
        return False, "无效 id"
    cur = con.execute(
        "UPDATE open_api_keys SET enabled=1, revoked_at='' WHERE id=? AND enabled=0",
        (kid,),
    )
    n = getattr(cur, "rowcount", None)
    if n == 0:
        return False, "未找到可启用的 Key（可能已是启用）"
    return True, ""


def delete_key(con, key_id: int) -> tuple[bool, str]:
    """物理删除 DB Key（不可恢复）。"""
    ensure_schema(con)
    kid = _parse_key_id(key_id)
    if kid is None:
        return False, "无效 id"
    cur = con.execute("DELETE FROM open_api_keys WHERE id=?", (kid,))
    n = getattr(cur, "rowcount", None)
    if n == 0:
        return False, "未找到该 Key"
    return True, ""


def update_note(con, key_id: int, note: str = "") -> tuple[bool, str]:
    """更新 DB Key 备注（env Key 不在本表，请改 MESH_OPEN_API_KEYS）。"""
    ensure_schema(con)
    kid = _parse_key_id(key_id)
    if kid is None:
        return False, "无效 id"
    note_s = (note or "").strip()[:200]
    cur = con.execute(
        "UPDATE open_api_keys SET note=? WHERE id=?",
        (note_s, kid),
    )
    n = getattr(cur, "rowcount", None)
    if n == 0:
        return False, "未找到该 Key（env Key 请改 .env）"
    return True, ""


def reveal_secret(con, key_id: int) -> tuple[bool, str, str]:
    """取回明文。成功 (True, secret, "")；失败 (False, "", err)。"""
    ensure_schema(con)
    kid = _parse_key_id(key_id)
    if kid is None:
        return False, "", "无效 id"
    row = con.execute(
        "SELECT secret FROM open_api_keys WHERE id=?", (kid,)
    ).fetchone()
    if not row:
        return False, "", "未找到该 Key"
    secret = str(dict(row).get("secret") or "").strip()
    if not secret:
        return False, "", "该 Key 创建时未保存明文，无法再显示（请删掉重建）"
    return True, secret, ""


def list_keys_for_admin(con) -> list[dict[str, Any]]:
    """env + DB 合并列表。DB 行带 has_secret；明文不默认下发。"""
    out: list[dict[str, Any]] = []
    for secret, row in configured_key_rows().items():
        out.append(
            {
                "id": None,
                "source": "env",
                "key_id": _key_id_from_secret(secret),
                "key_prefix": (secret[:8] + "…") if len(secret) >= 8 else "••••",
                "label": row.label,
                "note": row.note or "",
                "enabled": True,
                "created_at": "",
                "created_by": ".env",
                "revoked_at": "",
                "has_secret": True,
                "secret": secret,  # env 本身就在服务器明文；页面按需展示
            }
        )
    ensure_schema(con)
    try:
        rows = con.execute(
            "SELECT id, key_hash, key_prefix, secret, label, note, enabled, created_at, "
            "created_by, revoked_at FROM open_api_keys ORDER BY id DESC"
        ).fetchall()
    except Exception as e:
        _log.debug("list_keys_for_admin: %s", e)
        rows = []
    for r in rows:
        d = dict(r)
        sec = str(d.get("secret") or "").strip()
        out.append(
            {
                "id": d.get("id"),
                "source": "db",
                "key_id": _key_id_from_hash(str(d.get("key_hash") or "")),
                "key_prefix": d.get("key_prefix") or "••••",
                "label": d.get("label") or "",
                "note": d.get("note") or "",
                "enabled": bool(int(d.get("enabled") or 0)),
                "created_at": d.get("created_at") or "",
                "created_by": d.get("created_by") or "",
                "revoked_at": d.get("revoked_at") or "",
                "has_secret": bool(sec),
                "secret": sec,
            }
        )
    return out


def usage_by_principal(con, *, days: int = 7) -> list[dict[str, Any]]:
    """按 Open principal（session_id=open:<label>）汇总调用。"""
    import datetime as _dt
    from urllib.parse import quote

    from .. import qa_log

    d = max(1, min(90, int(days or 7)))
    try:
        qa_log.ensure_schema(con)
    except Exception:
        pass
    # 与 qa_log.stats 同口径：Python cutoff 字符串比较（兼容 SQLite / PG）
    cutoff = (_dt.datetime.now() - _dt.timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
    sql = """
        SELECT session_id,
               COUNT(*) AS n,
               SUM(CASE WHEN COALESCE(error,'') <> '' THEN 1 ELSE 0 END) AS n_err,
               MAX(created_at) AS last_at,
               MAX(channel) AS channel_sample
        FROM agent_qa_log
        WHERE (source = 'open' OR channel IN ('open_api','open_mcp'))
          AND created_at >= ?
        GROUP BY session_id
        ORDER BY n DESC
        LIMIT 100
        """
    try:
        rows = con.execute(sql, (cutoff,)).fetchall()
    except Exception as e:
        _log.debug("usage_by_principal: %s", e)
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        drow = dict(r)
        sid = str(drow.get("session_id") or "")
        label = sid[5:] if sid.startswith("open:") else (sid or "unknown")
        prin = label or "unknown"
        out.append(
            {
                "principal": prin,
                "session_id": sid,
                "n": int(drow.get("n") or 0),
                "n_err": int(drow.get("n_err") or 0),
                "last_at": drow.get("last_at") or "",
                "channel_sample": drow.get("channel_sample") or "",
                "qa_href": f"/admin/qa?source=open&q={quote(prin)}",
            }
        )
    return out
