"""API Key 鉴权：环境变量 MESH_OPEN_API_KEYS。

格式（逗号分隔）：
  secret
  secret:label
  secret:label|备注

例：
  MESH_OPEN_API_KEYS=xxxx:mesh-try|杜锦涛自测,yyyy:partner-acme|某某公司对接

未配置任何 key → 接口关闭（路由返回 503）。
"""
from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass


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
    """兼容旧调用：secret → label。"""
    return {s: row.label for s, row in _parse_keys(os.environ.get("MESH_OPEN_API_KEYS") or "").items()}


def configured_key_rows() -> dict[str, _KeyRow]:
    return _parse_keys(os.environ.get("MESH_OPEN_API_KEYS") or "")


def open_api_enabled() -> bool:
    return bool(configured_key_rows())


def resolve_api_key(raw_key: str | None) -> OpenApiPrincipal | None:
    key = (raw_key or "").strip()
    if not key:
        return None
    rows = configured_key_rows()
    if not rows:
        return None
    for secret, row in rows.items():
        if hmac.compare_digest(secret, key):
            kid = hashlib.sha256(secret.encode()).hexdigest()[:12]
            return OpenApiPrincipal(key_id=kid, label=row.label, note=row.note or "")
    return None


def extract_bearer_or_header(
    authorization: str | None, x_mesh_api_key: str | None
) -> str:
    """优先 Authorization: Bearer；其次 X-Mesh-Api-Key。"""
    auth = (authorization or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (x_mesh_api_key or "").strip()
