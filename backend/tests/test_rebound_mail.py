from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import rebound_mail as m


def test_tauri_only(monkeypatch):
    monkeypatch.setattr(m, "os", SimpleNamespace(name="nt", getenv=lambda _: "id"))
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"),
                              headers={"origin": "http://tauri.localhost", "x-rebound-instance": "id"})
    m._desktop(request)
    for origin, uid in [("https://example.org", "id"), ("http://tauri.localhost", "old")]:
        request.headers.update({"origin": origin, "x-rebound-instance": uid})
        with pytest.raises(HTTPException):
            m._desktop(request)


def test_validate_before_prompt():
    with pytest.raises(HTTPException):
        m.connect(m.Connect(address="a@naver.com,other@naver.com"))


def test_denied_login_does_not_persist(monkeypatch):
    monkeypatch.setattr(m, "_prompt", lambda _: "fake")
    monkeypatch.setattr(m, "_save", lambda *a: pytest.fail("unexpected write"))

    def reject(*args):
        raise HTTPException(409, "failed")

    monkeypatch.setattr(m, "_send", reject)
    with pytest.raises(HTTPException):
        m.connect(m.Connect(address="example@naver.com"))


def test_starttls_before_login_and_only_self(monkeypatch):
    events = []

    class Sim:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("smtp.naver.com", 587)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self, context):
            assert context.check_hostname
            events.append("tls")

        def login(self, user, pw):
            assert user == "example"
            events.append("login")

        def send_message(self, msg):
            assert str(msg["To"]) == str(msg["From"]) == "example@naver.com"
            events.append("sent")

    monkeypatch.setattr(m.smtplib, "SMTP", Sim)
    m._send("example@naver.com", "fake", "테스트", "내용")
    assert events == ["tls", "login", "sent"]


def test_stale_report_blocked():
    with pytest.raises(HTTPException):
        m.send(m.Report(day="20000101", mode="마감 후", text="자료"))
