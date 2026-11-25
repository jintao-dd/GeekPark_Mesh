"""正式 EDM 成功后：异步全员小纸条（与 /admin/push 正式全员推一致）。"""
from __future__ import annotations

import logging
import os
import traceback

from . import db, job_store

log = logging.getLogger("mesh.push_after_edm")

KIND = "push_after_edm"


def after_edm_enabled() -> bool:
    """默认开；MESH_PUSH_AFTER_EDM=0 关闭。"""
    return (os.environ.get("MESH_PUSH_AFTER_EDM") or "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _defaults(slug: str) -> dict:
    return {
        "slug": slug,
        "running": False,
        "done": False,
        "error": None,
        "phase": "",
        "message": "",
        "token": 0,
        "by": "",
        "n_sent": 0,
        "n_skipped": 0,
        "n_failed": 0,
    }


def job_key(slug: str, published_at: str = "") -> str:
    """去重键：slug@published_at，避免同 slug 撤回再上线被旧成功态挡住。"""
    s = (slug or "").strip()
    pub = (published_at or "").strip()
    if not s:
        return ""
    return f"{s}@{pub}" if pub else s


def get_state(key: str) -> dict:
    k = (key or "").strip()
    slug = k.split("@", 1)[0] if k else ""
    return job_store.get(KIND, k, _defaults(slug))


def _set(key: str, token: int, **kw) -> None:
    st = get_state(key)
    if int(st.get("token") or 0) != int(token):
        return
    st.update(kw)
    job_store.put(KIND, key, st)


def enqueue_after_edm(
    slug: str, *, by: str = "edm", published_at: str = ""
) -> dict:
    """EDM 正式成功后调用。同一上线版本（slug@published_at）成功过则不重推。"""
    from . import job_runtime, push_service

    s = (slug or "").strip()
    key = job_key(s, published_at)
    if not key:
        return _defaults("")

    st = get_state(key)
    if st.get("running"):
        return st
    # 本上线版本已成功推过：EDM 重试不双发
    if st.get("done") and (st.get("phase") or "") == "done":
        return st

    if not after_edm_enabled():
        log.info("push_after_edm skip key=%s (AFTER_EDM off)", key[:60])
        out = _defaults(s)
        out.update(
            phase="disabled",
            message="MESH_PUSH_AFTER_EDM 关闭",
            by=by,
            done=True,
        )
        return out

    if not push_service.formal_enabled():
        log.info("push_after_edm skip key=%s (formal off)", key[:60])
        out = _defaults(s)
        out.update(
            phase="disabled",
            message="正式推送未开闸（MESH_PUSH_FORMAL_ENABLED）",
            by=by,
            done=True,
        )
        return out

    new_st = _defaults(s)
    new_st.update(
        {
            "phase": "queued",
            "message": f"排队全员推送（{by}）",
            "by": by,
            "published_at": (published_at or "").strip(),
        }
    )
    claimed = job_store.try_claim(KIND, key, _defaults(s), new_st, force=False)
    if not claimed:
        return get_state(key)
    token = int(claimed.get("token") or 0)
    job_runtime.spawn_after_claim(
        KIND, key, _defaults(s), _run, (key, by, token),
    )
    return get_state(key)


def _run(job_key_s: str, by: str, token: int) -> None:
    from . import push_service

    key = (job_key_s or "").strip()
    if int(get_state(key).get("token") or 0) != int(token):
        return
    _set(key, token, running=True, phase="sending", message="全员推送中", by=by)
    con = None
    try:
        if not after_edm_enabled():
            _set(
                key,
                token,
                running=False,
                done=True,
                phase="disabled",
                message="MESH_PUSH_AFTER_EDM 关闭",
                error=None,
            )
            return
        if not push_service.formal_enabled():
            _set(
                key,
                token,
                running=False,
                done=True,
                phase="disabled",
                message="正式推送未开闸（MESH_PUSH_FORMAL_ENABLED）",
                error=None,
            )
            return

        con = db.connect()
        preview = push_service.preview_formal_push(
            con,
            audience={"kind": "company"},
            content_kind="effective_presets",
        )
        if not preview.get("ok"):
            err = (preview.get("error") or "预览受众失败")[:300]
            _set(
                key,
                token,
                running=False,
                done=False,
                phase="error",
                error=err,
                message=err,
            )
            return

        result = push_service.send_formal_push(
            con,
            operator_user_id=None,
            content_kind="effective_presets",
            audience={"kind": "company"},
            confirm_token=str(preview.get("confirm_token") or ""),
            company_ack=True,
            force_repush=False,
        )
        try:
            db.commit_retry(con)
        except Exception:
            pass
        if result.get("ok"):
            _set(
                key,
                token,
                running=False,
                done=True,
                phase="done",
                error=None,
                message="全员推送完成",
                n_sent=int(result.get("n_sent") or 0),
                n_skipped=int(result.get("n_skipped") or 0),
                n_failed=int(result.get("n_failed") or 0),
            )
            log.info(
                "push_after_edm done key=%s sent=%s skipped=%s failed=%s",
                key[:60],
                result.get("n_sent"),
                result.get("n_skipped"),
                result.get("n_failed"),
            )
            return

        err = (result.get("error") or "全员推送失败")[:300]
        # 冷却等「无人可推」记为 skip-ish done，避免 EDM 重试狂打
        cool = "冷却" in err or "近期已推" in err
        _set(
            key,
            token,
            running=False,
            done=True if cool else False,
            phase="skipped" if cool else "error",
            error=None if cool else err,
            message=err,
            n_sent=int(result.get("n_sent") or 0),
            n_skipped=int(result.get("n_skipped") or 0),
            n_failed=int(result.get("n_failed") or 0),
        )
        log.warning("push_after_edm fail key=%s err=%s", key[:60], err)
    except Exception as e:
        traceback.print_exc()
        _set(
            key,
            token,
            running=False,
            done=False,
            phase="error",
            error=str(e)[:300],
            message=str(e)[:300],
        )
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
