"""Run explicitly on Windows. Uses only a random test target, never a real mailbox."""
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

from app.api import rebound_mail as m


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager")
def test_native_credential_lifecycle(monkeypatch):
    import win32cred
    target = "AgentTrader/Test/" + secrets.token_hex(16)
    monkeypatch.setattr(m, "_TARGET", target)
    monkeypatch.setattr(m, "_last_test", None)
    monkeypatch.setattr(m, "_send", lambda *args: "<simulated@invalid>")
    assert m._read() is None
    try:
        # Exercise the old, incorrect input type on the actual installed binding.
        try:
            m._save("example@naver.com", b"invalid")
        except TypeError:
            print("Legacy binary input rejected by Windows binding")
        else:
            win32cred.CredDelete(target, win32cred.CRED_TYPE_GENERIC, 0)
        info = m._connect("example@naver.com", "fake-test-value")
        assert info["connected"] and "fake-test-value" not in str(info)
        subprocess.run([sys.executable, "-c", """
import sys
from app.api import rebound_mail as m
m._TARGET = sys.argv[1]
assert m._read() == ('example@naver.com', 'fake-test-value')
assert m.status()['connected']
""", target], cwd=Path(__file__).resolve().parents[1], check=True, timeout=30)
        updated = m._connect(None, "new-test-value", replace=True)
        assert updated["connected"] and m._read() == ("example@naver.com", "new-test-value")
        m.disconnect()
        assert m._read() is None
        print("Windows native save, read in new process, and removal passed")
    finally:
        import pywintypes
        try:
            win32cred.CredDelete(target, win32cred.CRED_TYPE_GENERIC, 0)
        except pywintypes.error as exc:
            if exc.winerror != 1168:
                raise
