"""국내상장 ETF 추세추종(월 1회) — 순수 신호 계산. 주문 0건, broker import 0건.

규칙 (Faber 방식, 임계값 튜닝 없음):
  - 자산 5종에 각 20% 자리. 지난달 마지막 거래일 종가 > 200일 이동평균이면 보유, 아니면 단기채권.
  - 다음 달 첫 거래일에 한 번만 조정한다. 신호는 *끝난 달* 의 종가만 쓴다(미래 정보 사용 없음).

단타 봇은 당일 청산이 원칙이고 이 규칙은 며칠~몇 달 보유한다 → 서로 섞지 않도록
여기서는 목표 비중과 참고 수량만 계산한다. 근거: scripts/backtest_etf_trend.py,
results/etf_trend/summary.md. 과거 성과이며 수익을 보장하지 않는다.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

SMA_DAYS = 200
RISK_ASSETS: dict[str, str] = {
    "069500": "KODEX 200",
    "133690": "TIGER 미국나스닥100",
    "143850": "TIGER 미국S&P500선물(H)",
    "132030": "KODEX 골드선물(H)",
    "148070": "국고채 10년 ETF",
}
CASH_ASSET = ("153130", "KODEX 단기채권")

Closes = Sequence[tuple[str, float]]        # [(YYYYMMDD, 종가)] 오름차순


@dataclass(frozen=True)
class AssetSignal:
    symbol: str
    name: str
    ok: bool                    # 데이터가 충분한가
    above_trend: bool
    signal_date: str | None = None
    signal_close: float | None = None
    sma: float | None = None
    last_close: float | None = None


def month_end_signal(symbol: str, name: str, closes: Closes, *, asof: date,
                     sma_days: int = SMA_DAYS) -> AssetSignal:
    """asof 가 속한 달 *이전* 마지막 거래일 기준 신호. 봉이 모자라면 ok=False(→ 현금 자리)."""
    month = asof.strftime("%Y%m")
    today = asof.strftime("%Y%m%d")
    usable = [(d, float(c)) for d, c in closes if c and c > 0 and d <= today]
    done = [(d, c) for d, c in usable if d[:6] < month]
    last = usable[-1][1] if usable else None
    prev_month = (asof.replace(day=1) - timedelta(days=1)).strftime("%Y%m")
    if len(done) < sma_days or done[-1][0][:6] != prev_month:   # 부족하거나 지난달 자료가 없음
        return AssetSignal(symbol, name, False, False, last_close=last)
    d, c = done[-1]
    sma = sum(x for _, x in done[-sma_days:]) / sma_days
    return AssetSignal(symbol, name, True, c > sma, d, c, sma, last)


def target_weights(signals: Sequence[AssetSignal]) -> dict[str, float]:
    """자산별 동일 자리. 추세 아래·데이터 부족은 단기채권으로 간다. 합 = 1."""
    slot = 1.0 / len(signals) if signals else 0.0
    out = {s.symbol: (slot if s.ok and s.above_trend else 0.0) for s in signals}
    out[CASH_ASSET[0]] = max(0.0, 1.0 - sum(out.values()))
    return out


def build_plan(closes: Mapping[str, Closes], *, asof: date, budget_krw: int) -> dict[str, Any]:
    """목표 비중 + 참고 수량(내림). 주문 신호가 아니라 사람이 보고 판단하는 표."""
    signals = [month_end_signal(s, n, closes.get(s, ()), asof=asof) for s, n in RISK_ASSETS.items()]
    weights = target_weights(signals)
    rows = [{
        "symbol": s.symbol, "name": s.name, "data_ok": s.ok, "above_trend": s.above_trend,
        "signal_date": s.signal_date, "signal_close": s.signal_close,
        "sma200": round(s.sma, 2) if s.sma else None, "last_close": s.last_close,
        "target_weight": round(weights[s.symbol], 4),
        "reference_quantity": (int(budget_krw * weights[s.symbol] // s.last_close)
                               if s.last_close else 0),
    } for s in signals]
    cash_close = closes.get(CASH_ASSET[0]) or ()
    cash_px = float(cash_close[-1][1]) if cash_close else None
    w = weights[CASH_ASSET[0]]
    rows.append({
        "symbol": CASH_ASSET[0], "name": CASH_ASSET[1], "data_ok": True, "above_trend": None,
        "signal_date": None, "signal_close": None, "sma200": None, "last_close": cash_px,
        "target_weight": round(w, 4),
        "reference_quantity": int(budget_krw * w // cash_px) if cash_px else 0,
    })
    return {
        "asof": asof.isoformat(), "budget_krw": int(budget_krw), "rows": rows,
        "complete": all(s.ok for s in signals),
        "rebalance": "MONTHLY", "is_order_signal": False, "is_live_authorization": False,
        "auto_order_supported": False,
    }


__all__ = ["SMA_DAYS", "RISK_ASSETS", "CASH_ASSET", "AssetSignal",
           "month_end_signal", "target_weights", "build_plan"]
