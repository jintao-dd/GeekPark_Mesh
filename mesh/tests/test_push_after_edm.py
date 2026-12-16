"""正式 EDM 成功后自动全员小纸条。"""
from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("MESH_SECRET", "test-push-after-edm-secret")

from app import edm, push_after_edm_job


class _FakeCon:
    def __init__(self):
        self.commits = 0

    def execute(self, *a, **k):
        return self

    def commit(self):
        self.commits += 1


def test_after_edm_enabled_default_on(monkeypatch):
    monkeypatch.delenv("MESH_PUSH_AFTER_EDM", raising=False)
    assert push_after_edm_job.after_edm_enabled() is True
    monkeypatch.setenv("MESH_PUSH_AFTER_EDM", "0")
    assert push_after_edm_job.after_edm_enabled() is False


def test_enqueue_skips_when_after_edm_off(monkeypatch):
    monkeypatch.setenv("MESH_PUSH_AFTER_EDM", "0")
    monkeypatch.setenv("MESH_PUSH_FORMAL_ENABLED", "1")
    st = push_after_edm_job.enqueue_after_edm("2026-11-24", by="edm")
    assert st.get("phase") == "disabled"
    assert "AFTER_EDM" in (st.get("message") or "")


def test_enqueue_skips_when_formal_off(monkeypatch):
    monkeypatch.setenv("MESH_PUSH_AFTER_EDM", "1")
    monkeypatch.setenv("MESH_PUSH_FORMAL_ENABLED", "0")
    st = push_after_edm_job.enqueue_after_edm("2026-11-24", by="edm")
    assert st.get("phase") == "disabled"
    assert "FORMAL" in (st.get("message") or "")


def test_send_for_issue_enqueues_only_on_formal_success(monkeypatch):
    calls: list[dict] = []

    def _enq(slug, *, by="edm", published_at=""):
        calls.append({"slug": slug, "by": by, "published_at": published_at})
        return {"ok": True}

    monkeypatch.setattr(edm, "send_mail", lambda *a, **k: (True, ""))
    monkeypatch.setattr(
        "app.push_after_edm_job.enqueue_after_edm",
        _enq,
    )
    monkeypatch.setattr(
        "app.db.write_lock",
        lambda: __import__("contextlib").nullcontext(),
    )
    monkeypatch.setattr("app.db.commit_retry", lambda con: None)

    issue = {
        "id": 1,
        "slug": "2026-11-18",
        "status": "published",
        "period_label": "2026.11.18",
        "published_at": "2026-11-18T10:00:00",
    }
    con = _FakeCon()

    ok, err, _ = edm.send_for_issue(
        con, issue, {}, to_addrs=["a@b.com"], test=False, base_url="https://mesh.example"
    )
    assert ok and not err
    assert calls == [
        {"slug": "2026-11-18", "by": "edm", "published_at": "2026-11-18T10:00:00"}
    ]

    calls.clear()
    ok, err, _ = edm.send_for_issue(
        con, issue, {}, to_addrs=["a@b.com"], test=True, base_url="https://mesh.example"
    )
    assert ok
    assert calls == []

    calls.clear()
    monkeypatch.setattr(edm, "send_mail", lambda *a, **k: (False, "smtp down"))
    ok, err, _ = edm.send_for_issue(
        con, issue, {}, to_addrs=["a@b.com"], test=False, base_url="https://mesh.example"
    )
    assert not ok
    assert calls == []


def _patch_job_db(tmp_path, monkeypatch):
    path = str(tmp_path / "jobs.db")
    from app import db, job_store

    def _connect():
        c = sqlite3.connect(path, check_same_thread=False)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(db, "connect", _connect)
    monkeypatch.setattr(db, "write_lock", lambda: __import__("contextlib").nullcontext())
    monkeypatch.setattr(db, "commit_retry", lambda con: con.commit())
    con = _connect()
    job_store.ensure_table(con)
    con.commit()
    con.close()
    return path


def test_enqueue_dedupe_after_done(tmp_path, monkeypatch):
    monkeypatch.setenv("MESH_PUSH_AFTER_EDM", "1")
    monkeypatch.setenv("MESH_PUSH_FORMAL_ENABLED", "1")
    monkeypatch.setenv("MESH_JOB_INLINE", "0")
    _patch_job_db(tmp_path, monkeypatch)

    from app import job_store

    spawned: list = []

    def _spawn(kind, key, defaults, target, args=()):
        spawned.append((kind, key))

    monkeypatch.setattr("app.job_runtime.spawn_after_claim", _spawn)

    pub = "2026-11-24T09:00:00"
    key = push_after_edm_job.job_key("dedupe-slug", pub)
    st1 = push_after_edm_job.enqueue_after_edm(
        "dedupe-slug", by="edm", published_at=pub
    )
    assert st1.get("running") is True
    assert len(spawned) == 1
    assert spawned[0][1] == key

    st = push_after_edm_job.get_state(key)
    st.update(running=False, done=True, phase="done", message="ok")
    job_store.put(push_after_edm_job.KIND, key, st)

    # 同一上线版本：不重推
    st2 = push_after_edm_job.enqueue_after_edm(
        "dedupe-slug", by="edm", published_at=pub
    )
    assert st2.get("phase") == "done"
    assert len(spawned) == 1

    # 撤回再上线（新 published_at）：应再推
    pub2 = "2026-11-24T15:00:00"
    st3 = push_after_edm_job.enqueue_after_edm(
        "dedupe-slug", by="edm", published_at=pub2
    )
    assert st3.get("running") is True
    assert len(spawned) == 2
    assert spawned[1][1] == push_after_edm_job.job_key("dedupe-slug", pub2)


def test_run_preview_and_send(tmp_path, monkeypatch):
    monkeypatch.setenv("MESH_PUSH_AFTER_EDM", "1")
    monkeypatch.setenv("MESH_PUSH_FORMAL_ENABLED", "1")
    _patch_job_db(tmp_path, monkeypatch)

    from app import job_store, push_service

    preview_calls = []
    send_calls = []

    monkeypatch.setattr(
        push_service,
        "preview_formal_push",
        lambda con, **kw: (
            preview_calls.append(kw) or {"ok": True, "confirm_token": "tok-1"}
        ),
    )
    monkeypatch.setattr(
        push_service,
        "send_formal_push",
        lambda con, **kw: (
            send_calls.append(kw)
            or {"ok": True, "n_sent": 3, "n_skipped": 1, "n_failed": 0}
        ),
    )

    key = "run-slug@2026-11-24T10:00:00"
    st = push_after_edm_job._defaults("run-slug")
    st.update(token=1, running=True, phase="queued", by="edm")
    job_store.put(push_after_edm_job.KIND, key, st)

    push_after_edm_job._run(key, "edm", 1)
    out = push_after_edm_job.get_state(key)
    assert out.get("phase") == "done"
    assert out.get("n_sent") == 3
    assert preview_calls and preview_calls[0].get("audience") == {"kind": "company"}
    assert send_calls and send_calls[0].get("company_ack") is True
    assert send_calls[0].get("confirm_token") == "tok-1"
