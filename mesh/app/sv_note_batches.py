"""硅谷小纸条：批次生成 → 审核 → 只发 approved。"""
from __future__ import annotations

import datetime
import json
import logging
from typing import Any

from . import db, presets, push_service
from .agent import feishu_api, feishu_cards

log = logging.getLogger("mesh.sv_note_batches")

_SOURCE_CN = {"user": "个人题", "company": "默认题", "none": "无题", "team": "部门题"}
DEFAULT_PAGE_SIZE = 10


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _row(con, sql: str, args: tuple = ()) -> dict | None:
    r = con.execute(sql, args).fetchone()
    return dict(r) if r else None


def _rows(con, sql: str, args: tuple = ()) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def _company_directory_people(con) -> tuple[list[dict], dict[str, Any]]:
    """与普通小纸条全员同一套：飞书通讯录可见范围（非 Mesh 登录账号表）。"""
    users, meta = push_service._resolve_company_from_directory(con)
    return users, meta


def list_people(
    con,
    *,
    q: str = "",
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """公司全员（飞书通讯录）分页 + 硅谷生效题摘要。"""
    page = max(1, int(page or 1))
    page_size = max(1, min(100, int(page_size or DEFAULT_PAGE_SIZE)))
    q = (q or "").strip().lower()
    try:
        users, meta = _company_directory_people(con)
    except ValueError as e:
        return {
            "people": [],
            "page": 1,
            "page_size": page_size,
            "total": 0,
            "pages": 1,
            "q": q,
            "scope_label": "公司全员（飞书通讯录）",
            "audience_source": "feishu_directory",
            "error": str(e),
        }
    if q:
        filtered = []
        for u in users:
            blob = " ".join(
                [
                    str(u.get("display") or ""),
                    str(u.get("username") or ""),
                    str(u.get("team") or ""),
                    str(u.get("feishu_open_id") or ""),
                ]
            ).lower()
            if q in blob:
                filtered.append(u)
        users = filtered
    total = len(users)
    pages = max(1, (total + page_size - 1) // page_size) if total else 1
    page = min(page, pages)
    offset = (page - 1) * page_size
    slice_users = users[offset : offset + page_size]
    out = []
    for u in slice_users:
        uid = u.get("id")
        oid = (u.get("feishu_open_id") or "").strip()
        eff, src = presets.resolve_sv_effective_presets(con, u)
        personal = []
        if uid:
            personal = presets.list_sv_note_presets(
                con, include_disabled=True, scope="user", user_id=int(uid)
            )
        titles = [str(p.get("title") or "") for p in eff]
        # 列表页不塞 personal_presets 全文，避免 boot/API JSON 过大拖垮前端
        out.append(
            {
                "id": uid,
                "username": u.get("username") or "",
                "display": u.get("display") or u.get("username") or "",
                "team": u.get("team") or "",
                "role": u.get("role") or "",
                "feishu_open_id": oid,
                "has_open_id": bool(oid),
                "has_mesh_user": bool(uid),
                "select_key": oid or (f"uid:{uid}" if uid else ""),
                "effective_source": src,
                "effective_label": _SOURCE_CN.get(src, src),
                "effective_n": len(eff),
                "effective_titles": titles,
                "personal_n": len(personal),
                "can_send": bool(oid) and bool(eff),
                "audience_source": u.get("audience_source") or "feishu_directory",
            }
        )
    return {
        "people": out,
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": pages,
        "q": q,
        "scope_label": "公司全员（飞书通讯录）",
        "audience_source": meta.get("audience_source") or "feishu_directory",
        "n_matched_mesh": meta.get("n_matched_mesh"),
        "n_directory_only": meta.get("n_directory_only"),
    }


def ensure_mesh_user_from_directory(
    con,
    *,
    open_id: str,
    display: str = "",
    team: str = "",
) -> tuple[dict[str, Any], bool]:
    """通讯录有人、Mesh 无账号时建一条 viewer，便于写个人题。

    Returns (user_row, created).
    """
    oid = (open_id or "").strip()
    if not oid:
        raise ValueError("缺少 feishu open_id")
    row = con.execute(
        "SELECT id, username, display, team, role, feishu_open_id FROM users WHERE feishu_open_id=?",
        (oid,),
    ).fetchone()
    if row:
        return dict(row), False
    name = (display or "").strip() or oid
    uname = "fs_" + oid[-10:]
    base = uname
    n = 0
    while con.execute("SELECT 1 FROM users WHERE username=?", (uname,)).fetchone():
        n += 1
        uname = f"{base}_{n}"
    uid = db.insert_id(
        con,
        """INSERT INTO users(username, display, role, team, feishu_open_id)
           VALUES (?,?,?,?,?)""",
        (uname, name, "viewer", (team or "").strip() or None, oid),
    )
    row = con.execute(
        "SELECT id, username, display, team, role, feishu_open_id FROM users WHERE id=?",
        (uid,),
    ).fetchone()
    out = dict(row) if row else {"id": uid, "feishu_open_id": oid, "display": name}
    return out, True


def list_people_select_keys(con, *, q: str = "") -> dict[str, Any]:
    """当前筛选下全部可勾选 key（跨页全选用）。"""
    out = list_people(con, q=q, page=1, page_size=10_000)
    keys = []
    for u in out.get("people") or []:
        key = (u.get("select_key") or u.get("feishu_open_id") or "").strip()
        if key:
            keys.append(key)
    return {
        "select_keys": keys,
        "total": int(out.get("total") or len(keys)),
        "q": out.get("q") or (q or "").strip(),
        "scope_label": out.get("scope_label"),
    }


def batch_assign_presets(
    con,
    *,
    user_ids: list[int] | None = None,
    open_ids: list[str] | None = None,
    people: list[dict] | None = None,
    title: str,
    question_template: str,
    created_by: int | None = None,
    enabled: int = 1,
) -> dict[str, Any]:
    """多选用户写入相同个人硅谷预设（同标题则更新题面，否则新建）。

    open_ids / people 可带上仅通讯录的人：自动 ensure Mesh 用户后再写个人题。
    """
    title = (title or "").strip()
    question = (question_template or "").strip()
    ids = presets._normalize_preset_ids(user_ids or [])
    ensured = 0
    # people: [{open_id, display, team}, ...]
    for p in people or []:
        if not isinstance(p, dict):
            continue
        oid = str(p.get("open_id") or p.get("feishu_open_id") or "").strip()
        if not oid:
            continue
        u, created_u = ensure_mesh_user_from_directory(
            con,
            open_id=oid,
            display=str(p.get("display") or ""),
            team=str(p.get("team") or ""),
        )
        if created_u:
            ensured += 1
        uid = int(u.get("id") or 0)
        if uid and uid not in ids:
            ids.append(uid)
    for oid_raw in open_ids or []:
        oid = str(oid_raw or "").strip()
        if not oid:
            continue
        u, created_u = ensure_mesh_user_from_directory(con, open_id=oid)
        if created_u:
            ensured += 1
        uid = int(u.get("id") or 0)
        if uid and uid not in ids:
            ids.append(uid)
    if not title or not question:
        return {"ok": False, "error": "标题与问题不能为空"}
    if not ids:
        return {"ok": False, "error": "未选择用户"}
    updated = 0
    created = 0
    missing: list[int] = []
    for uid in ids:
        row = con.execute("SELECT id FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            missing.append(uid)
            continue
        existing = con.execute(
            """SELECT id FROM user_ask_presets
               WHERE channel=? AND scope='user' AND user_id=? AND title=?
               ORDER BY id LIMIT 1""",
            (presets.CHANNEL_SV_NOTE, uid, title),
        ).fetchone()
        if existing:
            presets.update_preset(
                con,
                int(existing["id"]),
                question_template=question,
                enabled=int(enabled),
            )
            updated += 1
        else:
            presets.create_preset(
                con,
                title=title,
                question_template=question,
                scope="user",
                user_id=uid,
                channel=presets.CHANNEL_SV_NOTE,
                schedule="manual",
                created_by=created_by,
                enabled=int(enabled),
            )
            created += 1
    return {
        "ok": True,
        "created": created,
        "updated": updated,
        "ensured": ensured,
        "missing": missing[:20],
        "n_users": len(ids),
    }


def _refresh_batch_counts(con, batch_id: int) -> dict:
    rows = _rows(
        con,
        "SELECT status, COUNT(*) AS n FROM sv_note_drafts WHERE batch_id=? GROUP BY status",
        (batch_id,),
    )
    counts = {str(r["status"]): int(r["n"] or 0) for r in rows}
    total = sum(counts.values())
    vals = (
        counts.get("pending", 0),
        counts.get("approved", 0),
        counts.get("rejected", 0),
        counts.get("sent", 0),
        counts.get("skipped", 0) + counts.get("failed", 0),
        total,
        _now(),
        batch_id,
    )
    con.execute(
        """UPDATE sv_note_batches SET
           n_pending=?, n_approved=?, n_rejected=?, n_sent=?, n_skipped=?,
           n_total=?, updated_at=?
           WHERE id=?""",
        vals,
    )
    return get_batch(con, batch_id) or {}


def get_batch(con, batch_id: int) -> dict | None:
    return _row(con, "SELECT * FROM sv_note_batches WHERE id=?", (int(batch_id),))


def list_batches(con, *, limit: int = 20) -> list[dict]:
    lim = max(1, min(50, int(limit or 20)))
    return _rows(
        con,
        "SELECT * FROM sv_note_batches ORDER BY id DESC LIMIT ?",
        (lim,),
    )


def list_drafts(
    con,
    batch_id: int,
    *,
    status: str = "",
    page: int = 1,
    page_size: int = 30,
) -> dict[str, Any]:
    page = max(1, int(page or 1))
    page_size = max(1, min(100, int(page_size or 30)))
    offset = (page - 1) * page_size
    st = (status or "").strip()
    where = "batch_id=?"
    args: list[Any] = [int(batch_id)]
    if st:
        where += " AND status=?"
        args.append(st)
    total = int(
        con.execute(
            f"SELECT COUNT(*) AS n FROM sv_note_drafts WHERE {where}", tuple(args)
        ).fetchone()["n"]
        or 0
    )
    drafts = _rows(
        con,
        f"""SELECT * FROM sv_note_drafts WHERE {where}
            ORDER BY id LIMIT ? OFFSET ?""",
        tuple(args + [page_size, offset]),
    )
    return {
        "drafts": drafts,
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": max(1, (total + page_size - 1) // page_size),
        "status": st,
    }


def _normalize_open_ids(raw) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    out: list[str] = []
    seen: set[str] = set()
    for x in raw:
        oid = str(x or "").strip()
        if oid and oid not in seen:
            seen.add(oid)
            out.append(oid)
    return out


def _load_users(
    con,
    user_ids: list[int] | None = None,
    *,
    open_ids: list[str] | None = None,
) -> list[dict]:
    """勾选 open_id / Mesh user_id 优先；否则飞书通讯录全员。"""
    oids = _normalize_open_ids(open_ids)
    ids = presets._normalize_preset_ids(user_ids)
    if oids:
        try:
            all_users, _meta = _company_directory_people(con)
        except ValueError:
            all_users = []
        want = set(oids)
        hit = [u for u in all_users if (u.get("feishu_open_id") or "").strip() in want]
        if hit:
            return hit
        # 通讯录暂不可用时回退 Mesh
        return _rows(
            con,
            f"""SELECT id, username, display, team, role, feishu_open_id FROM users
                WHERE feishu_open_id IN ({','.join('?' * len(oids))})
                ORDER BY team, id""",
            tuple(oids),
        )
    if ids:
        return _rows(
            con,
            f"""SELECT id, username, display, team, role, feishu_open_id FROM users
                WHERE id IN ({','.join('?' * len(ids))}) ORDER BY team, id""",
            tuple(ids),
        )
    users, _meta = _company_directory_people(con)
    return users


def generate_batch(
    con,
    *,
    user_ids: list[int] | None = None,
    open_ids: list[str] | None = None,
    require_review: bool = True,
    created_by: int | None = None,
    note: str = "",
    audience_kind: str = "company",
) -> dict[str, Any]:
    """对受众按硅谷生效预设成文。

    require_review=True：只落草稿，进入 reviewing，等人审后再发。
    require_review=False：生成后自动通过并正式发送（需正式开闸）。
    """
    try:
        users = _load_users(con, user_ids, open_ids=open_ids)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if not users:
        return {"ok": False, "error": "受众为空"}
    oids = _normalize_open_ids(open_ids)
    kind = (audience_kind or "company").strip() or "company"
    if oids or presets._normalize_preset_ids(user_ids):
        kind = "users"
    bid = db.insert_id(
        con,
        """INSERT INTO sv_note_batches(
           status, require_review, audience_kind, user_ids_json,
           created_by, note, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (
            "generating",
            1 if require_review else 0,
            kind,
            json.dumps(
                {
                    "user_ids": presets._normalize_preset_ids(user_ids or []),
                    "open_ids": oids,
                },
                ensure_ascii=False,
            ),
            created_by,
            (note or "")[:500],
            _now(),
            _now(),
        ),
    )
    answer_cache: dict = {}
    n_ok = 0
    n_skip = 0
    for u in users:
        display = u.get("display") or u.get("username") or f"user#{u.get('id')}"
        oid = (u.get("feishu_open_id") or "").strip()
        eff, src = presets.resolve_sv_effective_presets(con, u)
        if not eff:
            db.insert_id(
                con,
                """INSERT INTO sv_note_drafts(
                   batch_id, user_id, feishu_open_id, display, team,
                   preset_ids, question, body_md, status, error, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    bid,
                    u.get("id"),
                    oid,
                    display,
                    u.get("team") or "",
                    "",
                    "",
                    "",
                    "skipped",
                    "无硅谷生效预设",
                    _now(),
                    _now(),
                ),
            )
            n_skip += 1
            continue
        if not oid:
            # 仍生成正文便于审核预览，但标记不可发
            body, used_ids, err, _meta = push_service._build_body_from_presets(
                con, u, eff, answer_cache=answer_cache
            )
            qs = "\n".join(presets.render_question(p, u) for p in eff)
            db.insert_id(
                con,
                """INSERT INTO sv_note_drafts(
                   batch_id, user_id, feishu_open_id, display, team,
                   preset_ids, question, body_md, status, error, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    bid,
                    u.get("id"),
                    "",
                    display,
                    u.get("team") or "",
                    ",".join(str(x) for x in used_ids),
                    qs,
                    body or "",
                    "skipped",
                    err or "无 feishu_open_id，不可发送",
                    _now(),
                    _now(),
                ),
            )
            n_skip += 1
            continue
        body, used_ids, err, _meta = push_service._build_body_from_presets(
            con, u, eff, answer_cache=answer_cache
        )
        qs = "\n".join(presets.render_question(p, u) for p in eff)
        if err or not (body or "").strip():
            db.insert_id(
                con,
                """INSERT INTO sv_note_drafts(
                   batch_id, user_id, feishu_open_id, display, team,
                   preset_ids, question, body_md, status, error, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    bid,
                    u.get("id"),
                    oid,
                    display,
                    u.get("team") or "",
                    ",".join(str(x) for x in used_ids),
                    qs,
                    "",
                    "skipped",
                    err or "成文失败",
                    _now(),
                    _now(),
                ),
            )
            n_skip += 1
            continue
        wrapped = push_service.wrap_push_body(str(display), body, con=con)
        status = "pending"
        db.insert_id(
            con,
            """INSERT INTO sv_note_drafts(
               batch_id, user_id, feishu_open_id, display, team,
               preset_ids, question, body_md, status, error, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                bid,
                u.get("id"),
                oid,
                display,
                u.get("team") or "",
                ",".join(str(x) for x in used_ids),
                qs,
                wrapped,
                status,
                "",
                _now(),
                _now(),
            ),
        )
        n_ok += 1
        log.info(
            "sv draft batch=%s user=%s src=%s presets=%s",
            bid,
            u.get("id"),
            src,
            used_ids,
        )

    batch_status = "reviewing"
    auto_send: dict[str, Any] | None = None
    if not require_review:
        # 免审：自动通过后直接正式发送（一步到位，不再多点一次发送）
        con.execute(
            """UPDATE sv_note_drafts SET status='approved', updated_at=?
               WHERE batch_id=? AND status='pending'""",
            (_now(), bid),
        )
        batch_status = "ready"
        con.execute(
            "UPDATE sv_note_batches SET status=?, updated_at=? WHERE id=?",
            (batch_status, _now(), bid),
        )
        _refresh_batch_counts(con, bid)
        auto_send = send_approved(
            con,
            bid,
            operator_user_id=created_by,
            mode="formal",
        )
        batch = (auto_send or {}).get("batch") or get_batch(con, bid) or {}
        return {
            "ok": True,
            "batch_id": bid,
            "batch": batch,
            "n_generated": n_ok,
            "n_skipped": n_skip,
            "require_review": False,
            "auto_sent": bool((auto_send or {}).get("ok")),
            "send": {
                "ok": bool((auto_send or {}).get("ok")),
                "n_sent": int((auto_send or {}).get("n_sent") or 0),
                "n_failed": int((auto_send or {}).get("n_failed") or 0),
                "error": (auto_send or {}).get("error") or "",
            },
        }
    con.execute(
        "UPDATE sv_note_batches SET status=?, updated_at=? WHERE id=?",
        (batch_status, _now(), bid),
    )
    batch = _refresh_batch_counts(con, bid)
    return {
        "ok": True,
        "batch_id": bid,
        "batch": batch,
        "n_generated": n_ok,
        "n_skipped": n_skip,
        "require_review": True,
        "auto_sent": False,
    }


def decide_drafts(
    con,
    batch_id: int,
    *,
    draft_ids: list[int] | None = None,
    action: str = "approve",
    all_pending: bool = False,
) -> dict[str, Any]:
    action = (action or "").strip().lower()
    if action not in ("approve", "reject"):
        return {"ok": False, "error": "action 需为 approve 或 reject"}
    batch = get_batch(con, batch_id)
    if not batch:
        return {"ok": False, "error": "批次不存在"}
    new_status = "approved" if action == "approve" else "rejected"
    ids = presets._normalize_preset_ids(draft_ids)
    if all_pending:
        con.execute(
            """UPDATE sv_note_drafts SET status=?, updated_at=?
               WHERE batch_id=? AND status='pending'""",
            (new_status, _now(), int(batch_id)),
        )
    elif ids:
        con.execute(
            f"""UPDATE sv_note_drafts SET status=?, updated_at=?
                WHERE batch_id=? AND status='pending'
                  AND id IN ({','.join('?' * len(ids))})""",
            tuple([new_status, _now(), int(batch_id)] + ids),
        )
    else:
        return {"ok": False, "error": "未指定草稿"}
    batch = _refresh_batch_counts(con, int(batch_id))
    # 若还有 pending 保持 reviewing；否则 ready
    if int(batch.get("n_pending") or 0) == 0 and batch.get("status") in (
        "reviewing",
        "generating",
        "ready",
    ):
        con.execute(
            "UPDATE sv_note_batches SET status='ready', updated_at=? WHERE id=?",
            (_now(), int(batch_id)),
        )
        batch = get_batch(con, int(batch_id)) or batch
    return {"ok": True, "batch": batch, "action": action}


def send_approved(
    con,
    batch_id: int,
    *,
    operator_user_id: int | None = None,
    mode: str = "formal",
    send_fn=None,
    force_test_only: bool = False,
) -> dict[str, Any]:
    """发送可发草稿：pending（待发草稿）+ approved。

    勾选「需审核」后不必再点通过，看完草稿可直接测发/正式发；驳回的不发。
    mode=test：硬闸只发杜锦涛（若其草稿在批内）；formal：发全部可发草稿。
    """
    batch = get_batch(con, batch_id)
    if not batch:
        return {"ok": False, "error": "批次不存在"}
    mode = (mode or "formal").strip().lower()
    if mode not in ("test", "formal"):
        return {"ok": False, "error": "mode 需为 test 或 formal"}
    if mode == "formal" and not push_service.formal_enabled():
        return {"ok": False, "error": "正式推送未开闸（MESH_PUSH_FORMAL_ENABLED）"}

    drafts = _rows(
        con,
        """SELECT * FROM sv_note_drafts
           WHERE batch_id=? AND status IN ('pending', 'approved')
           ORDER BY id""",
        (int(batch_id),),
    )
    if mode == "test" or force_test_only:
        drafts = [
            d
            for d in drafts
            if (d.get("feishu_open_id") or "").strip() == presets.PUSH_TEST_OPEN_ID
            or (d.get("display") or "") == presets.PUSH_TEST_DISPLAY
        ]
        # 若批内没有测试收件人草稿，用测试账号包装第一条可发草稿试发
        if not drafts:
            any_ready = _row(
                con,
                """SELECT * FROM sv_note_drafts
                   WHERE batch_id=? AND status IN ('pending', 'approved')
                     AND TRIM(COALESCE(body_md,''))!=''
                   ORDER BY id LIMIT 1""",
                (int(batch_id),),
            )
            if not any_ready:
                return {"ok": False, "error": "没有可试发的草稿"}
            drafts = [dict(any_ready)]
            drafts[0]["feishu_open_id"] = presets.PUSH_TEST_OPEN_ID
            drafts[0]["display"] = presets.PUSH_TEST_DISPLAY
            drafts[0]["_test_redirect"] = True

    if not drafts:
        return {"ok": False, "error": "没有可发送的草稿（待发/已通过）"}

    sender = send_fn or feishu_api.send_message
    con.execute(
        "UPDATE sv_note_batches SET status='sending', updated_at=? WHERE id=?",
        (_now(), int(batch_id)),
    )
    sent = 0
    failed = 0
    details: list[dict] = []
    for d in drafts:
        oid = (d.get("feishu_open_id") or "").strip()
        body = (d.get("body_md") or "").strip()
        display = d.get("display") or ""
        if not oid or not body:
            failed += 1
            con.execute(
                """UPDATE sv_note_drafts SET status='failed', error=?, updated_at=?
                   WHERE id=?""",
                ("缺 open_id 或正文", _now(), int(d["id"])),
            )
            details.append({"draft_id": d["id"], "ok": False, "error": "缺 open_id 或正文"})
            continue
        # 测试硬闸
        if mode == "test":
            oid = presets.PUSH_TEST_OPEN_ID
            display = presets.PUSH_TEST_DISPLAY
        card = feishu_cards.sv_note_card(
            display_text=body,
            title=push_service.PUSH_CARD_TITLE_SV,
            query=str(d.get("question") or ""),
            open_id=oid,
            display=str(display or ""),
        )
        try:
            sent_msg = sender(
                receive_id=oid,
                receive_id_type="open_id",
                msg_type="interactive",
                content=card,
            )
            mid = str((sent_msg or {}).get("message_id") or "")
            if d.get("_test_redirect"):
                # 试发借用他人正文，不改原草稿状态
                presets.insert_push_log(
                    con,
                    preset_id=0,
                    user_id=None,
                    answer_snippet=body,
                    ok=1,
                    error="sv_note_test_redirect",
                    mode="test",
                    feishu_open_id=oid,
                    receive_display=display,
                    message_id=mid,
                    audience_kind="test",
                    content_kind="sv_note_batch",
                    preset_ids=str(d.get("preset_ids") or ""),
                    operator_user_id=operator_user_id,
                )
            else:
                con.execute(
                    """UPDATE sv_note_drafts SET status='sent', message_id=?, error='',
                       updated_at=? WHERE id=?""",
                    (mid, _now(), int(d["id"])),
                )
                presets.insert_push_log(
                    con,
                    preset_id=int(str(d.get("preset_ids") or "0").split(",")[0] or 0),
                    user_id=d.get("user_id"),
                    answer_snippet=body,
                    ok=1,
                    error="",
                    mode=mode,
                    feishu_open_id=oid,
                    receive_display=display,
                    message_id=mid,
                    audience_kind="sv_batch",
                    content_kind="sv_note_batch",
                    preset_ids=str(d.get("preset_ids") or ""),
                    operator_user_id=operator_user_id,
                )
            # 发送成功后再桥一次私聊会话：点卡片按钮追问时能带上本轮正文
            try:
                presets.bridge_push_to_dm_session(
                    open_id=oid,
                    question=str(d.get("question") or ""),
                    answer=body,
                    mesh_user_id=int(d["user_id"]) if d.get("user_id") else None,
                )
            except Exception:
                pass
            sent += 1
            details.append({"draft_id": d["id"], "ok": True, "message_id": mid})
        except Exception as e:
            failed += 1
            err = str(e)[:300]
            if not d.get("_test_redirect"):
                con.execute(
                    """UPDATE sv_note_drafts SET status='failed', error=?, updated_at=?
                       WHERE id=?""",
                    (err, _now(), int(d["id"])),
                )
            details.append({"draft_id": d["id"], "ok": False, "error": err})

    batch = _refresh_batch_counts(con, int(batch_id))
    done = int(batch.get("n_pending") or 0) == 0 and int(batch.get("n_approved") or 0) == 0
    con.execute(
        """UPDATE sv_note_batches SET status=?, finished_at=?, updated_at=? WHERE id=?""",
        ("done" if done else "ready", _now() if done else None, _now(), int(batch_id)),
    )
    batch = get_batch(con, int(batch_id)) or batch
    return {
        "ok": sent > 0,
        "batch": batch,
        "n_sent": sent,
        "n_failed": failed,
        "mode": mode,
        "details": details[:50],
        "error": None if sent else "全部发送失败",
    }
