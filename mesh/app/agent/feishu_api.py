"""飞书 Open API 薄封装：tenant_access_token + 发消息 + 更新卡片。

只做通道，不碰 Agent 大脑。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any

import requests

log = logging.getLogger("mesh.feishu_api")

_TOKEN_LOCK = threading.Lock()
_TOKEN_CACHE: dict[str, Any] = {"token": "", "expires_at": 0.0}

# 复用飞书 API 的 TCP 连接
_FEISHU_SESSION: requests.Session | None = None
_FEISHU_SESSION_LOCK = threading.Lock()


def _feishu_session() -> requests.Session:
    global _FEISHU_SESSION
    if _FEISHU_SESSION is None:
        with _FEISHU_SESSION_LOCK:
            if _FEISHU_SESSION is None:
                _FEISHU_SESSION = requests.Session()
    return _FEISHU_SESSION


def feishu_app_credentials() -> tuple[str, str]:
    app_id = (os.environ.get("FEISHU_APP_ID") or "").strip()
    app_secret = (os.environ.get("FEISHU_APP_SECRET") or "").strip()
    return app_id, app_secret


def bot_reply_enabled() -> bool:
    """默认：有 App 凭证即开启出站；FEISHU_BOT_REPLY=0 可关。"""
    flag = (os.environ.get("FEISHU_BOT_REPLY") or "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    app_id, app_secret = feishu_app_credentials()
    return bool(app_id and app_secret)


_BOT_OID_LOCK = threading.Lock()
_BOT_OPEN_ID_CACHE = ""


def get_bot_open_id(*, force: bool = False) -> str:
    """本应用机器人 open_id（群聊判断是否 @ 本 bot）。

    优先环境变量 FEISHU_BOT_OPEN_ID / MESH_FEISHU_BOT_OPEN_ID；
    否则 GET /open-apis/bot/v3/info/ 并缓存。
    """
    global _BOT_OPEN_ID_CACHE
    env = (
        (os.environ.get("FEISHU_BOT_OPEN_ID") or "").strip()
        or (os.environ.get("MESH_FEISHU_BOT_OPEN_ID") or "").strip()
    )
    if env:
        return env
    with _BOT_OID_LOCK:
        if not force and _BOT_OPEN_ID_CACHE:
            return _BOT_OPEN_ID_CACHE
    try:
        r = _feishu_session().get(
            "https://open.feishu.cn/open-apis/bot/v3/info/",
            headers=_auth_headers(),
            timeout=10,
        )
        data = r.json() if r.content else {}
        if int(data.get("code") or 0) != 0:
            log.warning("feishu bot/v3/info failed: %s", str(data)[:300])
            return ""
        bot = data.get("bot") if isinstance(data.get("bot"), dict) else {}
        oid = str((bot or {}).get("open_id") or data.get("open_id") or "").strip()
        if oid:
            with _BOT_OID_LOCK:
                _BOT_OPEN_ID_CACHE = oid
        return oid
    except Exception as e:
        log.warning("feishu get_bot_open_id error: %s", e)
        return ""


def get_tenant_access_token(*, force: bool = False) -> str:
    app_id, app_secret = feishu_app_credentials()
    if not app_id or not app_secret:
        raise RuntimeError("FEISHU_APP_ID/SECRET missing")
    now = time.time()
    with _TOKEN_LOCK:
        if not force and _TOKEN_CACHE["token"] and now < float(_TOKEN_CACHE["expires_at"]) - 60:
            return str(_TOKEN_CACHE["token"])

    # 在锁外发起 HTTP 请求，避免刷新 token 时阻塞其他飞书 API 调用
    r = _feishu_session().post(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"app_id": app_id, "app_secret": app_secret},
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    if int(data.get("code") or 0) != 0:
        raise RuntimeError(f"tenant_access_token failed: {data}")
    token = str(data.get("tenant_access_token") or "")
    if not token:
        raise RuntimeError(f"tenant_access_token empty: {data}")
    expire = float(data.get("expire") or 7200)

    with _TOKEN_LOCK:
        _TOKEN_CACHE["token"] = token
        _TOKEN_CACHE["expires_at"] = now + expire
        return token


def _auth_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {get_tenant_access_token()}",
        "Content-Type": "application/json; charset=utf-8",
    }


def reply_message(
    *,
    message_id: str,
    msg_type: str,
    content: dict[str, Any] | str,
    uuid: str = "",
) -> dict[str, Any]:
    """POST /open-apis/im/v1/messages/:message_id/reply，回复挂在原消息下。"""
    mid = (message_id or "").strip()
    if not mid:
        raise ValueError("message_id required")
    body_content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    url = f"https://open.feishu.cn/open-apis/im/v1/messages/{mid}/reply"
    payload: dict[str, Any] = {"msg_type": msg_type, "content": body_content}
    if uuid:
        payload["uuid"] = uuid[:50]
    r = _feishu_session().post(url, headers=_auth_headers(), json=payload, timeout=20)
    data = r.json() if r.content else {}
    code = int(data.get("code") or 0)
    if r.status_code >= 400 or code != 0:
        log.warning("feishu reply_message failed status=%s body=%s", r.status_code, str(data)[:400])
        raise FeishuApiError(
            f"feishu reply_message failed: {data or r.text[:300]}",
            code=code,
            data=data,
        )
    return data.get("data") or {}


def send_message(
    *,
    receive_id: str,
    receive_id_type: str,
    msg_type: str,
    content: dict[str, Any] | str,
) -> dict[str, Any]:
    """POST /open-apis/im/v1/messages"""
    rid = (receive_id or "").strip()
    if not rid:
        raise ValueError("receive_id required")
    body_content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    url = f"https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type={receive_id_type}"
    payload = {
        "receive_id": rid,
        "msg_type": msg_type,
        "content": body_content,
    }
    r = _feishu_session().post(url, headers=_auth_headers(), json=payload, timeout=20)
    data = r.json() if r.content else {}
    code = int(data.get("code") or 0)
    if r.status_code >= 400 or code != 0:
        log.warning("feishu send_message failed status=%s body=%s", r.status_code, str(data)[:400])
        raise FeishuApiError(
            f"feishu send_message failed: {data or r.text[:300]}",
            code=code,
            data=data,
        )
    return data.get("data") or {}


def patch_message(*, message_id: str, content: dict[str, Any] | str) -> dict[str, Any]:
    """PATCH /open-apis/im/v1/messages/:message_id （更新 interactive 卡片）"""
    mid = (message_id or "").strip()
    if not mid:
        raise ValueError("message_id required")
    body_content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    url = f"https://open.feishu.cn/open-apis/im/v1/messages/{mid}"
    r = _feishu_session().patch(url, headers=_auth_headers(), json={"content": body_content}, timeout=20)
    data = r.json() if r.content else {}
    code = int(data.get("code") or 0)
    if r.status_code >= 400 or code != 0:
        log.warning("feishu patch_message failed status=%s body=%s", r.status_code, str(data)[:400])
        raise FeishuApiError(
            f"feishu patch_message failed: {data or r.text[:300]}",
            code=code,
            data=data,
        )
    return data.get("data") or data


# def delete_message(*, message_id: str) -> None:
#     """DELETE /open-apis/im/v1/messages/:message_id — 撤回 Bot 自己发送的消息。"""
#     mid = (message_id or "").strip()
#     if not mid:
#         raise ValueError("message_id required")
#     url = f"https://open.feishu.cn/open-apis/im/v1/messages/{mid}"
#     try:
#         _api_json("DELETE", url)
#     except FeishuApiError as e:
#         # 已被删除或超时也视为可接受
#         if e.code in (230110, 230009, 230026):
#             log.debug("delete_message skipped: %s", e)
#             return
#         raise


class FeishuApiError(RuntimeError):
    """带飞书错误码的 API 异常。"""

    def __init__(self, message: str, code: int = 0, data: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = int(code or 0)
        self.data = data or {}


def _api_json(method: str, url: str, *, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    r = _feishu_session().request(method, url, headers=_auth_headers(), json=payload, timeout=20)
    data = r.json() if r.content else {}
    code = int(data.get("code") or 0)
    if r.status_code >= 400 or code != 0:
        raise FeishuApiError(
            f"feishu {method} {url} failed: {data or r.text[:300]}",
            code=code,
            data=data,
        )
    return data


def create_card_entity(card: dict[str, Any]) -> str:
    """POST /open-apis/cardkit/v1/cards → card_id。需 cardkit:card:write。"""
    payload = {
        "type": "card_json",
        "data": json.dumps(card, ensure_ascii=False),
    }
    data = _api_json("POST", "https://open.feishu.cn/open-apis/cardkit/v1/cards", payload=payload)
    card_id = str((data.get("data") or {}).get("card_id") or "").strip()
    if not card_id:
        raise RuntimeError(f"feishu create_card empty id: {data}")
    return card_id


def send_card_entity(
    *,
    receive_id: str,
    receive_id_type: str,
    card_id: str,
) -> dict[str, Any]:
    """用卡片实体 ID 发 interactive 消息。"""
    content = {"type": "card", "data": {"card_id": card_id}}
    return send_message(
        receive_id=receive_id,
        receive_id_type=receive_id_type,
        msg_type="interactive",
        content=content,
    )


class StreamingModeClosedError(FeishuApiError):
    """CardKit 流式会话已关闭（300309）。"""

    def __init__(self, message: str = "streaming mode is closed", data: dict[str, Any] | None = None):
        super().__init__(message, code=300309, data=data or {})


def stream_card_text(
    *,
    card_id: str,
    element_id: str,
    content: str,
    sequence: int,
) -> None:
    """PUT …/elements/:id/content — 全量文本，前缀增量则打字机。"""
    url = (
        f"https://open.feishu.cn/open-apis/cardkit/v1/cards/{card_id}"
        f"/elements/{element_id}/content"
    )
    try:
        _api_json(
            "PUT",
            url,
            payload={
                "content": content if content else " ",
                "sequence": int(sequence),
            },
        )
    except FeishuApiError as e:
        if e.code == 300309:
            raise StreamingModeClosedError(data=e.data) from e
        raise


def update_card_settings(*, card_id: str, settings: dict[str, Any], sequence: int) -> None:
    """PATCH …/cards/:id/settings"""
    url = f"https://open.feishu.cn/open-apis/cardkit/v1/cards/{card_id}/settings"
    try:
        _api_json(
            "PATCH",
            url,
            payload={
                "settings": json.dumps(settings, ensure_ascii=False),
                "sequence": int(sequence),
            },
        )
    except FeishuApiError as e:
        if e.code == 300309:
            # settings 接口理论上不会返回 300309，但统一兜底
            raise StreamingModeClosedError(data=e.data) from e
        raise


def update_card_entity(*, card_id: str, card: dict[str, Any], sequence: int) -> None:
    """PUT …/cards/:id 全量更新实体。"""
    url = f"https://open.feishu.cn/open-apis/cardkit/v1/cards/{card_id}"
    _api_json(
        "PUT",
        url,
        payload={
            "card": {
                "type": "card_json",
                "data": json.dumps(card, ensure_ascii=False),
            },
            "sequence": int(sequence),
        },
    )


class CardSeq:
    """同一 card_id 上严格递增的 sequence。"""

    def __init__(self, start: int = 1):
        self._n = int(start) - 1
        self._lock = threading.Lock()

    def next(self) -> int:
        with self._lock:
            self._n += 1
            return self._n


def cardkit_enabled() -> bool:
    """FEISHU_CARDKIT=0 可关；默认开（失败时业务层回退旧卡）。"""
    flag = (os.environ.get("FEISHU_CARDKIT") or "1").strip().lower()
    return flag not in ("0", "false", "no", "off")


def get_chat(chat_id: str) -> dict[str, Any]:
    """GET /open-apis/im/v1/chats/:chat_id → 群基础信息（name 等）。"""
    cid = (chat_id or "").strip()
    if not cid:
        raise ValueError("chat_id required")
    data = _api_json("GET", f"https://open.feishu.cn/open-apis/im/v1/chats/{cid}")
    return data.get("data") or {}


def list_chat_members(
    chat_id: str,
    *,
    page_size: int = 100,
    page_token: str = "",
) -> dict[str, Any]:
    """GET /open-apis/im/v1/chats/:chat_id/members（open_id）。

    返回 {"items":[{"open_id","name",...}], "page_token", "has_more"}。
    """
    cid = (chat_id or "").strip()
    if not cid:
        raise ValueError("chat_id required")
    params = {
        "member_id_type": "open_id",
        "page_size": max(1, min(int(page_size or 100), 100)),
    }
    if page_token:
        params["page_token"] = page_token
    # _api_json 不带 query；拼到 URL
    from urllib.parse import urlencode

    url = (
        f"https://open.feishu.cn/open-apis/im/v1/chats/{cid}/members"
        f"?{urlencode(params)}"
    )
    data = _api_json("GET", url)
    body = data.get("data") or {}
    items_out: list[dict[str, Any]] = []
    for m in body.get("items") or []:
        if not isinstance(m, dict):
            continue
        oid = str(m.get("member_id") or m.get("open_id") or "").strip()
        name = str(m.get("name") or "").strip()
        items_out.append(
            {
                "open_id": oid,
                "name": name,
                "member_id_type": str(m.get("member_id_type") or "open_id"),
            }
        )
    return {
        "items": items_out,
        "page_token": str(body.get("page_token") or ""),
        "has_more": bool(body.get("has_more")),
        "member_total": body.get("member_total"),
    }


def list_all_chat_members(chat_id: str, *, max_members: int = 500) -> list[dict[str, Any]]:
    """分页拉齐群成员，上限 max_members。"""
    out: list[dict[str, Any]] = []
    token = ""
    cap = max(1, min(int(max_members or 500), 2000))
    while len(out) < cap:
        page = list_chat_members(chat_id, page_size=min(100, cap - len(out)), page_token=token)
        items = page.get("items") or []
        out.extend(items)
        if not page.get("has_more"):
            break
        token = str(page.get("page_token") or "").strip()
        if not token:
            break
    return out[:cap]


def get_user(open_id: str) -> dict[str, Any]:
    """GET /open-apis/contact/v3/users/:user_id?user_id_type=open_id"""
    oid = (open_id or "").strip()
    if not oid:
        raise ValueError("open_id required")
    data = _api_json(
        "GET",
        f"https://open.feishu.cn/open-apis/contact/v3/users/{oid}?user_id_type=open_id",
    )
    user = (data.get("data") or {}).get("user") or {}
    return user if isinstance(user, dict) else {}


def list_bot_chats(*, page_size: int = 50, page_token: str = "") -> dict[str, Any]:
    """GET /open-apis/im/v1/chats — 机器人可见会话。"""
    from urllib.parse import urlencode

    params: dict[str, Any] = {
        "page_size": max(1, min(int(page_size or 50), 100)),
        "user_id_type": "open_id",
    }
    if page_token:
        params["page_token"] = page_token
    url = f"https://open.feishu.cn/open-apis/im/v1/chats?{urlencode(params)}"
    data = _api_json("GET", url)
    body = data.get("data") or {}
    items_out: list[dict[str, Any]] = []
    for c in body.get("items") or []:
        if not isinstance(c, dict):
            continue
        items_out.append(
            {
                "chat_id": str(c.get("chat_id") or "").strip(),
                "name": str(c.get("name") or "").strip(),
                "chat_mode": str(c.get("chat_mode") or "").strip().lower(),
                "chat_type": str(c.get("chat_type") or "").strip().lower(),
                "owner_id": str(c.get("owner_id") or "").strip(),
            }
        )
    return {
        "items": items_out,
        "page_token": str(body.get("page_token") or ""),
        "has_more": bool(body.get("has_more")),
    }


def list_all_bot_group_chats(*, max_chats: int = 200) -> list[dict[str, Any]]:
    """分页拉齐机器人可见群（排除 p2p）。"""
    out: list[dict[str, Any]] = []
    token = ""
    cap = max(1, min(int(max_chats or 200), 500))
    while len(out) < cap:
        page = list_bot_chats(page_size=min(50, cap), page_token=token)
        for c in page.get("items") or []:
            mode = str(c.get("chat_mode") or "").lower()
            if mode == "p2p":
                continue
            if not c.get("chat_id"):
                continue
            out.append(c)
            if len(out) >= cap:
                break
        if not page.get("has_more"):
            break
        token = str(page.get("page_token") or "").strip()
        if not token:
            break
    return out


def list_chat_messages(
    chat_id: str,
    *,
    page_size: int = 50,
    page_token: str = "",
    sort_type: str = "ByCreateTimeAsc",
    start_time: str = "",
    end_time: str = "",
) -> dict[str, Any]:
    """GET /open-apis/im/v1/messages — 会话历史消息。

    群聊需应用具备「获取群组中所有消息」等权限。
    """
    from urllib.parse import urlencode

    cid = (chat_id or "").strip()
    if not cid:
        raise ValueError("chat_id required")
    params: dict[str, Any] = {
        "container_id_type": "chat",
        "container_id": cid,
        "page_size": max(1, min(int(page_size or 50), 50)),
        "sort_type": (sort_type or "ByCreateTimeAsc").strip() or "ByCreateTimeAsc",
    }
    if page_token:
        params["page_token"] = page_token
    if start_time:
        params["start_time"] = str(start_time)
    if end_time:
        params["end_time"] = str(end_time)
    url = f"https://open.feishu.cn/open-apis/im/v1/messages?{urlencode(params)}"
    data = _api_json("GET", url)
    body = data.get("data") or {}
    return {
        "items": list(body.get("items") or []),
        "page_token": str(body.get("page_token") or ""),
        "has_more": bool(body.get("has_more")),
    }


def download_message_resource(
    message_id: str,
    file_key: str,
    *,
    resource_type: str = "image",
) -> tuple[bytes, str]:
    """GET /im/v1/messages/:message_id/resources/:file_key

    resource_type: image | file（视频/文件用 file）。
    返回 (bytes, content_type)。
    """
    from urllib.parse import quote

    mid = (message_id or "").strip()
    key = (file_key or "").strip()
    if not mid or not key:
        raise ValueError("message_id and file_key required")
    typ = (resource_type or "image").strip().lower()
    if typ not in ("image", "file"):
        typ = "file"
    url = (
        f"https://open.feishu.cn/open-apis/im/v1/messages/"
        f"{quote(mid, safe='')}/resources/{quote(key, safe='')}"
        f"?type={typ}"
    )
    r = _feishu_session().get(url, headers=_auth_headers(), timeout=90)
    ctype = (r.headers.get("Content-Type") or "application/octet-stream").split(";")[0].strip()
    # 飞书错误时常返回 JSON
    if r.status_code >= 400:
        raise FeishuApiError(
            f"feishu download resource failed: {r.text[:300]}",
            code=r.status_code,
            data={},
        )
    if "application/json" in ctype.lower() and r.content[:1] == b"{":
        try:
            data = r.json()
        except Exception:
            data = {}
        code = int(data.get("code") or 0)
        if code != 0:
            raise FeishuApiError(
                f"feishu download resource code={code}: {data}",
                code=code,
                data=data,
            )
    return r.content or b"", ctype or "application/octet-stream"
