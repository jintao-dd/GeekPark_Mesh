# -*- coding: utf-8 -*-
from __future__ import annotations

import json

from app.agent import group_listen as gl
from app.agent import object_store as osstore


def test_build_object_key_prefix(monkeypatch):
    monkeypatch.setenv("MESH_QINIU_PREFIX", "Most/mesh-feishu/")
    key = osstore.build_object_key(
        chat_id="oc_abc",
        message_id="om_msg1",
        media_key="img_key_1",
        mtype="image",
        mime="image/png",
    )
    assert key.startswith("Most/mesh-feishu/oc_abc/om_msg1/")
    assert key.endswith(".png")


def test_upload_bytes_mocked(monkeypatch):
    monkeypatch.setenv("MESH_QINIU_ACCESS_KEY", "ak_test")
    monkeypatch.setenv("MESH_QINIU_SECRET_KEY", "sk_test")
    monkeypatch.setenv("MESH_QINIU_BUCKET", "frontier-1")
    monkeypatch.setenv("MESH_QINIU_DOMAIN", "https://frontier.geekpark.net")
    monkeypatch.setenv("MESH_QINIU_PREFIX", "Most/mesh-feishu/")

    class _Resp:
        status_code = 200
        content = b'{"key":"Most/mesh-feishu/x"}'

        def json(self):
            return {"key": "Most/mesh-feishu/x"}

    monkeypatch.setattr(osstore.requests, "post", lambda *a, **k: _Resp())
    url = osstore.upload_bytes(b"hello", key="Most/mesh-feishu/oc/om/a.jpg", mime="image/jpeg")
    assert url.startswith("https://frontier.geekpark.net/Most/mesh-feishu/")


def test_archive_message_media(monkeypatch, tmp_path):
    import sqlite3

    from app import db

    path = tmp_path / "arch.db"
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    c.execute(
        """CREATE TABLE feishu_group_msg_log(
          id INTEGER PRIMARY KEY, media_json TEXT, message_id TEXT)"""
    )
    c.execute(
        "INSERT INTO feishu_group_msg_log(id, media_json, message_id) VALUES (1,'[]','om_1')"
    )
    c.commit()

    monkeypatch.setenv("MESH_QINIU_ACCESS_KEY", "ak")
    monkeypatch.setenv("MESH_QINIU_SECRET_KEY", "sk")
    monkeypatch.setenv("MESH_QINIU_BUCKET", "frontier-1")
    monkeypatch.setenv("MESH_QINIU_DOMAIN", "https://frontier.geekpark.net")
    monkeypatch.setattr(
        gl.feishu_api,
        "download_message_resource",
        lambda mid, key, resource_type="image": (b"imgbytes", "image/jpeg"),
    )
    monkeypatch.setattr(
        osstore,
        "upload_bytes",
        lambda data, key="", mime="": f"https://frontier.geekpark.net/{key}",
    )
    monkeypatch.setattr(db, "connect", lambda: c)

    out = gl.archive_message_media(
        log_id=1,
        message_id="om_1",
        chat_id="oc_1",
        media=[{"type": "image", "key": "img_abc"}],
    )
    assert out[0]["url"].startswith("https://frontier.geekpark.net/")
    c2 = sqlite3.connect(str(path))
    c2.row_factory = sqlite3.Row
    row = c2.execute("SELECT media_json FROM feishu_group_msg_log WHERE id=1").fetchone()
    saved = json.loads(row["media_json"])
    assert saved[0]["url"]
    c2.close()
