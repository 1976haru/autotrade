"""Desktop only. The password goes from a native dialog to Windows Credential Manager."""
import ctypes as ct
import datetime as dt
import os
import re
import smtplib
import ssl
import threading
from email.message import EmailMessage
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

_TARGET = "AgentTrader/Rebound/Naver/v1"
_ADDRESS = re.compile(r"[A-Za-z0-9._-]{2,40}@naver\.com", re.I | re.ASCII)
_gate = threading.Lock()
_tz = dt.timezone(dt.timedelta(hours=9))


def _desktop(request: Request):
    origin = request.headers.get("origin")
    ident = os.getenv("AUTOTRADE_INSTANCE_ID")
    if (os.name != "nt" or not request.client or request.client.host != "127.0.0.1"
            or origin not in ("http://tauri.localhost", "https://tauri.localhost", "tauri://localhost")
            or not ident or request.headers.get("x-rebound-instance") != ident):
        raise HTTPException(403, "실행 중인 Windows Agent Trader에서만 메일을 설정할 수 있습니다.")


router = APIRouter(prefix="/rebound/mail", dependencies=[Depends(_desktop)])


class Connect(BaseModel):
    address: str = Field(max_length=60)


class Report(BaseModel):
    day: str = Field(pattern=r"^[0-9]{8}$")
    mode: Literal["아침 재점검", "장중 잠정", "마감 후"]
    text: str = Field(min_length=1, max_length=6000)


def _prompt(address):
    class Info(ct.Structure):
        _fields_ = [("size", ct.c_uint32), ("parent", ct.c_void_p), ("message", ct.c_wchar_p),
                    ("caption", ct.c_wchar_p), ("banner", ct.c_void_p)]

    dialog = Info(ct.sizeof(Info), None, address + "의 네이버 애플리케이션 비밀번호를 입력하세요.\n"
                  "계정 로그인 비밀번호는 입력하지 마세요. 테스트 메일 한 통을 본인에게 보냅니다.",
                  "Agent Trader | 네이버 메일 연결", None)
    name = ct.create_unicode_buffer(address, 514)
    pw = ct.create_unicode_buffer(256)
    fn = ct.windll.credui.CredUIPromptForCredentialsW
    fn.argtypes = [ct.POINTER(Info), ct.c_wchar_p, ct.c_void_p, ct.c_uint32, ct.c_wchar_p,
                   ct.c_uint32, ct.c_wchar_p, ct.c_uint32, ct.c_void_p, ct.c_uint32]
    fn.restype = ct.c_uint32
    try:
        # GENERIC_CREDENTIALS | ALWAYS_SHOW_UI | DO_NOT_PERSIST | KEEP_USERNAME
        status = fn(ct.byref(dialog), _TARGET, None, 0, name, len(name), pw, len(pw), None, 0x140082)
        if status == 1223:
            raise HTTPException(409, "연결을 취소했습니다.")
        if status or name.value.lower() != address or not pw.value:
            raise HTTPException(400, "네이버 주소와 애플리케이션 비밀번호를 확인하세요.")
        return pw.value
    finally:
        ct.memset(ct.addressof(pw), 0, ct.sizeof(pw))


def _read():
    import win32cred
    import pywintypes
    try:
        item = win32cred.CredRead(_TARGET, win32cred.CRED_TYPE_GENERIC, 0)
    except pywintypes.error as exc:
        if exc.winerror == 1168:
            return None
        raise
    user = item["UserName"]
    if not _ADDRESS.fullmatch(user):
        raise HTTPException(409, "네이버 메일을 다시 연결하세요.")
    return user, item["CredentialBlob"].decode("utf-16-le")


def _save(user, pw):
    import win32cred
    win32cred.CredWrite({"Type": win32cred.CRED_TYPE_GENERIC, "TargetName": _TARGET,
                         "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE, "UserName": user,
                         "CredentialBlob": pw.encode("utf-16-le")}, 0)


def _send(user, pw, subject, body):
    if not _ADDRESS.fullmatch(user):
        raise HTTPException(400, "본인 네이버 주소를 확인하세요.")
    msg = EmailMessage()
    msg["Subject"] = "[Agent Trader 반등 후보] " + subject
    msg["From"] = msg["To"] = user
    msg.set_content(body)
    try:
        with smtplib.SMTP("smtp.naver.com", 587, timeout=15) as server:
            server.starttls(context=ssl.create_default_context())
            server.login(user.split("@")[0], pw)
            server.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        raise HTTPException(409, "네이버 2단계 인증, IMAP/SMTP 사용 및 앱 비밀번호를 확인하세요.") from None
    except (OSError, smtplib.SMTPException, UnicodeError):
        raise HTTPException(502, "네이버 발송 결과를 확인할 수 없습니다. 받은메일함을 먼저 확인하세요.") from None


def _exclusive():
    if not _gate.acquire(blocking=False):
        raise HTTPException(409, "다른 메일 작업이 진행 중입니다.")
    try:
        yield
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(500, "Windows 자격 증명 관리자 또는 메일 연결을 확인하세요.") from None
    finally:
        _gate.release()


@router.post("/status")
def status(_=Depends(_exclusive)):
    result = _read()
    return {"connected": bool(result), "mask": result[0][:2] + "***@naver.com" if result else ""}


@router.post("/connect")
def connect(data: Connect, _=Depends(_exclusive)):
    user = data.address.strip().lower()
    if not _ADDRESS.fullmatch(user):
        raise HTTPException(400, "본인 네이버 메일 주소를 입력하세요.")
    pw = _prompt(user)
    _send(user, pw, "연결 확인", "네이버 메일 연결 테스트입니다. 자동 발송은 프로그램에서 따로 켜 주세요.")
    _save(user, pw)
    return {"connected": True, "mask": user[:2] + "***@naver.com"}


@router.post("/send")
def send(report: Report, _=Depends(_exclusive)):
    if report.day != dt.datetime.now(_tz).strftime("%Y%m%d"):
        raise HTTPException(409, "오늘 자료로 다시 조회하세요.")
    account = _read()
    if not account:
        raise HTTPException(409, "먼저 네이버 메일을 연결하세요.")
    _send(*account, report.day + " " + report.mode, report.text)
    return {"sent": True}


@router.post("/disconnect")
def disconnect(_=Depends(_exclusive)):
    import win32cred
    if _read():
        win32cred.CredDelete(_TARGET, win32cred.CRED_TYPE_GENERIC, 0)
    return {"connected": False, "mask": ""}
