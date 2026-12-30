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


def test_validate_before_connect():
    with pytest.raises(HTTPException):
        m._connect("a@naver.com,other@naver.com","fake")


def test_denied_login_does_not_persist(monkeypatch):
    monkeypatch.setattr(m, "_read", lambda: None)
    monkeypatch.setattr(m, "_save", lambda *a: pytest.fail("unexpected write"))

    def reject(*args):
        raise HTTPException(409, "failed")

    monkeypatch.setattr(m, "_send", reject)
    with pytest.raises(HTTPException):
        m._connect("example@naver.com", "fake")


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
            assert user == "example@naver.com"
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


def test_self_test_and_optional_inbox_check(monkeypatch):
    saved = []
    monkeypatch.setattr(m, "_last_test", None)
    monkeypatch.setattr(m, "_read", lambda: saved[-1] if saved else None)
    monkeypatch.setattr(m, "_save", lambda u, p: saved.append((u, p)))
    monkeypatch.setattr(m, "_send", lambda *args: "<id@naver.com>")
    info = m._connect("example@naver.com", " demo value ")
    assert info["code"].startswith("AT-")
    assert "demovalue" not in str(info) and saved[0][1] == "demovalue"
    assert m.status()["code"] == info["code"]
    assert m.retest()["code"] != info["code"]

    class Inbox:
        def __init__(self, host, port, **kw):
            assert host == "imap.naver.com" and port == 993
            assert kw["ssl_context"].check_hostname

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, pw):
            assert (user, pw) == saved[0]

        def select(self, folder, readonly):
            assert folder == "INBOX" and readonly
            return ("OK", [])

        def uid(self, *args):
            assert args == ("SEARCH", None, "HEADER", "Message-ID", '"<id@naver.com>"')
            return "OK", [b"101"]

    monkeypatch.setattr(m.imaplib, "IMAP4_SSL", Inbox)
    assert m.receipt()["found"] is True


def test_no_password_in_validation_errors(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(m.router)
    app.dependency_overrides[m._desktop] = lambda: None
    client = TestClient(app)
    response = client.post("/rebound/mail/connect-inline", json={"address": "", "appPassword": "neverreturn"})
    assert response.status_code == 400 and "neverreturn" not in response.text


def test_credential_api_uses_unicode_write_and_binary_read(monkeypatch):
    import sys
    items = {}

    def write(data, flags):
        assert data["Persist"] == 2 and flags == 0
        assert isinstance(data["CredentialBlob"], str)
        items[(data["TargetName"], data["Type"])] = {
            "UserName": data["UserName"],
            "CredentialBlob": data["CredentialBlob"].encode("utf-16-le"),
        }

    mock = SimpleNamespace(CRED_TYPE_GENERIC=1, CRED_PERSIST_LOCAL_MACHINE=2, CredWrite=write,
                           CredRead=lambda key, kind, flags: items[(key, kind)])
    monkeypatch.setitem(sys.modules, "win32cred", mock)
    monkeypatch.setitem(sys.modules, "pywintypes", SimpleNamespace(error=OSError))
    m._save("example@naver.com", "dummyValue")
    assert m._read() == ("example@naver.com", "dummyValue")


@pytest.mark.parametrize("failure", ["write", "missing", "mismatch"])
def test_mail_accepted_but_unverified_storage(monkeypatch, failure):
    sent = []
    monkeypatch.setattr(m, "_last_test", None)
    monkeypatch.setattr(m, "_send", lambda *args: sent.append(1) or "<test@naver.com>")
    reads = iter([None, ("example@naver.com", "stale") if failure == "mismatch" else None])
    monkeypatch.setattr(m, "_read", lambda: next(reads))

    def save(*args):
        if failure == "write":
            error = OSError("private-test-value")
            error.winerror = 5
            raise error

    monkeypatch.setattr(m, "_save", save)
    with pytest.raises(HTTPException) as err:
        m._connect("example@naver.com", "private-test-value")
    detail = err.value.detail
    assert sent == [1] and "접수 완료" in detail and "AT-" in detail
    assert ("저장 실패 (오류 5)" if failure == "write" else "저장 확인 실패") in detail
    assert all(x not in detail for x in ("private-test-value", "example@", "stale"))


def test_update_uses_saved_address_only_after_acceptance(monkeypatch):
    saved = [("example@naver.com", "initial")]
    monkeypatch.setattr(m, "_last_test", None)
    monkeypatch.setattr(m, "_read", lambda: saved[-1])
    monkeypatch.setattr(m, "_save", lambda *pair: saved.append(pair))

    def simulate(user, pw, *args):
        assert user == "example@naver.com"
        if pw == "invalid":
            raise HTTPException(409, "인증 실패")
        return "<demo@invalid>"

    monkeypatch.setattr(m, "_send", simulate)
    with pytest.raises(HTTPException):
        m._connect(None, "invalid", replace=True)
    assert len(saved) == 1
    result = m._connect("other@naver.com", "new-value", replace=True)
    assert result["connected"] and result["version"] == 3
    assert saved[-1] == ("example@naver.com", "new-value")
    assert "new-value" not in str(result)


def test_recover_unreadable_storage_without_reading_it_again(monkeypatch):
    import sys
    deletes = []

    def unloadable():
        raise ModuleNotFoundError("sensitive unrelated detail")

    monkeypatch.setattr(m, "_load_windows_account", unloadable)
    monkeypatch.setattr(m, "_last_test", None)
    mock = SimpleNamespace(CRED_TYPE_GENERIC=1, CredDelete=lambda *args: deletes.append(args))
    monkeypatch.setitem(sys.modules, "win32cred", mock)
    info = m.status()
    assert not info["connected"] and "W-READ" in info["readError"]
    assert "sensitive" not in str(info)
    assert not m.disconnect()["connected"] and deletes == [(m._TARGET, 1, 0)]
