"""관찰 후 진입 vs legacy — 그림자(가상) 비교 기록. 주문 0건.

observe_then_enter 모드에서 매 스캔마다:
  - legacy 규칙이라면 이 틱에 샀을 종목/가격 → ``shadow_legacy`` 가상 장부에 BUY
  - 실제(observe) 진입 체결 → ``observe_actual`` 가상 장부에 BUY
두 장부 모두 *같은 규칙* 으로 청산한다(손절/익절 가격 도달 또는 Council SELL,
남으면 당일 종가 = EOD 청산 가격). 그래서 '진입 규칙' 만의 차이를 비교한다.

기록은 기존 AgentDecisionLog 테이블(agent_name="entry_shadow")에 남긴다 — 신규
테이블/마이그레이션 0건. broker 주문 / route_order / OrderExecutor import 0건.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from app.scheduler.market_clock import to_kst

_log = logging.getLogger("autotrade.entry_shadow")

AGENT = "entry_shadow"
CLOSE_AGENT = "entry_shadow_close"
ARM_LEGACY = "shadow_legacy"
ARM_OBSERVE = "observe_actual"
ROUND_TRIP_COST = 0.0033   # 왕복 0.33% (백테스트와 동일)


@dataclass
class _Book:
    held: dict[str, float] = field(default_factory=dict)   # symbol → 가상 진입가
    buys: int = 0


@dataclass
class _DayBooks:
    day: str
    books: dict[str, _Book] = field(default_factory=lambda: {ARM_LEGACY: _Book(), ARM_OBSERVE: _Book()})
    loaded: bool = False


_state: _DayBooks | None = None


def reset_for_tests() -> None:
    global _state
    _state = None


def _kst_day(now: datetime) -> str:
    return to_kst(now).date().isoformat()


def _day_bounds_utc(day: str) -> tuple[datetime, datetime]:
    d = date.fromisoformat(day)
    kst = timezone(timedelta(hours=9))
    start = datetime(d.year, d.month, d.day, tzinfo=kst).astimezone(timezone.utc).replace(tzinfo=None)
    return start, start + timedelta(days=1)


def _books(db: Any, now: datetime) -> _DayBooks:
    """오늘 가상 장부 — 프로세스 재시작 후에도 DB 이벤트로 복원."""
    global _state
    day = _kst_day(now)
    if _state is None or _state.day != day:
        _state = _DayBooks(day=day)
    if not _state.loaded and db is not None:
        try:
            for ev in _events(db, day):
                b = _state.books.setdefault(ev["arm"], _Book())
                if ev["kind"] == "BUY":
                    b.held[ev["symbol"]] = ev["price"]
                    b.buys += 1
                elif ev["kind"] == "SELL":
                    b.held.pop(ev["symbol"], None)
        except Exception as exc:  # noqa: BLE001
            _log.info("[entry-shadow] restore failed: %s", type(exc).__name__)
        _state.loaded = True
    return _state


def _record(db: Any, *, now: datetime, arm: str, kind: str, symbol: str,
            price: float, reason: str) -> None:
    from app.db.models import AgentDecisionLog
    db.add(AgentDecisionLog(
        created_at=now.astimezone(timezone.utc).replace(tzinfo=None),
        agent_name=AGENT, symbol=symbol, mode="PAPER", decision=kind, confidence=None,
        reasons=[f"{arm}_{kind.lower()}", reason],
        meta={"arm": arm, "kind": kind, "price": float(price), "reason": reason,
              "trading_date": _kst_day(now), "broker_order_sent": False,
              "is_order_signal": False, "is_live_authorization": False},
    ))
    db.commit()


def _events(db: Any, day: str) -> list[dict[str, Any]]:
    from app.db.models import AgentDecisionLog
    start, end = _day_bounds_utc(day)
    rows = (db.query(AgentDecisionLog)
            .filter(AgentDecisionLog.agent_name == AGENT,
                    AgentDecisionLog.created_at >= start,
                    AgentDecisionLog.created_at < end)
            .order_by(AgentDecisionLog.id.asc()).all())
    out = []
    for r in rows:
        m = dict(r.meta or {})
        out.append({"arm": m.get("arm"), "kind": m.get("kind"), "symbol": r.symbol,
                    "price": float(m.get("price") or 0), "reason": m.get("reason"),
                    "at": r.created_at})
    return out


def shadow_held(db: Any, now: datetime, arm: str) -> dict[str, float]:
    return dict(_books(db, now).books.setdefault(arm, _Book()).held)


def shadow_buys_today(db: Any, now: datetime, arm: str) -> int:
    return _books(db, now).books.setdefault(arm, _Book()).buys


def record_buy(db: Any, *, now: datetime, arm: str, symbol: str, price: float, reason: str) -> bool:
    try:
        st = _books(db, now)
        b = st.books.setdefault(arm, _Book())
        if symbol in b.held:
            return False
        _record(db, now=now, arm=arm, kind="BUY", symbol=symbol, price=price, reason=reason)
        b.held[symbol] = float(price)
        b.buys += 1
        return True
    except Exception as exc:  # noqa: BLE001 — 그림자 기록 실패가 매매를 멈추지 않는다.
        _log.info("[entry-shadow] buy record failed: %s", type(exc).__name__)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return False


def record_sell(db: Any, *, now: datetime, arm: str, symbol: str, price: float, reason: str) -> bool:
    try:
        st = _books(db, now)
        b = st.books.setdefault(arm, _Book())
        if symbol not in b.held:
            return False
        _record(db, now=now, arm=arm, kind="SELL", symbol=symbol, price=price, reason=reason)
        b.held.pop(symbol, None)
        return True
    except Exception as exc:  # noqa: BLE001
        _log.info("[entry-shadow] sell record failed: %s", type(exc).__name__)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return False


def shadow_exit_reason(*, entry: float, price: float, council_sell: bool,
                       stop_loss_pct: float, take_profit_pct: float) -> str | None:
    """가상 포지션 청산 규칙 — 실제 봇과 같은 손절/익절 % + Council SELL."""
    if entry <= 0 or price <= 0:
        return None
    if price <= entry * (1.0 - stop_loss_pct / 100.0):
        return "STOP_LOSS"
    if price >= entry * (1.0 + take_profit_pct / 100.0):
        return "TAKE_PROFIT"
    if council_sell:
        return "COUNCIL_SELL"
    return None


# ── 비교 집계 ───────────────────────────────────────────────────────────────

async def _close_price(db: Any, symbol: str, day: str,
                       close_fn: Callable[[str, str], Awaitable[float | None]] | None) -> float | None:
    from app.db.models import AgentDecisionLog
    row = (db.query(AgentDecisionLog)
           .filter(AgentDecisionLog.agent_name == CLOSE_AGENT,
                   AgentDecisionLog.symbol == symbol)
           .order_by(AgentDecisionLog.id.desc()).all())
    for r in row:
        if (r.meta or {}).get("trading_date") == day:
            return float((r.meta or {}).get("close") or 0) or None
    if close_fn is None:
        return None
    try:
        close = await close_fn(symbol, day)
    except Exception:  # noqa: BLE001
        close = None
    if close:
        db.add(AgentDecisionLog(
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            agent_name=CLOSE_AGENT, symbol=symbol, mode="PAPER", decision="INFO",
            reasons=["eod_close_cached"], meta={"trading_date": day, "close": float(close)},
        ))
        db.commit()
    return close


def _mdd(returns: list[float]) -> float:
    peak = cum = 0.0
    mdd = 0.0
    for r in returns:
        cum += r
        peak = max(peak, cum)
        mdd = min(mdd, cum - peak)
    return mdd


async def comparison(
    db: Any, *, start_day: str, end_day: str, today: str,
    close_fn: Callable[[str, str], Awaitable[float | None]] | None = None,
) -> dict[str, Any]:
    """기간 [start_day, end_day] (KST) 두 장부 성과. 미청산은 당일 종가로 청산(오늘은 미확정)."""
    d0, d1 = date.fromisoformat(start_day), date.fromisoformat(end_day)
    arms: dict[str, dict[str, Any]] = {
        a: {"trades": [], "buys": 0, "days": set(), "unpriced": 0} for a in (ARM_OBSERVE, ARM_LEGACY)}
    d = d0
    while d <= d1:
        day = d.isoformat()
        evs = _events(db, day)
        if evs:
            open_pos: dict[tuple[str, str], float] = {}
            for ev in evs:
                arm = ev["arm"]
                if arm not in arms:
                    continue
                arms[arm]["days"].add(day)
                key = (arm, ev["symbol"])
                if ev["kind"] == "BUY":
                    arms[arm]["buys"] += 1
                    open_pos[key] = ev["price"]
                elif ev["kind"] == "SELL" and key in open_pos:
                    entry = open_pos.pop(key)
                    arms[arm]["trades"].append(ev["price"] / entry - 1.0 - ROUND_TRIP_COST)
            for (arm, sym), entry in open_pos.items():
                if day >= today:
                    arms[arm]["unpriced"] += 1   # 오늘 장중 — 아직 EOD 청산 가격 없음
                    continue
                close = await _close_price(db, sym, day, close_fn)
                if close:
                    arms[arm]["trades"].append(close / entry - 1.0 - ROUND_TRIP_COST)
                else:
                    arms[arm]["unpriced"] += 1
        d += timedelta(days=1)

    def _summ(a: dict[str, Any]) -> dict[str, Any]:
        tr = a["trades"]
        n = len(tr)
        days = len(a["days"])
        return {
            "trades": n, "buys": a["buys"], "trading_days": days,
            "avg_buys_per_day": round(a["buys"] / days, 2) if days else 0.0,
            "win_rate": round(sum(1 for r in tr if r > 0) / n, 4) if n else None,
            "avg_net_return_per_trade": round(sum(tr) / n, 6) if n else None,
            "total_net_return": round(sum(tr), 6),
            "max_drawdown": round(_mdd(tr), 6),
            "unpriced_open_trades": a["unpriced"],
        }

    obs, leg = _summ(arms[ARM_OBSERVE]), _summ(arms[ARM_LEGACY])
    activity = (round(obs["avg_buys_per_day"] / leg["avg_buys_per_day"], 3)
                if leg["avg_buys_per_day"] else None)
    return {
        "start_day": start_day, "end_day": end_day,
        "round_trip_cost": ROUND_TRIP_COST,
        "observe_then_enter": obs, "legacy_shadow": leg,
        "activity_ratio": activity,
        "adoption_criteria": adoption_check(obs, leg, activity),
        "method": ("두 장부 모두 가상 진입가 기준, 같은 청산 규칙(손절/익절/Council SELL, 남으면 당일 종가). "
                   "실제 체결 손익과 다를 수 있음."),
        "is_live_authorization": False,
    }


def adoption_check(obs: dict[str, Any], leg: dict[str, Any], activity: float | None) -> dict[str, Any]:
    """채택 기준 — 사용자가 판단. 자동 전환 없음."""
    enough = obs["trading_days"] >= 20 and obs["trades"] >= 30
    checks = {
        "sample_sufficient": enough,
        "net_positive": (obs["avg_net_return_per_trade"] or -1) > 0,
        "beats_legacy": (obs["avg_net_return_per_trade"] is not None
                         and leg["avg_net_return_per_trade"] is not None
                         and obs["avg_net_return_per_trade"] > leg["avg_net_return_per_trade"]),
        "drawdown_not_worse": obs["max_drawdown"] >= leg["max_drawdown"],
        "activity_at_least_60pct": activity is not None and activity >= 0.6,
    }
    verdict = "INSUFFICIENT_SAMPLE" if not enough else ("KEEP" if all(checks.values()) else "REVIEW_OR_REVERT")
    return {"checks": checks, "verdict": verdict,
            "rule": "모의 20거래일 이상·실제 30건 이상에서 5개 조건 모두 만족 시 유지, 하나라도 불만족이면 legacy 복귀 또는 파라미터 재검토"}


def today_counts(db: Any, now: datetime) -> dict[str, int]:
    b = _books(db, now).books
    return {"observe_actual_buys": b.get(ARM_OBSERVE, _Book()).buys,
            "legacy_shadow_buys": b.get(ARM_LEGACY, _Book()).buys}


__all__ = [
    "ARM_LEGACY", "ARM_OBSERVE", "ROUND_TRIP_COST",
    "record_buy", "record_sell", "shadow_held", "shadow_buys_today",
    "shadow_exit_reason", "comparison", "adoption_check", "today_counts", "reset_for_tests",
]
