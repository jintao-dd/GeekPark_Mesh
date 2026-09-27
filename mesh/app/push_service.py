"""Owner 飞书主动推送：测试硬闸 + 正式受众闸 + 生效预设问答。"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from typing import Any, Callable

from . import presets
from .agent import feishu_api
from .agent import feishu_cards

SendFn = Callable[..., dict[str, Any]]

# confirm_token：进程内短时签发（TTL）；同请求内 preview→send 即可
_TOKEN_LOCK = threading.Lock()
_CONFIRM_TOKENS: dict[str, dict[str, Any]] = {}
_TOKEN_TTL_S = 600  # 10 分钟

_COOLDOWN_LOCK = threading.Lock()
_LAST_COMPANY_FORMAL_AT = 0.0
_COMPANY_COOLDOWN_S = 600  # 全员正式推冷却 10 分钟


def formal_enabled() -> bool:
    return (os.environ.get("MESH_PUSH_FORMAL_ENABLED") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def schedule_generate_enabled() -> bool:
    """定时路径是否允许跑 LLM 成文。

    默认关：避免启动维护里静默烧 token、写 log 却不发飞书。
    显式 MESH_PUSH_SCHEDULE_GENERATE=1 才开（仍不发飞书，除非另接出站）。
    """
    return (os.environ.get("MESH_PUSH_SCHEDULE_GENERATE") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _truthy(v: Any) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _build_body_from_presets(con, user: dict, effective: list[dict]) -> tuple[str, list[int], str]:
    """跑生效预设，拼卡片正文。返回 (markdown, preset_ids, error)。"""
    if not effective:
        return "", [], "该用户无生效预设（个人/部门/公司默认皆空）"
    parts: list[str] = []
    ids: list[int] = []
    for pd in effective:
        pid = int(pd.get("id") or 0)
        ids.append(pid)
        title = (pd.get("title") or f"预设#{pid}").strip()
        try:
            _, ans = presets.answer_preset(con, pd, user, date_all=True)
        except Exception as e:
            parts.append(f"**{title}**\n生成失败（{e}）")
            continue
        ans_text = (ans or "").strip() or "（空）"
        parts.append(f"**{title}**\n{ans_text}")
    body = "\n\n---\n\n".join(parts)
    if len(body) > 12000:
        body = body[:11960] + "\n…（已截断）"
    return body, ids, ""


def _normalize_audience(audience: dict | None) -> dict[str, Any]:
    a = dict(audience or {})
    kind = str(a.get("kind") or "").strip().lower()
    if kind not in ("team", "company", "users"):
        raise ValueError("audience.kind 需为 team / company / users")
    team = str(a.get("team") or "").strip()
    raw_ids = a.get("user_ids") or []
    if not isinstance(raw_ids, list):
        raise ValueError("audience.user_ids 须为数组")
    user_ids: list[int] = []
    for x in raw_ids:
        try:
            user_ids.append(int(x))
        except (TypeError, ValueError):
            continue
    user_ids = sorted(set(user_ids))
    if kind == "team" and not team:
        raise ValueError("audience.kind=team 时需要 team")
    if kind == "users" and not user_ids:
        raise ValueError("audience.kind=users 时需要 user_ids")
    return {"kind": kind, "team": team, "user_ids": user_ids}


def _audience_fingerprint(norm: dict[str, Any]) -> str:
    payload = json.dumps(norm, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def resolve_audience_users(con, audience: dict | None) -> tuple[list[dict], dict[str, Any]]:
    """解析正式推送受众。返回 (users, normalized_audience)。"""
    norm = _normalize_audience(audience)
    kind = norm["kind"]
    if kind == "team":
        rows = con.execute(
            """SELECT id, username, display, team, role, feishu_open_id FROM users
               WHERE team=? AND role IN ('viewer','editor','admin','owner')
               ORDER BY id""",
            (norm["team"],),
        ).fetchall()
    elif kind == "company":
        rows = con.execute(
            """SELECT id, username, display, team, role, feishu_open_id FROM users
               WHERE role IN ('viewer','editor','admin','owner')
               ORDER BY id"""
        ).fetchall()
    else:
        ids = norm["user_ids"]
        placeholders = ",".join("?" for _ in ids)
        rows = con.execute(
            f"""SELECT id, username, display, team, role, feishu_open_id FROM users
                WHERE id IN ({placeholders})
                ORDER BY id""",
            tuple(ids),
        ).fetchall()
    return [dict(r) for r in rows], norm


def _purge_expired_tokens(now: float | None = None) -> None:
    t = time.time() if now is None else now
    dead = [k for k, v in _CONFIRM_TOKENS.items() if float(v.get("exp") or 0) < t]
    for k in dead:
        _CONFIRM_TOKENS.pop(k, None)


def issue_confirm_token(
    *,
    audience: dict[str, Any],
    content_kind: str,
    fingerprint: str,
    n_users: int,
) -> str:
    token = secrets.token_urlsafe(24)
    with _TOKEN_LOCK:
        _purge_expired_tokens()
        _CONFIRM_TOKENS[token] = {
            "exp": time.time() + _TOKEN_TTL_S,
            "fingerprint": fingerprint,
            "audience": audience,
            "content_kind": (content_kind or "effective_presets").strip(),
            "n_users": int(n_users),
        }
    return token


def consume_confirm_token(
    token: str,
    *,
    audience: dict[str, Any],
    content_kind: str,
) -> tuple[bool, str]:
    tok = (token or "").strip()
    if not tok:
        return False, "缺少 confirm_token（请先预览受众）"
    fp = _audience_fingerprint(audience)
    ck = (content_kind or "effective_presets").strip()
    with _TOKEN_LOCK:
        _purge_expired_tokens()
        row = _CONFIRM_TOKENS.get(tok)
        if not row:
            return False, "confirm_token 无效或已过期，请重新预览"
        if float(row.get("exp") or 0) < time.time():
            _CONFIRM_TOKENS.pop(tok, None)
            return False, "confirm_token 已过期，请重新预览"
        if not hmac.compare_digest(str(row.get("fingerprint") or ""), fp):
            return False, "受众与预览不一致，请重新预览"
        if str(row.get("content_kind") or "") != ck:
            return False, "内容类型与预览不一致，请重新预览"
        _CONFIRM_TOKENS.pop(tok, None)
    return True, ""


def preview_formal_push(
    con,
    *,
    audience: dict | None,
    content_kind: str = "effective_presets",
) -> dict[str, Any]:
    """算受众 + 签发 confirm_token。不发飞书、不跑 LLM。"""
    if not formal_enabled():
        return {"ok": False, "error": "正式推送未开闸（MESH_PUSH_FORMAL_ENABLED）"}
    try:
        users, norm = resolve_audience_users(con, audience)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    with_oid = [u for u in users if (u.get("feishu_open_id") or "").strip()]
    without = [u for u in users if not (u.get("feishu_open_id") or "").strip()]
    fp = _audience_fingerprint(norm)
    ck = (content_kind or "effective_presets").strip()
    token = issue_confirm_token(
        audience=norm, content_kind=ck, fingerprint=fp, n_users=len(users)
    )
    preview = []
    for u in users[:20]:
        oid = (u.get("feishu_open_id") or "").strip()
        preview.append(
            {
                "id": u.get("id"),
                "display": u.get("display") or u.get("username") or "",
                "team": u.get("team") or "",
                "feishu_open_id": (oid[:8] + "…") if oid else "",
                "has_open_id": bool(oid),
            }
        )
    return {
        "ok": True,
        "confirm_token": token,
        "expires_in_s": _TOKEN_TTL_S,
        "audience": norm,
        "content_kind": ck,
        "n_users": len(users),
        "n_with_open_id": len(with_oid),
        "n_skip_no_open_id": len(without),
        "preview": preview,
        "fingerprint": fp,
    }


def _check_company_cooldown() -> tuple[bool, str]:
    with _COOLDOWN_LOCK:
        now = time.time()
        elapsed = now - _LAST_COMPANY_FORMAL_AT
        if _LAST_COMPANY_FORMAL_AT and elapsed < _COMPANY_COOLDOWN_S:
            left = int(_COMPANY_COOLDOWN_S - elapsed)
            return False, f"全员正式推冷却中，约 {left} 秒后再试"
    return True, ""


def _mark_company_sent() -> None:
    global _LAST_COMPANY_FORMAL_AT
    with _COOLDOWN_LOCK:
        _LAST_COMPANY_FORMAL_AT = time.time()


def _send_one_user(
    con,
    *,
    user: dict,
    content_kind: str,
    custom_text: str,
    operator_user_id: int | None,
    audience_kind: str,
    send_fn: SendFn,
    header_prefix: str,
) -> dict[str, Any]:
    open_id = (user.get("feishu_open_id") or "").strip()
    display = user.get("display") or user.get("username") or f"user#{user.get('id')}"
    if not open_id:
        presets.insert_push_log(
            con,
            preset_id=0,
            user_id=user.get("id"),
            answer_snippet="",
            ok=0,
            error="无 feishu_open_id，已跳过",
            mode="formal",
            feishu_open_id="",
            receive_display=str(display),
            audience_kind=audience_kind,
            content_kind=content_kind,
            operator_user_id=operator_user_id,
        )
        return {
            "ok": False,
            "skipped": True,
            "reason": "no_open_id",
            "user_id": user.get("id"),
        }

    preset_ids: list[int] = []
    body = ""
    if content_kind == "custom":
        body = (custom_text or "").strip()
        if not body:
            return {"ok": False, "error": "自定义文案为空", "user_id": user.get("id")}
    else:
        effective, source = presets.resolve_effective_presets(con, user)
        body, preset_ids, err = _build_body_from_presets(con, user, effective)
        if err:
            presets.insert_push_log(
                con,
                preset_id=0,
                user_id=user.get("id"),
                answer_snippet="",
                ok=0,
                error=err,
                mode="formal",
                feishu_open_id=open_id,
                receive_display=str(display),
                audience_kind=audience_kind,
                content_kind=content_kind,
                operator_user_id=operator_user_id,
            )
            return {
                "ok": False,
                "skipped": True,
                "reason": "no_presets",
                "user_id": user.get("id"),
                "error": err,
            }
        src_label = {"user": "个人", "team": "部门", "company": "公司默认"}.get(
            source, source
        )
        body = f"{header_prefix}· 生效来源：{src_label}\n\n{body}"

    card = feishu_cards.answer_card(
        display_text=body,
        title="Mesh 推送",
        template="blue",
        query="",
    )
    try:
        sent = send_fn(
            receive_id=open_id,
            receive_id_type="open_id",
            msg_type="interactive",
            content=card,
        )
        mid = str((sent or {}).get("message_id") or "")
        presets.insert_push_log(
            con,
            preset_id=preset_ids[0] if preset_ids else 0,
            user_id=user.get("id"),
            answer_snippet=body[:500],
            ok=1,
            mode="formal",
            feishu_open_id=open_id,
            receive_display=str(display),
            message_id=mid,
            audience_kind=audience_kind,
            content_kind=content_kind,
            preset_ids=",".join(str(x) for x in preset_ids),
            operator_user_id=operator_user_id,
        )
        return {
            "ok": True,
            "user_id": user.get("id"),
            "receive_id": open_id,
            "message_id": mid,
            "n_chars": len(body),
        }
    except Exception as e:
        presets.insert_push_log(
            con,
            preset_id=preset_ids[0] if preset_ids else 0,
            user_id=user.get("id"),
            answer_snippet=body[:500],
            ok=0,
            error=str(e)[:200],
            mode="formal",
            feishu_open_id=open_id,
            receive_display=str(display),
            audience_kind=audience_kind,
            content_kind=content_kind,
            preset_ids=",".join(str(x) for x in preset_ids),
            operator_user_id=operator_user_id,
        )
        return {"ok": False, "user_id": user.get("id"), "error": str(e)[:300]}


def send_formal_push(
    con,
    *,
    operator_user_id: int | None = None,
    content_kind: str = "effective_presets",
    custom_text: str = "",
    audience: dict | None = None,
    confirm_token: str = "",
    company_ack: bool = False,
    send_fn: SendFn | None = None,
) -> dict[str, Any]:
    """正式推送：必须 confirm_token；受众与预览指纹一致；无 open_id 跳过记 log。"""
    if not formal_enabled():
        return {"ok": False, "error": "正式推送未开闸（MESH_PUSH_FORMAL_ENABLED）"}
    content_kind = (content_kind or "effective_presets").strip()
    if content_kind == "custom" and not (custom_text or "").strip():
        return {"ok": False, "error": "自定义文案为空"}
    try:
        users, norm = resolve_audience_users(con, audience)
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    ok_tok, tok_err = consume_confirm_token(
        confirm_token, audience=norm, content_kind=content_kind
    )
    if not ok_tok:
        return {"ok": False, "error": tok_err}

    if norm["kind"] == "company":
        if not _truthy(company_ack):
            return {
                "ok": False,
                "error": "全员推送需勾选确认影响范围（company_ack）",
            }
        cool_ok, cool_err = _check_company_cooldown()
        if not cool_ok:
            return {"ok": False, "error": cool_err}

    sender = send_fn or feishu_api.send_message
    header = "Mesh 预设推送（正式）"
    sent_ok = 0
    skipped = 0
    failed = 0
    details: list[dict] = []
    for u in users:
        one = _send_one_user(
            con,
            user=u,
            content_kind=content_kind,
            custom_text=custom_text,
            operator_user_id=operator_user_id,
            audience_kind=norm["kind"],
            send_fn=sender,
            header_prefix=header,
        )
        details.append(one)
        if one.get("ok"):
            sent_ok += 1
        elif one.get("skipped"):
            skipped += 1
        else:
            failed += 1

    if norm["kind"] == "company" and sent_ok:
        _mark_company_sent()

    overall_ok = sent_ok > 0
    err = None
    if not users:
        err = "受众为空"
    elif not overall_ok and failed:
        err = "全部发送失败"
    elif not overall_ok and skipped and not failed:
        err = "无人可推送（均无 open_id 或无生效预设）"

    return {
        "ok": overall_ok,
        "mode": "formal",
        "audience": norm,
        "n_users": len(users),
        "n_sent": sent_ok,
        "n_skipped": skipped,
        "n_failed": failed,
        "details": details[:50],
        "error": err,
    }


def send_test_push(
    con,
    *,
    operator_user_id: int | None = None,
    content_kind: str = "effective_presets",
    custom_text: str = "",
    send_fn: SendFn | None = None,
) -> dict[str, Any]:
    """测试推送：收件人强制杜锦涛，忽略一切外部收件人参数。"""
    recipient = presets.lookup_test_recipient(con)
    if not recipient:
        return {
            "ok": False,
            "error": (
                f"找不到测试收件人 {presets.PUSH_TEST_DISPLAY}"
                f"（需 feishu_open_id={presets.PUSH_TEST_OPEN_ID}）"
            ),
        }
    open_id = presets.PUSH_TEST_OPEN_ID  # 硬闸：永不改用其它 id
    display = presets.PUSH_TEST_DISPLAY

    content_kind = (content_kind or "effective_presets").strip()
    preset_ids: list[int] = []
    body = ""
    err = ""
    if content_kind == "custom":
        body = (custom_text or "").strip()
        if not body:
            return {"ok": False, "error": "自定义文案为空"}
    else:
        effective, source = presets.resolve_effective_presets(con, recipient)
        body, preset_ids, err = _build_body_from_presets(con, recipient, effective)
        if err:
            presets.insert_push_log(
                con,
                preset_id=preset_ids[0] if preset_ids else 0,
                user_id=recipient.get("id"),
                answer_snippet="",
                ok=0,
                error=err,
                mode="test",
                feishu_open_id=open_id,
                receive_display=display,
                audience_kind="test",
                content_kind=content_kind,
                operator_user_id=operator_user_id,
            )
            return {"ok": False, "error": err, "source": source, "receive_id": open_id}
        header = (
            "Mesh 预设推送（测试）· 生效来源："
            + {"user": "个人", "team": "部门", "company": "公司默认"}.get(source, source)
        )
        body = f"{header}\n\n{body}"

    card = feishu_cards.answer_card(
        display_text=body,
        title="Mesh 推送",
        template="green",
        query="",
    )
    sender = send_fn or feishu_api.send_message
    try:
        sent = sender(
            receive_id=open_id,
            receive_id_type="open_id",
            msg_type="interactive",
            content=card,
        )
        mid = str((sent or {}).get("message_id") or "")
        presets.insert_push_log(
            con,
            preset_id=preset_ids[0] if preset_ids else 0,
            user_id=recipient.get("id"),
            answer_snippet=body[:500],
            ok=1,
            mode="test",
            feishu_open_id=open_id,
            receive_display=display,
            message_id=mid,
            audience_kind="test",
            content_kind=content_kind,
            preset_ids=",".join(str(x) for x in preset_ids),
            operator_user_id=operator_user_id,
        )
        return {
            "ok": True,
            "receive_id": open_id,
            "receive_display": display,
            "message_id": mid,
            "preset_ids": preset_ids,
            "n_chars": len(body),
        }
    except Exception as e:
        presets.insert_push_log(
            con,
            preset_id=preset_ids[0] if preset_ids else 0,
            user_id=recipient.get("id"),
            answer_snippet=body[:500],
            ok=0,
            error=str(e)[:200],
            mode="test",
            feishu_open_id=open_id,
            receive_display=display,
            audience_kind="test",
            content_kind=content_kind,
            preset_ids=",".join(str(x) for x in preset_ids),
            operator_user_id=operator_user_id,
        )
        return {"ok": False, "error": str(e)[:300], "receive_id": open_id}


def recent_logs(con, limit: int = 30) -> list[dict]:
    lim = max(1, min(200, int(limit or 30)))
    rows = con.execute(
        "SELECT * FROM preset_push_log ORDER BY id DESC LIMIT ?",
        (lim,),
    ).fetchall()
    return [dict(r) for r in rows]
