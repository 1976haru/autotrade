"""KIS WebSocket 실시간 체결가(H0STCNT0) — Phase 1 (2026-12-20).

목적
  REST 폴링(30초 틱)만으로는 보유 종목 손절 반응이 최대 수십 초 늦다. KIS WebSocket
  실시간 체결가를 구독해 (1) 최신 체결가를 `RealtimePriceBook` 에 담고 (2) 보유 종목
  가격이 손절/익절선을 넘으면 *엔진 틱을 즉시 깨운다*(`on_exit_cross` 콜백).

안전 설계 (CLAUDE.md 절대 원칙)
  - 이 모듈은 주문을 *절대* 만들지 않는다. broker / OrderExecutor / route_order 호출 0.
    손절선 돌파 시 하는 일은 "엔진 틱을 앞당겨 실행" 요청뿐이며, 실제 청산 판단과
    매도는 기존 틱의 sanctioned 경로(현재가 재조회 → council → route_order)가 한다.
  - 기본 OFF (`KIS_REALTIME_WS_ENABLED=false`). LIVE 모드에서는 시작하지 않는다.
  - 연결 실패·파싱 실패는 전부 삼키고 재연결한다 — 매매 루프에 영향 없음(REST 그대로).

프로토콜 메모 (KIS 공식 예제 기준)
  - approval_key: POST {host}/oauth2/Approval  {"grant_type","appkey","secretkey"}
    (필드명이 appsecret 이 아니라 secretkey).
  - 접속: 실전 ws://ops.koreainvestment.com:21000 / 모의 :31000.
  - 구독: {"header":{approval_key,custtype:"P",tr_type:"1"(등록)/"2"(해제),
           "content-type":"utf-8"},"body":{"input":{"tr_id":"H0STCNT0","tr_key":종목}}}
  - 실시간 데이터: "0|H0STCNT0|<건수>|f0^f1^...^f45[^다음건 46필드...]"
  - JSON 메시지: 구독 응답, PINGPONG(그대로 되돌려 보내야 함).
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

_log = logging.getLogger("autotrade.kis_ws")

TR_ID_TRADE = "H0STCNT0"
WS_URL_PAPER = "ws://ops.koreainvestment.com:31000"
WS_URL_LIVE = "ws://ops.koreainvestment.com:21000"
# 세션당 실시간 등록 한도 — 공식 안내 41건. 여유 1건을 두고 40.
MAX_SUBSCRIPTIONS = 40
H0STCNT0_FIELDS = 46
# H0STCNT0 필드 위치 (공식 컬럼 순서)
_F_SYMBOL, _F_TIME, _F_PRICE = 0, 1, 2
_F_CHANGE_RATE, _F_VWAP = 5, 6
_F_OPEN, _F_HIGH, _F_LOW = 7, 8, 9
_F_ACML_VOL, _F_ACML_VALUE = 13, 14


# ── 실시간 가격 저장소 ──────────────────────────────────────────────────────
@dataclass(frozen=True)
class RealtimeTick:
    symbol: str
    price: float
    trade_time: str          # HHMMSS
    vwap: float | None
    open: float | None
    high: float | None
    low: float | None
    day_change_rate: float | None
    acml_volume: float | None
    acml_value: float | None
    received_mono: float


class RealtimePriceBook:
    """종목별 최신 실시간 체결. 단일 이벤트루프 가정(락 불필요)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._ticks: dict[str, RealtimeTick] = {}
        self.messages = 0

    def update(self, tick: RealtimeTick) -> None:
        self._ticks[tick.symbol] = tick
        self.messages += 1

    def get(self, symbol: str, *, max_age_seconds: float = 10.0) -> RealtimeTick | None:
        t = self._ticks.get(symbol)
        if t is None or (self._clock() - t.received_mono) > max_age_seconds:
            return None
        return t

    def age_seconds(self, symbol: str) -> float | None:
        t = self._ticks.get(symbol)
        return None if t is None else round(self._clock() - t.received_mono, 2)

    def clear(self) -> None:
        self._ticks.clear()


def _f(v: str) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x


def parse_trade_message(text: str, *, clock: Callable[[], float] = time.monotonic
                        ) -> list[RealtimeTick]:
    """'0|H0STCNT0|N|...' → RealtimeTick 목록. 형식이 다르면 빈 리스트(예외 없음)."""
    if not text or text[0] not in "01":
        return []
    parts = text.split("|", 3)
    if len(parts) < 4 or parts[1] != TR_ID_TRADE:
        return []
    if parts[0] == "1":       # 암호화 데이터 — 체결가 TR 은 평문이 정상. 무시.
        return []
    try:
        count = max(1, int(parts[2]))
    except ValueError:
        count = 1
    fields = parts[3].split("^")
    now = clock()
    out: list[RealtimeTick] = []
    for i in range(count):
        rec = fields[i * H0STCNT0_FIELDS:(i + 1) * H0STCNT0_FIELDS]
        if len(rec) <= _F_ACML_VALUE:
            break
        price = _f(rec[_F_PRICE])
        if not rec[_F_SYMBOL] or price is None or price <= 0:
            continue
        out.append(RealtimeTick(
            symbol=rec[_F_SYMBOL], price=price, trade_time=rec[_F_TIME],
            vwap=_f(rec[_F_VWAP]), open=_f(rec[_F_OPEN]), high=_f(rec[_F_HIGH]),
            low=_f(rec[_F_LOW]), day_change_rate=_f(rec[_F_CHANGE_RATE]),
            acml_volume=_f(rec[_F_ACML_VOL]), acml_value=_f(rec[_F_ACML_VALUE]),
            received_mono=now,
        ))
    return out


def subscribe_message(approval_key: str, symbol: str, *, subscribe: bool = True) -> str:
    return json.dumps({
        "header": {"approval_key": approval_key, "custtype": "P",
                   "tr_type": "1" if subscribe else "2", "content-type": "utf-8"},
        "body": {"input": {"tr_id": TR_ID_TRADE, "tr_key": symbol}},
    })


# ── 구독 대상 / 청산선 (엔진 틱이 게시) ─────────────────────────────────────
@dataclass
class RealtimeTargets:
    """엔진 틱이 매 틱 갱신하는 구독 우선순위·청산선. 읽기 전용 공유 상태."""

    exit_levels: dict[str, tuple[float, float]] = field(default_factory=dict)  # sym → (stop, take)
    pending: list[str] = field(default_factory=list)       # 미체결 주문 종목
    candidates: list[str] = field(default_factory=list)    # 진입 후보 (rank 순)

    def publish(self, *, exit_levels: dict[str, tuple[float, float]] | None = None,
                pending: Iterable[str] | None = None,
                candidates: Iterable[str] | None = None) -> None:
        if exit_levels is not None:
            self.exit_levels = dict(exit_levels)
        if pending is not None:
            self.pending = list(dict.fromkeys(pending))
        if candidates is not None:
            self.candidates = list(dict.fromkeys(candidates))

    def desired(self, limit: int = MAX_SUBSCRIPTIONS) -> list[str]:
        """우선순위: 보유(청산선 있음) → 미체결 → 후보. 보유는 한도를 넘어도 먼저 채운다."""
        out: list[str] = []
        for group in (list(self.exit_levels), self.pending, self.candidates):
            for s in group:
                if s and s not in out:
                    out.append(s)
        return out[:limit]


_targets = RealtimeTargets()


def get_realtime_targets() -> RealtimeTargets:
    return _targets


# ── 청산선 돌파 감시 ────────────────────────────────────────────────────────
class ExitCrossWatcher:
    """보유 종목 체결가가 손절선 이하/익절선 이상이면 콜백(엔진 깨우기). 종목별 쿨다운."""

    def __init__(self, targets: RealtimeTargets, on_cross: Callable[[str, str, float], None],
                 *, cooldown_seconds: float = 15.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._targets = targets
        self._on_cross = on_cross
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._last: dict[str, float] = {}
        self.fired = 0

    def check(self, tick: RealtimeTick) -> str | None:
        lv = self._targets.exit_levels.get(tick.symbol)
        if not lv:
            return None
        stop, take = lv
        kind = None
        if stop > 0 and tick.price <= stop:
            kind = "STOP_LOSS"
        elif take > 0 and tick.price >= take:
            kind = "TAKE_PROFIT"
        if kind is None:
            return None
        now = self._clock()
        if now - self._last.get(tick.symbol, -1e9) < self._cooldown:
            return None
        self._last[tick.symbol] = now
        self.fired += 1
        try:
            self._on_cross(tick.symbol, kind, tick.price)
        except Exception as exc:  # noqa: BLE001 — 콜백 실패가 피드를 죽이지 않음.
            _log.warning("[kis-ws] exit-cross callback failed: %s", type(exc).__name__)
        return kind


# ── 피드 (연결·구독 관리) ───────────────────────────────────────────────────
Connector = Callable[[str], Awaitable[Any]]      # url → websocket-like(send/recv/close)
ApprovalFetcher = Callable[[], Awaitable[str]]


class KisRealtimeFeed:
    """WebSocket 연결 1개로 desired() 종목을 구독 유지. 끊기면 지수 백오프 재연결."""

    def __init__(self, *, url: str, approval: ApprovalFetcher, book: RealtimePriceBook,
                 targets: RealtimeTargets, watcher: ExitCrossWatcher | None = None,
                 connector: Connector | None = None, reconcile_seconds: float = 5.0,
                 max_backoff_seconds: float = 60.0) -> None:
        self.url = url
        self._approval = approval
        self.book = book
        self.targets = targets
        self.watcher = watcher
        self._connector = connector or _default_connector
        self._reconcile = reconcile_seconds
        self._max_backoff = max_backoff_seconds
        self.subscribed: set[str] = set()
        self.connected = False
        self.reconnects = 0
        self.last_error: str | None = None
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None

    # 상태 (진단 API용)
    def status(self) -> dict:
        return {
            "connected": self.connected,
            "subscribed": sorted(self.subscribed),
            "subscribed_count": len(self.subscribed),
            "max_subscriptions": MAX_SUBSCRIPTIONS,
            "messages": self.book.messages,
            "reconnects": self.reconnects,
            "exit_cross_wakes": self.watcher.fired if self.watcher else 0,
            "last_error": self.last_error,
        }

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop = asyncio.Event()
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        self.connected = False

    async def run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                await self._session()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — 어떤 실패도 재연결로 처리.
                self.last_error = type(exc).__name__
                _log.info("[kis-ws] session ended: %s", self.last_error)
            self.connected = False
            self.subscribed.clear()
            if self._stop.is_set():
                break
            self.reconnects += 1
            delay = min(self._max_backoff, backoff) * (0.8 + 0.4 * random.random())
            backoff = min(self._max_backoff, backoff * 2)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _session(self) -> None:
        key = await self._approval()
        ws = await self._connector(self.url)
        self.connected = True
        self.last_error = None
        try:
            last_reconcile = -1e9
            while not self._stop.is_set():
                now = time.monotonic()
                if now - last_reconcile >= self._reconcile:
                    await self._sync_subscriptions(ws, key)
                    last_reconcile = now
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=self._reconcile)
                except asyncio.TimeoutError:
                    continue
                await self._handle(ws, msg)
        finally:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass

    async def _sync_subscriptions(self, ws: Any, key: str) -> None:
        want = set(self.targets.desired())
        for sym in sorted(self.subscribed - want):           # 먼저 해제(슬롯 확보)
            await ws.send(subscribe_message(key, sym, subscribe=False))
            self.subscribed.discard(sym)
        for sym in self.targets.desired():                   # 우선순위 순서로 등록
            if sym in self.subscribed or len(self.subscribed) >= MAX_SUBSCRIPTIONS:
                continue
            await ws.send(subscribe_message(key, sym, subscribe=True))
            self.subscribed.add(sym)

    async def _handle(self, ws: Any, msg: Any) -> None:
        if isinstance(msg, bytes):
            msg = msg.decode("utf-8", errors="replace")
        if not isinstance(msg, str) or not msg:
            return
        if msg[0] in "01":
            for tick in parse_trade_message(msg):
                self.book.update(tick)
                if self.watcher is not None:
                    self.watcher.check(tick)
            return
        try:
            data = json.loads(msg)
        except ValueError:
            return
        tr_id = ((data.get("header") or {}).get("tr_id") or "")
        if tr_id == "PINGPONG":
            await ws.send(msg)                                # 그대로 되돌려 연결 유지


async def _default_connector(url: str) -> Any:
    import websockets  # uvicorn[standard] 의존성으로 이미 설치됨

    return await websockets.connect(url, ping_interval=None, open_timeout=10)


async def fetch_approval_key(*, host: str, app_key: str, app_secret: str,
                             timeout: float = 10.0) -> str:
    """POST /oauth2/Approval → approval_key (주문 권한 없음, 실시간 시세 접속용)."""
    import httpx

    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.post(f"{host}/oauth2/Approval", json={
            "grant_type": "client_credentials", "appkey": app_key, "secretkey": app_secret})
        r.raise_for_status()
        key = (r.json() or {}).get("approval_key")
        if not key:
            raise RuntimeError("KIS approval_key missing")
        return str(key)


# ── 프로세스 전역 피드 (lifespan 이 시작) ──────────────────────────────────
_book = RealtimePriceBook()
_feed: KisRealtimeFeed | None = None


def get_price_book() -> RealtimePriceBook:
    return _book


def get_realtime_feed() -> KisRealtimeFeed | None:
    return _feed


def build_feed_from_settings(settings: Any, on_cross: Callable[[str, str, float], None]
                             ) -> KisRealtimeFeed | None:
    """설정이 허용할 때만 피드 생성. 기본 OFF, LIVE 모드 거부, 키 없으면 None."""
    global _feed
    if not bool(getattr(settings, "kis_realtime_ws_enabled", False)):
        return None
    if bool(getattr(settings, "enable_live_trading", False)):
        _log.warning("[kis-ws] enable_live_trading=true — realtime feed NOT started")
        return None
    app_key = str(getattr(settings, "kis_app_key", "") or "")
    app_secret = str(getattr(settings, "kis_app_secret", "") or "")
    if not app_key or not app_secret:
        return None
    from app.brokers.kis_client import LIVE_HOST, PAPER_HOST

    is_paper = bool(getattr(settings, "kis_is_paper", True))
    host = PAPER_HOST if is_paper else LIVE_HOST
    url = WS_URL_PAPER if is_paper else WS_URL_LIVE

    async def _approval() -> str:
        return await fetch_approval_key(host=host, app_key=app_key, app_secret=app_secret)

    watcher = ExitCrossWatcher(_targets, on_cross)
    _feed = KisRealtimeFeed(url=url, approval=_approval, book=_book, targets=_targets,
                            watcher=watcher)
    return _feed


def realtime_status() -> dict:
    if _feed is None:
        return {"enabled": False}
    return {"enabled": True, **_feed.status()}
