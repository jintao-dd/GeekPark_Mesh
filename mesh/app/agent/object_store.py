"""对象存储：群聊媒体归档到七牛（frontier）。

小文件走表单直传；视频/大文件走分片（mkblk + mkfile），带重试。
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

# frontier-1 在华北 z1；可用 MESH_QINIU_UPLOAD_HOST 覆盖
_DEFAULT_UPLOAD_HOST = "https://up-z1.qiniup.com"
_DEFAULT_BLOCK = 4 * 1024 * 1024  # 七牛块大小 4MiB
_DEFAULT_THRESHOLD = 4 * 1024 * 1024


def _upload_host() -> str:
    return (
        (os.environ.get("MESH_QINIU_UPLOAD_HOST") or "").strip().rstrip("/")
        or _DEFAULT_UPLOAD_HOST
    )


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


def _int_env(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except Exception:
        return default


def _chunk_threshold() -> int:
    return _int_env("MESH_QINIU_CHUNK_THRESHOLD", _DEFAULT_THRESHOLD)


def _block_size() -> int:
    # 七牛要求块 ≤ 4MiB；允许更小便于测试
    return min(_DEFAULT_BLOCK, _int_env("MESH_QINIU_BLOCK_SIZE", _DEFAULT_BLOCK))


def _upload_retries() -> int:
    return min(8, _int_env("MESH_QINIU_UPLOAD_RETRIES", 3))


def _urlsafe_b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("utf-8")


def _upload_token(*, bucket: str, key: str, ak: str, sk: str, expires_sec: int = 7200) -> str:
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


def _normalize_upload_host(host: str | None) -> str:
    h = (host or "").strip().rstrip("/")
    if not h:
        return _upload_host()
    if h.startswith("http://") or h.startswith("https://"):
        return h
    return "https://" + h


def _should_resumable(data: bytes, mime: str) -> bool:
    m = (mime or "").split(";")[0].strip().lower()
    if m.startswith("video/"):
        return True
    return len(data) >= _chunk_threshold()


def _request_with_retries(
    method: str,
    url: str,
    *,
    retries: int,
    sleep_base: float = 0.6,
    **kwargs: Any,
) -> requests.Response:
    last_err: Exception | None = None
    n = max(1, int(retries))
    for i in range(n):
        try:
            r = requests.request(method, url, **kwargs)
            # 5xx / 408 / 429 重试；4xx 其它直接返回
            if r.status_code in (408, 429) or r.status_code >= 500:
                raise RuntimeError(f"qiniu_http_{r.status_code}:{r.text[:160]}")
            return r
        except Exception as e:
            last_err = e
            if i + 1 >= n:
                break
            time.sleep(sleep_base * (2**i))
            log.warning("qiniu upload retry %s/%s url=%s err=%s", i + 1, n, url[:80], e)
    raise RuntimeError(f"qiniu_upload_retries_exhausted:{last_err}")


def _upload_form(data: bytes, *, key: str, mime: str, token: str) -> None:
    files = {"file": (key.split("/")[-1] or "blob", data, mime or "application/octet-stream")}
    form = {"token": token, "key": key}
    r = _request_with_retries(
        "POST",
        _upload_host(),
        retries=_upload_retries(),
        data=form,
        files=files,
        timeout=120,
    )
    if r.status_code >= 400:
        raise RuntimeError(f"qiniu_form_http_{r.status_code}:{r.text[:200]}")
    try:
        body = r.json() if r.content else {}
    except Exception:
        body = {}
    if isinstance(body, dict) and body.get("error"):
        raise RuntimeError(f"qiniu_form_error:{body.get('error')}")


def _upload_resumable(data: bytes, *, key: str, mime: str, token: str) -> None:
    """七牛分片：mkblk → mkfile，块默认 4MiB。"""
    host = _upload_host()
    block = _block_size()
    retries = _upload_retries()
    size = len(data)
    ctxs: list[str] = []
    offset = 0
    while offset < size:
        chunk = data[offset : offset + block]
        chunk_len = len(chunk)
        url = f"{host}/mkblk/{chunk_len}"
        r = _request_with_retries(
            "POST",
            url,
            retries=retries,
            data=chunk,
            headers={
                "Authorization": f"UpToken {token}",
                "Content-Type": "application/octet-stream",
            },
            timeout=180,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"qiniu_mkblk_http_{r.status_code}:{r.text[:200]}")
        try:
            body = r.json() if r.content else {}
        except Exception:
            body = {}
        if not isinstance(body, dict) or not body.get("ctx"):
            raise RuntimeError(f"qiniu_mkblk_no_ctx:{str(body)[:200]}")
        ctxs.append(str(body["ctx"]))
        if body.get("host"):
            # 响应 host 可能指回错误大区；仅接受同区或显式配置
            cand = _normalize_upload_host(str(body.get("host") or ""))
            if "up-z1" in cand or cand.rstrip("/") == host.rstrip("/"):
                host = cand
        offset += chunk_len

    enc_key = _urlsafe_b64(key.encode("utf-8"))
    enc_mime = _urlsafe_b64((mime or "application/octet-stream").encode("utf-8"))
    mkfile_url = f"{host}/mkfile/{size}/key/{enc_key}/mimeType/{enc_mime}"
    r = _request_with_retries(
        "POST",
        mkfile_url,
        retries=retries,
        data=",".join(ctxs).encode("utf-8"),
        headers={
            "Authorization": f"UpToken {token}",
            "Content-Type": "text/plain",
        },
        timeout=180,
    )
    if r.status_code >= 400:
        raise RuntimeError(f"qiniu_mkfile_http_{r.status_code}:{r.text[:200]}")
    try:
        body = r.json() if r.content else {}
    except Exception:
        body = {}
    if isinstance(body, dict) and body.get("error"):
        raise RuntimeError(f"qiniu_mkfile_error:{body.get('error')}")


def upload_bytes(
    data: bytes,
    *,
    key: str,
    mime: str = "application/octet-stream",
    force_resumable: bool = False,
) -> str:
    """上传二进制到七牛，返回公网 URL。视频/大文件自动分片。"""
    if not data:
        raise ValueError("empty_upload")
    if not qiniu_configured():
        raise RuntimeError("qiniu_not_configured")
    cfg = _cfg()
    # 大文件给更长 token
    expires = 7200 if (force_resumable or _should_resumable(data, mime)) else 3600
    token = _upload_token(
        bucket=cfg["bucket"], key=key, ak=cfg["ak"], sk=cfg["sk"], expires_sec=expires
    )
    use_resumable = force_resumable or _should_resumable(data, mime)
    if use_resumable:
        log.info(
            "qiniu resumable upload key=%s bytes=%s mime=%s blocks~%s",
            key[:80],
            len(data),
            mime,
            max(1, (len(data) + _block_size() - 1) // _block_size()),
        )
        _upload_resumable(data, key=key, mime=mime, token=token)
    else:
        _upload_form(data, key=key, mime=mime, token=token)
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
        "chunk_threshold": _chunk_threshold(),
        "block_size": _block_size(),
        "upload_retries": _upload_retries(),
        "upload_host": _upload_host(),
    }
