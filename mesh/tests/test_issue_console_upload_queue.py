"""Ensure issue console keeps the per-file upload queue (progress/cancel/retry)."""
from __future__ import annotations

from pathlib import Path

MESH = Path(__file__).resolve().parents[1]
TPL = MESH / "app" / "templates" / "issue_console.html"
JS = MESH / "app" / "static" / "console.js"
CSS = MESH / "app" / "static" / "console.css"


def test_issue_console_has_upload_queue_markup_and_cache_bust():
    html = TPL.read_text(encoding="utf-8")
    assert 'id="uploadQueue"' in html
    assert 'id="uqSum"' in html
    assert 'id="uqList"' in html
    assert 'id="uqCancel"' in html
    assert "/static/console.js?v=upload-queue-2" in html
    assert "/static/console.css?v=upload-queue-2" in html
    # Existing preview generation controls must remain present.
    assert 'id="to2"' in html
    assert 'id="remine"' in html
    assert 'id="busyCancelRestart"' in html


def test_console_js_upload_queue_progress_cancel_retry():
    js = JS.read_text(encoding="utf-8")
    for needle in (
        "const UPLOAD_MAX_BYTES = 80 * 1024 * 1024;",
        "let uploadQueue = [];",
        "function uploadOneFile(",
        "xhr.upload.onprogress",
        "async function drainUploadQueue()",
        "function enqueueFiles(",
        "async function retryUploadItem(",
        "function cancelUploadRest(",
        "resetUploadQueuePanel()",
        "syncUploadQueueAfterSourceRemoved(",
    ):
        assert needle in js, needle
    # Preview generation / remine / cancel must still be wired.
    assert "/preview/start?force=" in js
    assert "pollPreview" in js
    assert "restartPreviewFlow" in js


def test_console_css_has_upload_queue_styles():
    css = CSS.read_text(encoding="utf-8")
    assert ".upload-queue{" in css
    assert ".uq-bar>i{" in css
    assert ".uq-bar.is-indeterminate>i{" in css
