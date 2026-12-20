"""관찰 후 진입 — 런타임 접착층 (캐시·테마·일정 → 순수 필터 입력).

- build_entry_context / build_candidate : entry_market_cache + theme catalog + IntradayPolicy
- maybe_start_presweep : entry_open−10분부터 유니버스 전체 현재가(+일봉 20일 평균) 1회 스윕
  (백그라운드 task, 기존 KisClient rate limiter 공유, 틱 루프 비차단, 실패 종목은 건너뜀)
- fetch_institution_estimate : 10:00 이후, 종목당 10분 1회 이하, 실패는 '데이터 없음'

read-only 시세 조회만 — 주문 / route_order / OrderExecutor import 0건.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from functools import lru_cache
from typing import Any, Callable, Iterable

from app.kis_paper import entry_market_cache as cache
from app.kis_paper.entry_config import EntryConfig
from app.kis_paper.entry_filters import (
    EntryCandidate,
    EntryContext,
    effective_entry_open,
    leading_themes,
    value_percentiles,
)
from app.scheduler.market_clock import to_kst

_log = logging.getLogger("autotrade.entry_runtime")

INSTITUTION_FIRST_MINUTES = 60      # 기관 가집계 첫 집계 10:00 (개장 + 60분)
PRESWEEP_LEAD_MINUTES = 10
_presweep_tasks: dict[str, asyncio.Task] = {}


@lru_cache(maxsize=1)
def _catalog_maps() -> tuple[dict[str, str], dict[str, str], dict[str, int]]:
    try:
        from app.theme_filter.catalog import get_theme_catalog
        from app.universe.default_universe import FALLBACK_MARKET_CAP_TOP402
        cat = get_theme_catalog()
        names = {s: v.name for s, v in cat.symbols.items()}
        themes = {s: v.primary_theme for s, v in cat.symbols.items()}
        order = {s: i for i, s in enumerate(FALLBACK_MARKET_CAP_TOP402)}
        return names, themes, order
    except Exception as exc:  # noqa: BLE001 — catalog 실패는 테마/이름 없이 진행.
        _log.warning("[entry] theme catalog unavailable: %s", type(exc).__name__)
        return {}, {}, {}


def symbol_name(symbol: str) -> str:
    return _catalog_maps()[0].get(str(symbol), "")


def symbol_theme(symbol: str) -> str:
    return _catalog_maps()[1].get(str(symbol), "")


def schedule_times(settings: Any, now: datetime) -> tuple[time, time, time] | None:
    """(session_open, session_close, entry_start) — 거래일이 아니면 None."""
    from app.scheduler.intraday_session import IntradayPolicy
    sch = IntradayPolicy.from_settings(settings).schedule(now)
    if sch.session_open is None or sch.session_close is None or sch.entry_start is None:
        return None
    return sch.session_open, sch.session_close, sch.entry_start


def build_entry_context(
    *, settings: Any, cfg: EntryConfig, now: datetime, universe: Iterable[str] | None = None,
) -> EntryContext | None:
    times = schedule_times(settings, now)
    if times is None:
        return None
    session_open, session_close, entry_start = times
    entry_open = effective_entry_open(cfg, entry_start=entry_start, session_open=session_open)
    snaps = cache.snapshots(now)
    allowed = set(universe) if universe is not None else None
    fresh = {s: v for s, v in snaps.items()
             if (allowed is None or s in allowed) and v.age_sec(now) <= cfg.entry_rank_max_age_sec}
    values = {s: v.trading_value for s, v in fresh.items()}
    _names, themes, order = _catalog_maps()
    day_change: dict[str, float | None] = {}
    for s, v in fresh.items():
        if v.day_change_rate is not None:
            day_change[s] = float(v.day_change_rate) / 100.0
        elif v.prev_close:
            day_change[s] = (v.price - v.prev_close) / v.prev_close
        else:
            day_change[s] = None
    lead, leader_up = leading_themes(
        values=values, primary_theme=themes, order_index=order,
        day_change=day_change, top_k=cfg.entry_theme_top_k,
    )
    fa = cache.flow_availability(now)
    return EntryContext(
        now_kst=to_kst(now), session_open=session_open, session_close=session_close,
        entry_open=entry_open or entry_start, value_percentile=value_percentiles(values),
        leading_themes=lead, theme_leader_up=leader_up,
        program_available=fa["program"], flow_status=fa["flow_status"],
    )


def build_candidate(
    symbol: str, *, now: datetime, quote: Any = None, institution_qty: float | None = None,
) -> EntryCandidate | None:
    """이번 틱 시세(quote) 우선, 없으면 캐시 스냅샷으로 후보 구성."""
    snap = cache.snapshots(now).get(str(symbol))
    src = quote if quote is not None and getattr(quote, "price", None) else snap
    if src is None:
        return None
    age = 0.0 if src is quote else snap.age_sec(now)
    _has, avg = cache.avg_value_20d(str(symbol), now=now)
    return EntryCandidate(
        symbol=str(symbol), price=float(src.price), name=symbol_name(symbol),
        primary_theme=symbol_theme(symbol),
        open_price=getattr(src, "open_price", None), prev_close=getattr(src, "prev_close", None),
        low=getattr(src, "low", None), vwap=getattr(src, "vwap", None),
        trading_value=getattr(src, "trading_value", None),
        program_net_buy_qty=getattr(src, "program_net_buy_qty", None),
        foreign_net_buy_qty=getattr(src, "foreign_net_buy_qty", None),
        day_change_rate=getattr(src, "day_change_rate", None),
        snapshot_age_sec=age, avg_daily_value_20d=avg,
        institution_net_buy_qty=institution_qty,
    )


# ── 일봉 20일 평균 거래대금 (하루 1회 캐시) ─────────────────────────────────

async def ensure_avg_value_20d(symbol: str, *, client: Any, now: datetime) -> float | None:
    has, value = cache.avg_value_20d(symbol, now=now)
    if has:
        return value
    reader = getattr(client, "inquire_daily_itemchartprice", None)
    if not callable(reader):
        cache.set_avg_value_20d(symbol, None, now=now)
        return None
    from app.market_data.kis_entry_data import (
        average_daily_trading_value,
        parse_daily_trading_values,
    )
    kst = to_kst(now)
    today = kst.strftime("%Y%m%d")
    start = (kst - timedelta(days=45)).strftime("%Y%m%d")
    end = (kst - timedelta(days=1)).strftime("%Y%m%d")
    try:
        raw = await asyncio.wait_for(
            reader(symbol, start_date=start, end_date=end), timeout=15.0)
        value = average_daily_trading_value(
            parse_daily_trading_values(raw if isinstance(raw, dict) else {}),
            before_date=today)
    except Exception as exc:  # noqa: BLE001 — 실패는 '평균 없음'(절대 기준만 사용)
        _log.info("[entry] daily avg unavailable for %s: %s", symbol, type(exc).__name__)
        value = None
    cache.set_avg_value_20d(symbol, value, now=now)
    return value


# ── 기관 추정 가집계 (10:00 이후, 종목당 10분 1회 이하) ──────────────────────

async def fetch_institution_estimate(
    symbol: str, *, client: Any, now: datetime, session_open: time,
) -> float | None:
    kst = to_kst(now)
    opened = datetime.combine(kst.date(), session_open, tzinfo=kst.tzinfo)
    if (kst - opened).total_seconds() / 60.0 < INSTITUTION_FIRST_MINUTES:
        return None   # 10:00 집계 전 — 데이터 없음 취급
    fresh, qty = cache.institution_cached(symbol, now=now)
    if fresh:
        return qty
    reader = getattr(client, "inquire_investor_trend_estimate", None)
    if not callable(reader):
        return None
    from app.market_data.kis_entry_data import parse_investor_estimate
    try:
        raw = await asyncio.wait_for(reader(symbol), timeout=5.0)
        parsed = parse_investor_estimate(raw if isinstance(raw, dict) else {})
        qty = parsed.get("institution_qty")
        cache.record_institution(symbol, qty, qty is not None, now=now)
        return qty
    except Exception as exc:  # noqa: BLE001 — 호출 실패가 루프를 멈추지 않는다.
        _log.info("[entry] investor estimate unavailable for %s: %s", symbol, type(exc).__name__)
        cache.record_institution(symbol, None, False, now=now)
        return None


# ── 사전 스윕 ───────────────────────────────────────────────────────────────

async def run_presweep(
    symbols: list[str], *, client: Any, now_fn: Callable[[], datetime],
    concurrency: int = 2, include_daily: bool = True,
) -> dict[str, Any]:
    """유니버스 전체 현재가(+일봉 평균) 1회 조회. 실패 종목은 건너뛰고 나머지로 순위."""
    from app.core.rate_limiter import KIS_CALL_SOURCE
    from app.market_data.kis_realtime import fetch_realtime_quote

    KIS_CALL_SOURCE.set("presweep")   # 관측 전용: 이 task 의 KIS 호출 = 사전조회

    start = now_fn()
    st = cache.presweep_state(start)
    st.started_at, st.finished_at = start, None
    st.total, st.done, st.failed, st.running = len(symbols), 0, 0, True
    sem = asyncio.Semaphore(max(1, min(4, int(concurrency))))

    async def _one(sym: str) -> None:
        async with sem:
            try:
                now = now_fn()
                q = await asyncio.wait_for(
                    fetch_realtime_quote(sym, client=client, now=now, market_is_open=True),
                    timeout=20.0)
                if q.ok:
                    cache.record_quote(q, now=now)
                else:
                    st.failed += 1
                if include_daily:
                    await ensure_avg_value_20d(sym, client=client, now=now)
            except Exception as exc:  # noqa: BLE001
                st.failed += 1
                _log.info("[entry] presweep %s failed: %s", sym, type(exc).__name__)
            finally:
                st.done += 1

    try:
        await asyncio.gather(*(_one(s) for s in symbols))
    finally:
        st.running = False
        st.finished_at = now_fn()
    out = st.to_dict()
    _log.info("[entry] presweep done: %d symbols, %d failed, %.1fs",
              out["total"], out["failed"], out["duration_sec"] or 0.0)
    return out


def presweep_due(*, cfg: EntryConfig, settings: Any, now: datetime) -> bool:
    if not cfg.observe:
        return False
    times = schedule_times(settings, now)
    if times is None:
        return False
    session_open, session_close, entry_start = times
    entry_open = effective_entry_open(cfg, entry_start=entry_start, session_open=session_open)
    if entry_open is None:
        return False
    start_at = (datetime.combine(to_kst(now).date(), entry_open)
                - timedelta(minutes=PRESWEEP_LEAD_MINUTES)).time()
    t = to_kst(now).time()
    return start_at <= t < session_close


def maybe_start_presweep(
    *, cfg: EntryConfig, settings: Any, now: datetime, symbols: list[str], client: Any,
) -> bool:
    """조건이 맞으면 하루 1회 백그라운드 스윕 task 를 띄운다(틱은 기다리지 않음)."""
    if client is None or not callable(getattr(client, "get_price", None)):
        return False
    if not presweep_due(cfg=cfg, settings=settings, now=now):
        return False
    day = to_kst(now).date().isoformat()
    if day in _presweep_tasks:
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    from datetime import timezone
    _presweep_tasks.clear()
    _presweep_tasks[day] = loop.create_task(run_presweep(
        list(symbols), client=client, now_fn=lambda: datetime.now(timezone.utc)))
    return True


def reset_for_tests() -> None:
    for t in _presweep_tasks.values():
        if not t.done():
            t.cancel()
    _presweep_tasks.clear()
    cache.reset_for_tests()


__all__ = [
    "build_entry_context", "build_candidate", "ensure_avg_value_20d",
    "fetch_institution_estimate", "run_presweep", "presweep_due",
    "maybe_start_presweep", "schedule_times", "symbol_name", "symbol_theme",
    "reset_for_tests",
]
