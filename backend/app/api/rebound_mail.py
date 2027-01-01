"""Naver self-mail for the desktop session. Never echo credentials or raw mail errors."""
import datetime as dt
import imaplib
import os
import re
import secrets
import smtplib
import ssl
import threading
from email.message import EmailMessage
from email.utils import formatdate
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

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


_last_test = None


class Report(BaseModel):
    day: str = Field(pattern=r"^[0-9]{8}$")
    mode: Literal["아침 재점검", "장중 잠정", "마감 후", "배당 일정"]
    text: str = Field(min_length=1, max_length=12000)


def _read():
    try:
        return _load_windows_account()
    except Exception as exc:
        number = getattr(exc, "winerror", None)
        detail = str(number) if isinstance(number, int) else (
            "모듈" if isinstance(exc, ImportError) else "형식" if isinstance(exc, (UnicodeError, ValueError, TypeError))
            else "저장소")
        raise HTTPException(503, f"Windows 메일 정보 읽기 실패 [W-READ · {detail}]. "
                                 "네이버 인증 전입니다. 저장된 메일 연결을 초기화한 뒤 다시 연결하세요.") from None


def _load_windows_account():
    import win32cred
    import pywintypes
    try:
        item = win32cred.CredRead(_TARGET, win32cred.CRED_TYPE_GENERIC, 0)
    except pywintypes.error as exc:
        if exc.winerror == 1168:
            return None
        raise
    user = item["UserName"]
    pw = item["CredentialBlob"].decode("utf-16-le")
    if not _ADDRESS.fullmatch(user) or not pw or not pw.isascii() or not pw.isprintable():
        raise ValueError("invalid stored account")
    return user, pw


def _save(user, pw):
    import win32cred
    # CredWrite takes Unicode and encodes it internally. CredRead returns bytes.
    win32cred.CredWrite({"Type": win32cred.CRED_TYPE_GENERIC, "TargetName": _TARGET,
                         "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE, "UserName": user,
                         "CredentialBlob": pw}, 0)


def _send(user, pw, subject, body):
    if not _ADDRESS.fullmatch(user):
        raise HTTPException(400, "본인 네이버 주소를 확인하세요.")
    msg = EmailMessage()
    prefix = "배당 일정" if subject.endswith(" 배당 일정") else "반등 후보"
    msg["Subject"] = f"[Agent Trader {prefix}] " + subject
    msg["From"] = msg["To"] = user
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = f"<agenttrader-{secrets.token_hex(16)}@naver.com>"
    msg.set_content(body)
    phase = "접속"
    accepted = False
    try:
        with smtplib.SMTP("smtp.naver.com", 587, timeout=12) as server:
            phase = "보안 연결"
            server.starttls(context=ssl.create_default_context())
            phase = "인증"
            server.login(user, pw)
            phase = "발송"
            if server.send_message(msg):
                raise HTTPException(502, "네이버에서 수신 주소를 거부했습니다. 주소를 확인하세요.")
            accepted = True
    except smtplib.SMTPAuthenticationError:
        raise HTTPException(409, "네이버 인증 실패 · 2단계 인증, IMAP/SMTP 사용 및 앱 비밀번호를 확인하세요.") from None
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
        raise HTTPException(502, "네이버가 발송을 거절했습니다. 메일 주소와 발송 제한을 확인하세요.") from None
    except (OSError, smtplib.SMTPException, UnicodeError):
        if not accepted:
            detail = {"접속": "smtp.naver.com 587번 포트 연결을 확인하세요.",
                      "보안 연결": "PC의 날짜와 네트워크 보안 설정을 확인하세요.",
                      "인증": "네이버 IMAP/SMTP 설정과 앱 비밀번호를 확인하세요.",
                      "발송": "접수 여부가 불분명합니다. 다시 보내기 전에 전체메일을 검색하세요."}
            raise HTTPException(502, f"네이버 {phase} 오류 · {detail[phase]}") from None
    return str(msg["Message-ID"])


def _test(user, pw):
    global _last_test
    code = "AT-" + secrets.token_hex(4).upper()
    mid = _send(user, pw, "연결 확인 " + code,
                "Agent Trader 테스트 메일입니다. 확인 번호 " + code + "\n자동 발송 여부는 앱의 예약 상태에서 확인하세요.")
    _last_test = (user, code, mid)
    return code


def _check_inbox(user, pw, mid):
    try:
        with imaplib.IMAP4_SSL("imap.naver.com", 993, ssl_context=ssl.create_default_context(), timeout=12) as inbox:
            inbox.login(user, pw)
            if inbox.select("INBOX", readonly=True)[0] != "OK":
                raise imaplib.IMAP4.error("select")
            code, ids = inbox.uid("SEARCH", None, "HEADER", "Message-ID", '"' + mid + '"')
            if code != "OK":
                raise imaplib.IMAP4.error("search")
            return bool(ids and ids[0] and ids[0].strip())
    except (OSError, imaplib.IMAP4.error, UnicodeError):
        raise HTTPException(502, "받은메일함 조회 실패 · 네이버 IMAP 사용 설정을 확인하거나 전체메일에서 확인 번호를 검색하세요.") from None


def _exclusive():
    if not _gate.acquire(blocking=False):
        raise HTTPException(409, "다른 메일 작업이 진행 중입니다.")
    try:
        yield
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(500, "메일 처리 중 오류 [M-APP]. 다시 보내기 전에 받은메일함을 확인하세요.") from None
    finally:
        _gate.release()


def _status(result):
    code = _last_test[1] if result and _last_test and result[0] == _last_test[0] else None
    return {"version": 3, "connected": bool(result), "mask": result[0][:2] + "***@naver.com" if result else "", "code": code}


@router.post("/status")
def status(_=Depends(_exclusive)):
    try:
        return _status(_read())
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return {**_status(None), "readError": exc.detail}


def _connect(user, pw, *, replace=False):
    if replace:
        current = _read()
        if not current:
            raise HTTPException(409, "저장된 연결이 없습니다. 주소와 앱 비밀번호를 다시 입력하세요.")
        user = current[0]
    if not isinstance(user, str) or not isinstance(pw, str):
        raise HTTPException(400, "주소와 애플리케이션 비밀번호를 입력하세요.")
    user = user.strip().lower()
    pw = pw.strip().replace(" ", "")
    if not _ADDRESS.fullmatch(user):
        raise HTTPException(400, "본인 네이버 메일 주소를 확인하세요.")
    if not pw or len(pw) > 128 or not pw.isascii() or not pw.isprintable():
        raise HTTPException(400, "네이버 애플리케이션 비밀번호를 다시 입력하세요.")
    old = current if replace else _read()
    if old and old[0] != user:
        raise HTTPException(409, "기존 메일 연결을 해제한 뒤 주소를 변경하세요.")
    code = _test(user, pw)
    phase = "저장"
    try:
        _save(user, pw)
        phase = "저장 확인"
        saved = _read()
        if saved != (user, pw):
            raise ValueError("credential round trip failed")
    except Exception as exc:
        number = getattr(exc, "winerror", None)
        detail = f" (오류 {number})" if isinstance(number, int) else ""
        raise HTTPException(500, f"테스트 메일 접수 완료 · {code} · Windows 자격 증명 {phase} 실패{detail}. "
                                 "자동 발송을 켜기 전에 메일 연결 상태를 확인하세요.") from None
    return _status(saved)


@router.post("/connect-inline")
async def connect(request: Request, _=Depends(_exclusive)):
    # Avoid validation responses containing an input field or the original JSON.
    try:
        raw = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(400, "메일 입력 형식을 확인하세요.") from None
    if not isinstance(raw, dict):
        raise HTTPException(400, "메일 입력 형식을 확인하세요.")
    return await run_in_threadpool(_connect, raw.get("address"), raw.pop("appPassword", None),
                                   replace=raw.get("replacePassword") is True)


@router.post("/test")
def retest(_=Depends(_exclusive)):
    account = _read()
    if not account:
        raise HTTPException(409, "먼저 네이버 메일을 연결하세요.")
    _test(*account)
    return _status(account)


@router.post("/receipt")
def receipt(_=Depends(_exclusive)):
    account = _read()
    if not account or not _last_test or account[0] != _last_test[0]:
        raise HTTPException(409, "이번 실행에서 먼저 테스트 메일을 보내세요.")
    return {"code": _last_test[1], "found": _check_inbox(*account, _last_test[2])}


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
    global _last_test
    # Remove only this app's entry, even if its contents can no longer be read.
    try:
        import win32cred
        win32cred.CredDelete(_TARGET, win32cred.CRED_TYPE_GENERIC, 0)
    except Exception as exc:
        if getattr(exc, "winerror", None) != 1168:
            raise HTTPException(503, "이 PC에서 메일 연결을 해제하지 못했습니다 [W-DELETE]. "
                                     "Windows 자격 증명 관리자에서 AgentTrader/Rebound/Naver/v1 항목을 확인하세요.") from None
    _last_test = None
    return _status(None)


@router.post("/dividends")
async def dividends():
    from .rebound_dividend import calendar
    from .routes_rebound import CODES
    return await calendar(dt.datetime.now(_tz).date(), CODES)
