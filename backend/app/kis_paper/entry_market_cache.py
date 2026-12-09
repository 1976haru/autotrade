"""관찰 후 진입 — 유니버스 시세 스냅샷 캐시 (프로세스 메모리, 거래일 단위).

스캔 틱(30초마다 10종목 회전)과 사전 스윕이 받은 KIS 현재가를 종목별 최신값으로
모은다. 진입 필터는 이 캐시로 거래대금 순위(백분위)·테마 자금 합계·대장주 등락을
계산한다. 일봉 20일 평균 거래대금·기관 추정 순매수도 여기서 하루/10분 단위로 캐시.

read-only 시세 데이터만 다룬다 — broker 주문 / route_order import 0건.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.scheduler.market_clock import to_kst

# 수급 데이터 가용성 판정 기준.
PROGRAM_MIN_SAMPLES = 20         # 거래대금>0 스냅샷이 이만큼 쌓였는데 프로그램 순매수가 전부 None/0 → UNAVAILABLE
INSTITUTION_MIN_ATTEMPTS = 3     # 추정가집계 호출이 이만큼 실패만 했으면 UNAVAILABLE
INSTITUTION_TTL_SEC = 600        # 종목당 10분에 1회 이하


@dataclass(frozen=True)
class EntrySnapshot:
    symbol: str
    price: float
    fetched_at: datetime
    open_price: float | None = None
    prev_close: float | None = None
    high: float | None = None
    low: float | None = None
    vwap: float | None = None
    volume: float | None = None
    trading_value: float | None = None
    program_net_buy_qty: float | None = None
    foreign_net_buy_qty: float | None = None
    day_change_rate: float | None = None   # % (KIS prdy_ctrt)

    def age_sec(self, now: datetime) -> float:
        return max(0.0, (now - self.fetched_at).total_seconds())


@dataclass
class _PresweepState:
    started_at: datetime | None = None
    finished_at: datetime | None = None
    total: int = 0
    done: int = 0
    failed: int = 0
    running: bool = False

    def to_dict(self) -> dict[str, Any]:
        dur = None
        if self.started_at and self.finished_at:
            dur = round((self.finished_at - self.started_at).total_seconds(), 1)
        return {
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "total": self.total, "done": self.done, "failed": self.failed,
            "running": self.running, "duration_sec": dur,
            "progress": (round(self.done / self.total, 3) if self.total else 0.0),
        }


@dataclass
class _DayState:
    trading_date: str
    snapshots: dict[str, EntrySnapshot] = field(default_factory=dict)
    avg_value_20d: dict[str, float | None] = field(default_factory=dict)
    institution: dict[str, tuple[datetime, float | None, bool]] = field(default_factory=dict)
    program_samples: int = 0
    program_nonzero: int = 0
    inst_attempts: int = 0
    inst_ok: int = 0
    presweep: _PresweepState = field(default_factory=_PresweepState)
    council_last: dict[str, str] = field(default_factory=dict)


_lock = threading.Lock()
_state: _DayState | None = None


def _day(now: datetime) -> _DayState:
    global _state
    d = to_kst(now).date().isoformat()
    if _state is None or _state.trading_date != d:
        _state = _DayState(trading_date=d)
    return _state


def reset_for_tests() -> None:
    global _state
    with _lock:
        _state = None


def record_quote(quote: Any, *, now: datetime) -> EntrySnapshot | None:
    """KisRealtimeQuote(ok) → 스냅샷 저장. 가격 없으면 무시."""
    price = getattr(quote, "price", None)
    if price is None or float(price) <= 0:
        return None
    snap = EntrySnapshot(
        symbol=str(quote.symbol), price=float(price), fetched_at=now,
        open_price=getattr(quote, "open_price", None),
        prev_close=getattr(quote, "prev_close", None),
        high=getattr(quote, "high", None), low=getattr(quote, "low", None),
        vwap=getattr(quote, "vwap", None), volume=getattr(quote, "volume", None),
        trading_value=getattr(quote, "trading_value", None),
        program_net_buy_qty=getattr(quote, "program_net_buy_qty", None),
        foreign_net_buy_qty=getattr(quote, "foreign_net_buy_qty", None),
        day_change_rate=getattr(quote, "day_change_rate", None),
    )
    with _lock:
        st = _day(now)
        st.snapshots[snap.symbol] = snap
        if snap.trading_value and snap.trading_value > 0:
            st.program_samples += 1
            if snap.program_net_buy_qty not in (None, 0, 0.0):
                st.program_nonzero += 1
    return snap


def put_snapshot_for_tests(snap: EntrySnapshot, *, now: datetime) -> None:
    with _lock:
        st = _day(now)
        st.snapshots[snap.symbol] = snap
        if snap.trading_value and snap.trading_value > 0:
            st.program_samples += 1
            if snap.program_net_buy_qty not in (None, 0, 0.0):
                st.program_nonzero += 1


def snapshots(now: datetime) -> dict[str, EntrySnapshot]:
    with _lock:
        return dict(_day(now).snapshots)


def set_avg_value_20d(symbol: str, value: float | None, *, now: datetime) -> None:
    with _lock:
        _day(now).avg_value_20d[str(symbol)] = value


def avg_value_20d(symbol: str, *, now: datetime) -> tuple[bool, float | None]:
    """(조회했는지, 값)."""
    with _lock:
        st = _day(now)
        if symbol in st.avg_value_20d:
            return True, st.avg_value_20d[symbol]
        return False, None


def institution_cached(symbol: str, *, now: datetime) -> tuple[bool, float | None]:
    """(TTL 안의 캐시가 있는지, 기관 추정 순매수 수량)."""
    with _lock:
        hit = _day(now).institution.get(symbol)
    if hit is None:
        return False, None
    at, qty, _ok = hit
    if (now - at).total_seconds() >= INSTITUTION_TTL_SEC:
        return False, qty
    return True, qty


def record_institution(symbol: str, qty: float | None, ok: bool, *, now: datetime) -> None:
    with _lock:
        st = _day(now)
        st.institution[symbol] = (now, qty, ok)
        st.inst_attempts += 1
        if ok:
            st.inst_ok += 1


def record_council_action(symbol: str, action: str, *, now: datetime) -> None:
    with _lock:
        _day(now).council_last[str(symbol)] = str(action)


def council_actions(now: datetime) -> dict[str, str]:
    with _lock:
        return dict(_day(now).council_last)


def flow_availability(now: datetime) -> dict[str, str]:
    """{"program": A/U/UNKNOWN, "institution": ..., "flow_status": ...}."""
    with _lock:
        st = _day(now)
        ps, pn, ia, io = st.program_samples, st.program_nonzero, st.inst_attempts, st.inst_ok
    if pn > 0:
        program = "AVAILABLE"
    elif ps >= PROGRAM_MIN_SAMPLES:
        program = "UNAVAILABLE"
    else:
        program = "UNKNOWN"
    if io > 0:
        inst = "AVAILABLE"
    elif ia >= INSTITUTION_MIN_ATTEMPTS:
        inst = "UNAVAILABLE"
    else:
        inst = "UNKNOWN"
    if "AVAILABLE" in (program, inst):
        status = "AVAILABLE"
    elif program == "UNAVAILABLE" and inst != "AVAILABLE":
        status = "UNAVAILABLE"
    else:
        status = "UNKNOWN"
    return {"program": program, "institution": inst, "flow_status": status,
            "program_samples": ps, "program_nonzero": pn,
            "institution_attempts": ia, "institution_ok": io}


def presweep_state(now: datetime) -> _PresweepState:
    with _lock:
        return _day(now).presweep


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


__all__ = [
    "EntrySnapshot", "record_quote", "snapshots", "reset_for_tests",
    "put_snapshot_for_tests", "set_avg_value_20d", "avg_value_20d",
    "institution_cached", "record_institution", "flow_availability",
    "presweep_state", "record_council_action", "council_actions",
    "PROGRAM_MIN_SAMPLES", "INSTITUTION_MIN_ATTEMPTS", "INSTITUTION_TTL_SEC",
]
