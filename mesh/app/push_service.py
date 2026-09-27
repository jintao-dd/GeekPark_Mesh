"""Owner 飞书主动推送：测试硬闸 + 生效预设问答。"""
from __future__ import annotations

import os
from typing import Any, Callable

from . import presets
from .agent import feishu_api
from .agent import feishu_cards

SendFn = Callable[..., dict[str, Any]]


def formal_enabled() -> bool:
    return (os.environ.get("MESH_PUSH_FORMAL_ENABLED") or "").strip() in ("1", "true", "yes", "on")


def _build_body_from_presets(con, user: dict, effective: list[dict]) -> tuple[str, list[int], str]:
    """跑生效预设，拼卡片正文。返回 (markdown, preset_ids, error)。

    成文完整保留（与飞书私聊同一 mouth 输出）；仅在整卡接近飞书 interactive
    体积上限时做一次安全截断，避免推送专用的「每题 1200 字」二次砍质量。
    """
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
        # 卡片只展示标题 + 答案，不重复展示问题模板
        parts.append(f"**{title}**\n{ans_text}")
    body = "\n\n---\n\n".join(parts)
    # 飞书 interactive 卡片正文安全上限（约 30KB 量级；给标题/JSON 留余量）
    if len(body) > 12000:
        body = body[:11960] + "\n…（已截断）"
    return body, ids, ""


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
            "error": f"找不到测试收件人 {presets.PUSH_TEST_DISPLAY}（需 feishu_open_id={presets.PUSH_TEST_OPEN_ID}）",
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
                preset_ids=",".join(str(x) for x in preset_ids),
                operator_user_id=operator_user_id,
            )
            return {"ok": False, "error": err, "source": source, "receive_id": open_id}
        header = f"Mesh 预设推送（测试）· 生效来源：{ {'user':'个人','team':'部门','company':'公司默认'}.get(source, source) }"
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
