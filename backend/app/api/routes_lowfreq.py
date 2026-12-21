"""ETF 추세 전략 신호 API — 읽기 전용. 주문 0건 (route_order / OrderExecutor import 0건)."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.lowfreq.etf_trend import CASH_ASSET, RISK_ASSETS, SMA_DAYS, build_plan
from app.scheduler.market_clock import to_kst

router = APIRouter(prefix="/lowfreq", tags=["lowfreq"])
_log = logging.getLogger("autotrade.lowfreq")

_HISTORY_BARS = SMA_DAYS + 25          # 200일선 + 진행 중인 달
_MAX_CALLS_PER_SYMBOL = 4              # 1콜 최대 100봉
_cache: dict[str, dict[str, list[tuple[str, float]]]] = {}   # KST 날짜 → 종목별 일봉
_lock = asyncio.Lock()


def reset_cache_for_tests() -> None:
    global _lock
    _cache.clear()
    _lock = asyncio.Lock()


def _parse_closes(raw: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in (raw or {}).get("output2") or []:
        d = str((row or {}).get("stck_bsop_date") or "")
        try:
            c = float(str((row or {}).get("stck_clpr") or "").replace(",", ""))
        except ValueError:
            continue
        if len(d) == 8 and d.isdigit() and c > 0:
            out[d] = c
    return out


async def _daily_closes(client: Any, symbol: str, now: datetime, bars: int
                        ) -> list[tuple[str, float]]:
    seen: dict[str, float] = {}
    end = to_kst(now).date()
    for _ in range(_MAX_CALLS_PER_SYMBOL):
        got = _parse_closes(await client.inquire_daily_itemchartprice(
            symbol, start_date=(end - timedelta(days=140)).strftime("%Y%m%d"),
            end_date=end.strftime("%Y%m%d")))
        fresh = {d: c for d, c in got.items() if d not in seen}
        if not fresh:
            break
        seen.update(fresh)
        if len(seen) >= bars:
            break
        end = datetime.strptime(min(fresh), "%Y%m%d").date() - timedelta(days=1)
    return sorted(seen.items())


def _client() -> Any:
    from app.api.deps import get_broker
    return getattr(get_broker(), "client", None)


@router.get("/etf-trend")
async def etf_trend(budget_krw: int = Query(10_000_000, ge=100_000, le=1_000_000_000)) -> dict:
    """이번 달 목표 비중. KIS 일봉 조회는 하루 한 번(최대 21콜)만 하고 캐시한다."""
    now = datetime.now(timezone.utc)
    today = to_kst(now).date()
    key = today.isoformat()
    async with _lock:
        closes = _cache.get(key)
        if closes is None:
            client = _client()
            if client is None:
                raise HTTPException(503, detail="KIS 시세에 연결돼 있지 않아 신호를 계산할 수 없어요.")
            closes = {}
            try:
                for s in RISK_ASSETS:
                    closes[s] = await _daily_closes(client, s, now, _HISTORY_BARS)
                closes[CASH_ASSET[0]] = await _daily_closes(client, CASH_ASSET[0], now, 1)
            except Exception as exc:  # noqa: BLE001 — 부분 자료로 비중을 만들지 않는다.
                _log.warning("[etf-trend] daily bars failed: %s", type(exc).__name__)
                raise HTTPException(503, detail="ETF 일봉을 다 받지 못했어요. 잠시 뒤 다시 눌러 주세요.") from exc
            plan = build_plan(closes, asof=today, budget_krw=budget_krw)
            if plan["complete"]:                 # 불완전한 결과는 캐시하지 않는다
                _cache.clear()
                _cache[key] = closes
            return plan
    return build_plan(closes, asof=today, budget_krw=budget_krw)
