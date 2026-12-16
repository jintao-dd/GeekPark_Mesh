"""EDM 群发：收件人互不可见（To 不列名单、正文头无 Bcc）。"""
from email.mime.multipart import MIMEMultipart

from app.edm import build_mail_message


def test_build_mail_hides_recipients_from_headers(monkeypatch):
    monkeypatch.delenv("SMTP_TO_DISPLAY", raising=False)
    msg, envelope = build_mail_message(
        sender="mesh@geekpark.net",
        to_addrs=["a@ex.com", "b@ex.com", " c@ex.com "],
        subject="测",
        html_body="<p>hi</p>",
        text_body="hi",
    )
    assert isinstance(msg, MIMEMultipart)
    assert msg["From"] == "mesh@geekpark.net"
    assert msg["To"] == "mesh@geekpark.net"
    assert msg["Subject"] == "测"
    # 可见头里不能出现同事邮箱
    raw = msg.as_string()
    assert "a@ex.com" not in raw
    assert "b@ex.com" not in raw
    assert "c@ex.com" not in raw
    assert "Bcc:" not in raw
    # envelope 仍投递给所有人
    assert envelope == ["a@ex.com", "b@ex.com", "c@ex.com"]


def test_build_mail_display_to_override(monkeypatch):
    monkeypatch.setenv("SMTP_TO_DISPLAY", "GeekPark Mesh <noreply@geekpark.net>")
    msg, envelope = build_mail_message(
        sender="mesh@geekpark.net",
        to_addrs=["a@ex.com"],
        subject="测",
        html_body="<p>hi</p>",
        text_body="hi",
    )
    assert msg["To"] == "GeekPark Mesh <noreply@geekpark.net>"
    assert envelope == ["a@ex.com"]
    assert "a@ex.com" not in msg.as_string()
