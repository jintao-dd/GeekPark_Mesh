"""API Key 鉴权：环境变量 MESH_OPEN_API_KEYS。

格式（逗号分隔）：
  key1
  key1:partner-a,key2:partner-b

未配置任何 key → 接口关闭（一律 401）。
"""
from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class OpenApiPrincipal:
    """一次成功鉴权后的调用方身份（用于审计/限流）。"""

    key_id: str
    label: str


def _parse_keys(raw: str) -> dict[str, str]:
    """secret → label。label 缺省时用 key 指纹前 8 位。"""
    out: dict[str, str] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            secret, label = part.split(":", 1)
            secret, label = secret.strip(), (label.strip() or "")
        else:
            secret, label = part, ""
        if not secret:
            continue
        if not label:
            label = "key_" + hashlib.sha256(secret.encode()).hexdigest()[:8]
        out[secret] = label
    return out


def configured_keys() -> dict[str, str]:
    return _parse_keys(os.environ.get("MESH_OPEN_API_KEYS") or "")


def open_api_enabled() -> bool:
    return bool(configured_keys())


def resolve_api_key(raw_key: str | None) -> OpenApiPrincipal | None:
    key = (raw_key or "").strip()
    if not key:
        return None
    keys = configured_keys()
    if not keys:
        return None
    # 常量时间比对，避免短 key 被时序探测
    for secret, label in keys.items():
        if hmac.compare_digest(secret, key):
            kid = hashlib.sha256(secret.encode()).hexdigest()[:12]
            return OpenApiPrincipal(key_id=kid, label=label)
    return None


def extract_bearer_or_header(
    authorization: str | None, x_mesh_api_key: str | None
) -> str:
    """优先 Authorization: Bearer；其次 X-Mesh-Api-Key。"""
    auth = (authorization or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (x_mesh_api_key or "").strip()
