"""docx 上传：跳过嵌入图片，只抽 document.xml 正文。"""
from __future__ import annotations

import io
import zipfile

from app import ingest


def _minimal_docx(paragraphs: list[str], *, with_media: bool = False) -> bytes:
    body = []
    for p in paragraphs:
        body.append(
            "<w:p><w:r><w:t>"
            + p.replace("&", "&amp;").replace("<", "&lt;")
            + "</w:t></w:r></w:p>"
        )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        + "".join(body)
        + "</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document_xml)
        if with_media:
            # 大块假图片：若走 python-docx 整包加载会很重；XML 路径应忽略
            zf.writestr("word/media/image1.png", b"\x89PNG\r\n\x1a\n" + (b"\x00" * 200_000))
    return buf.getvalue()


def test_docx_text_skips_embedded_media():
    raw = _minimal_docx(["社群本周纪要", "嘉宾：张三"], with_media=True)
    text, meta = ingest.read_upload("社群周报.docx", raw)
    assert "社群本周纪要" in text
    assert "嘉宾：张三" in text
    assert meta.get("docx_parser") == "document_xml"
    assert meta.get("media_files") == 1
    assert meta.get("media_skipped") is True


def test_image_file_rejected():
    text, meta = ingest.read_upload("截图.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)
    assert text == ""
    assert meta.get("skipped") == "image"
