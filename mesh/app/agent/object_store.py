"""对象存储：群聊媒体归档到七牛（frontier）。

密钥仅来自环境变量，禁止写入代码库。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from typing import Any
from urllib.parse import quote

import requests

log = logging.getLogger("mesh.object_store")

_UPLOAD_HOST = "https://upload.qiniup.com"


def qiniu_configured() -> bool:
    return bool(
        (os.environ.get("MESH_QINIU_ACCESS_KEY") or "").strip()
        and (os.environ.get("MESH_QINIU_SECRET_KEY") or "").strip()
        and (os.environ.get("MESH_QINIU_BUCKET") or "").strip()
    )


def media_archive_enabled() -> bool:
    """直播消息是否归档媒体。有密钥时默认开；MESH_FEISHU_MEDIA_ARCHIVE=0 可关。"""
    flag = (os.environ.get("MESH_FEISHU_MEDIA_ARCHIVE") or "").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    if flag in ("1", "true", "yes", "on"):
        return True
    return qiniu_configured()


def media_archive_history_enabled() -> bool:
    """历史回填是否归档。默认关，避免刷爆。"""
    flag = (os.environ.get("MESH_FEISHU_MEDIA_ARCHIVE_HISTORY") or "0").strip().lower()
    return flag in ("1", "true", "yes", "on") and qiniu_configured()


def _cfg() -> dict[str, str]:
    return {
        "ak": (os.environ.get("MESH_QINIU_ACCESS_KEY") or "").strip(),
        "sk": (os.environ.get("MESH_QINIU_SECRET_KEY") or "").strip(),
        "bucket": (os.environ.get("MESH_QINIU_BUCKET") or "frontier-1").strip(),
        "domain": (os.environ.get("MESH_QINIU_DOMAIN") or "https://frontier.geekpark.net")
        .strip()
        .rstrip("/"),
        "prefix": (os.environ.get("MESH_QINIU_PREFIX") or "Most/mesh-feishu/").strip().lstrip("/"),
    }


def _urlsafe_b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("utf-8")


def _upload_token(*, bucket: str, key: str, ak: str, sk: str, expires_sec: int = 3600) -> str:
    deadline = int(time.time()) + max(60, int(expires_sec))
    policy = json.dumps(
        {"scope": f"{bucket}:{key}", "deadline": deadline},
        separators=(",", ":"),
        ensure_ascii=False,
    )
    encoded = _urlsafe_b64(policy.encode("utf-8"))
    sign = hmac.new(sk.encode("utf-8"), encoded.encode("utf-8"), hashlib.sha1).digest()
    return f"{ak}:{_urlsafe_b64(sign)}:{encoded}"


def _safe_segment(s: str, *, max_len: int = 48) -> str:
    t = re.sub(r"[^A-Za-z0-9._-]+", "_", (s or "").strip())[:max_len]
    return t or "x"


def _ext_for(mime: str, mtype: str) -> str:
    m = (mime or "").split(";")[0].strip().lower()
    mapping = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/bmp": ".bmp",
        "video/mp4": ".mp4",
        "audio/mpeg": ".mp3",
        "audio/ogg": ".ogg",
        "application/pdf": ".pdf",
    }
    if m in mapping:
        return mapping[m]
    mt = (mtype or "").lower()
    if mt == "image":
        return ".jpg"
    if mt == "media":
        return ".mp4"
    if mt == "audio":
        return ".mp3"
    return ""


def build_object_key(
    *,
    chat_id: str,
    message_id: str,
    media_key: str,
    mtype: str = "image",
    file_name: str = "",
    mime: str = "",
) -> str:
    cfg = _cfg()
    prefix = cfg["prefix"]
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    ext = ""
    fn = (file_name or "").strip()
    if "." in fn:
        ext = "." + fn.rsplit(".", 1)[-1].lower()[:8]
        if not re.match(r"^\.[A-Za-z0-9]+$", ext):
            ext = ""
    if not ext:
        ext = _ext_for(mime, mtype)
    leaf = _safe_segment(media_key or "media", max_len=40) + ext
    return (
        f"{prefix}{_safe_segment(chat_id, max_len=32)}/"
        f"{_safe_segment(message_id, max_len=40)}/{leaf}"
    )


def upload_bytes(
    data: bytes,
    *,
    key: str,
    mime: str = "application/octet-stream",
) -> str:
    """上传二进制到七牛，返回公网 URL。"""
    if not data:
        raise ValueError("empty_upload")
    if not qiniu_configured():
        raise RuntimeError("qiniu_not_configured")
    cfg = _cfg()
    token = _upload_token(bucket=cfg["bucket"], key=key, ak=cfg["ak"], sk=cfg["sk"])
    files = {"file": (key.split("/")[-1] or "blob", data, mime or "application/octet-stream")}
    form = {"token": token, "key": key}
    r = requests.post(_UPLOAD_HOST, data=form, files=files, timeout=120)
    if r.status_code >= 400:
        raise RuntimeError(f"qiniu_upload_http_{r.status_code}:{r.text[:200]}")
    try:
        body = r.json() if r.content else {}
    except Exception:
        body = {}
    if isinstance(body, dict) and body.get("error"):
        raise RuntimeError(f"qiniu_upload_error:{body.get('error')}")
    return f"{cfg['domain']}/{quote(key, safe='/')}"


def public_url_for_key(key: str) -> str:
    cfg = _cfg()
    return f"{cfg['domain']}/{quote((key or '').lstrip('/'), safe='/')}"


def archive_status() -> dict[str, Any]:
    cfg = _cfg()
    return {
        "configured": qiniu_configured(),
        "archive_live": media_archive_enabled(),
        "archive_history": media_archive_history_enabled(),
        "bucket": cfg["bucket"] if qiniu_configured() else "",
        "domain": cfg["domain"] if qiniu_configured() else "",
        "prefix": cfg["prefix"],
    }
