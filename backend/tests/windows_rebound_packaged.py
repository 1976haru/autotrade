"""Smoke-test the real packaged backend on a fresh hosted Windows runner only."""
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows package")
def test_frozen_mail_status(tmp_path):
    if os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted":
        pytest.fail("Only run on a disposable GitHub-hosted Windows runner")
    import pywintypes
    import win32cred
    from app.api import rebound_mail as mail
    exe = Path(__file__).resolve().parents[2] / "src-tauri/binaries/autotrade-backend/autotrade-backend.exe"
    assert exe.is_file()
    # Never replace a preexisting entry. No mail delivery or trading calls.
    assert mail._read() is None
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    ident = secrets.token_hex(16)
    env = dict(os.environ, APPDATA=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               AUTOTRADE_BACKEND_PORT=str(port), AUTOTRADE_INSTANCE_ID=ident)
    for key in ("PYTHONPATH", "PYTHONHOME"):
        env.pop(key, None)
    base = f"http://127.0.0.1:{port}"

    def call(action):
        req = Request(base + "/api/rebound/mail/" + action, data=b"{}",
                      headers={"Content-Type": "application/json", "Origin": "http://tauri.localhost",
                               "X-Rebound-Instance": ident})
        with urlopen(req, timeout=8) as response:
            return json.load(response)

    proc = subprocess.Popen([str(exe), "--host", "127.0.0.1", "--port", str(port)],
                            cwd=tmp_path, env=env)
    seeded = False
    try:
        for _ in range(120):
            assert proc.poll() is None, "Packaged backend exited during startup"
            try:
                with urlopen(base + "/health", timeout=2) as response:
                    assert json.load(response)["instance_id"] == ident
                break
            except (URLError, TimeoutError):
                time.sleep(0.5)
        else:
            pytest.fail("Packaged backend did not start")
        assert call("status") == mail._status(None)
        mail._save("example@naver.com", "only-for-testing")
        seeded = True
        result = call("status")
        assert result == {"version": 3, "connected": True, "mask": "ex***@naver.com", "code": None}
        assert call("disconnect") == mail._status(None)
        assert mail._read() is None
        seeded = False
        print("Frozen EXE verified: empty, saved credential read with timestamp, disconnect")
    finally:
        proc.terminate()
        proc.wait(timeout=15)
        if seeded:
            try:
                win32cred.CredDelete(mail._TARGET, win32cred.CRED_TYPE_GENERIC, 0)
            except pywintypes.error as exc:
                if exc.winerror != 1168:
                    raise
