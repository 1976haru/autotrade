"""매매 복기 — 실체결만으로 '무엇이 문제였나'를 정리하고 개선을 *제안만* 한다.

- 모든 손익은 비용(왕복 ≈33bps) 차감 후. 집계는 performance.compute_round_trips 재사용.
- 숫자가 좋아 보여도 우연과 구분되지 않으면 그렇게 말한다(t 값). 여러 묶음을 한꺼번에
  보면 우연히 튀는 묶음이 나오므로 묶음별 기준은 전체보다 엄격하게 둔다.
- 설정을 바꾸지 않는다(auto_apply=False). AI 호출·KIS 호출·주문 0건.
"""
from __future__ import annotations

from datetime import date, timezone
from math import ceil, sqrt
from statistics import mean, stdev
from typing import Any

from sqlalchemy.orm import Session

from app.performance.performance import KST, RoundTrip, compute_round_trips

T_OVERALL = 2.0
T_GROUP = 3.0
MIN_GROUP = 20
MIN_TOTAL = 30

_EXIT_KO = {
    "STOP_LOSS": "손절", "TAKE_PROFIT": "익절", "MARKET_CLOSE_EXIT": "장마감 청산",
    "TRAILING_STOP": "추적 손절",
}
_HOUR_BUCKETS = ((0, 600, "10시 전"), (600, 660, "10시대"), (660, 720, "11시대"),
                 (720, 780, "12시대"), (780, 1440, "13시 이후"))


def _net_pct(t: RoundTrip) -> float:
    return t.net_pnl / t.buy_cost * 100 if t.buy_cost else 0.0


def _t(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    sd = stdev(values)
    return mean(values) / (sd / sqrt(len(values))) if sd > 0 else None


def _verdict(values: list[float], *, min_n: int, threshold: float) -> str:
    if len(values) < min_n:
        return "TOO_FEW"
    t = _t(values)
    if t is None or abs(t) < threshold:
        return "UNCLEAR"
    return "PROFIT" if t > 0 else "LOSS"


def _exit_reasons(db: Session, ids: set[int]) -> dict[int, str]:
    from app.db.models import AgentDecisionLog
    out: dict[int, str] = {}
    for (meta,) in db.query(AgentDecisionLog.meta).filter(AgentDecisionLog.meta.isnot(None)):
        aid = (meta or {}).get("audit_id")
        code = (meta or {}).get("sell_reason_code")
        if aid in ids and code:
            out[int(aid)] = str(code)
    return out


def _exit_label(t: RoundTrip, reasons: dict[int, str]) -> str:
    if t.exit_strategy in ("EOD_FLATTEN", "MORNING_RECOVERY"):
        return _EXIT_KO["MARKET_CLOSE_EXIT"]
    code = reasons.get(t.exit_audit_id or -1)
    return "기록 없음" if code is None else _EXIT_KO.get(code, "매도 신호")


def _hour_label(t: RoundTrip) -> str:
    if t.entry_at is None:
        return "기록 없음"
    at = t.entry_at if t.entry_at.tzinfo else t.entry_at.replace(tzinfo=timezone.utc)
    k = at.astimezone(KST)
    m = k.hour * 60 + k.minute
    return next(label for lo, hi, label in _HOUR_BUCKETS if lo <= m < hi)


def _groups(trips: list[RoundTrip], label) -> list[dict[str, Any]]:
    by: dict[str, list[RoundTrip]] = {}
    for t in trips:
        by.setdefault(label(t), []).append(t)
    out = []
    for name, ts in by.items():
        pct = [_net_pct(t) for t in ts]
        out.append({
            "label": name, "count": len(ts),
            "win_rate": round(sum(t.net_pnl > 0 for t in ts) / len(ts), 4),
            "avg_net_pct": round(mean(pct), 3),
            "net_pnl_krw": int(sum(t.net_pnl for t in ts)),
            "verdict": _verdict(pct, min_n=MIN_GROUP, threshold=T_GROUP),
        })
    return out


def _drawdown_and_streak(trips: list[RoundTrip]) -> tuple[int, int]:
    total = peak = worst = streak = longest = 0
    for t in trips:
        total += t.net_pnl
        peak = max(peak, total)
        worst = min(worst, total - peak)
        streak = streak + 1 if t.net_pnl < 0 else 0
        longest = max(longest, streak)
    return -worst, longest


def _suggestions(*, n: int, gross: int, cost: int, pct: list[float], verdict: str,
                 by_exit: list[dict], by_hour: list[dict]) -> list[str]:
    if n < MIN_TOTAL:
        return [f"청산 {n}건으로는 판단하기 일러요. {MIN_TOTAL}건이 쌓일 때까지 설정을 바꾸지 말고 지켜보세요."]
    out: list[str] = []
    if gross <= 0:
        out.append("비용을 빼기 전에도 손실이에요. 매수 횟수를 늘리지 마세요.")
    elif cost > gross:
        out.append(f"벌어들인 {gross:,}원보다 비용 {cost:,}원이 더 커요. 매수 횟수를 줄이는 것이 가장 확실한 개선이에요.")
    # 매도 이유는 결과를 보고 붙는 이름표(손절=손실)라 개선 대상으로 삼지 않는다.
    for g in by_hour:
        if g["verdict"] == "LOSS":
            out.append(f"{g['label']} 매수 {g['count']}건이 뚜렷하게 손실이에요. 이 시간대 매수를 쉬는 것을 검토해 보세요.")
    eod = next((g for g in by_exit if g["label"] == _EXIT_KO["MARKET_CLOSE_EXIT"]), None)
    if eod and eod["count"] * 2 > n:
        out.append(f"거래의 {round(eod['count'] / n * 100)}%가 익절·손절에 닿지 못하고 장마감에 팔렸어요. "
                   "익절 기준을 높여도 효과가 작을 가능성이 커요.")
    if verdict == "UNCLEAR":
        m, sd = mean(pct), stdev(pct)
        need = ceil((T_OVERALL * sd / abs(m)) ** 2) if m else None
        more = f" 지금 추세라면 약 {need:,}건이 필요해요." if need and n < need <= 5000 else ""
        out.append(f"아직 수익인지 손실인지 우연과 구분되지 않아요.{more}")
    elif verdict == "LOSS":
        out.append("비용을 빼면 손실이 뚜렷해요. 실전 전환은 하지 마세요.")
    return out


def compute_trade_review(db: Session, *, start: date, end: date,
                         mode: str | None = None) -> dict[str, Any]:
    trips = [t for t in compute_round_trips(db, mode=mode) if start <= t.closed_at_kst <= end]
    base = {"auto_apply": False, "is_live_authorization": False,
            "period_start_kst": (min((t.closed_at_kst for t in trips), default=start)).isoformat(),
            "period_end_kst": end.isoformat()}
    n = len(trips)
    if not n:
        return {**base, "no_data": True, "closed_count": 0, "by_exit": [], "by_hour": [],
                "suggestions": []}
    pct = [_net_pct(t) for t in trips]
    gain = sum(t.net_pnl for t in trips if t.net_pnl > 0)
    loss = -sum(t.net_pnl for t in trips if t.net_pnl < 0)
    gross, cost = sum(t.gross_pnl for t in trips), sum(t.cost for t in trips)
    net = sum(t.net_pnl for t in trips)
    dd, streak = _drawdown_and_streak(trips)
    verdict = _verdict(pct, min_n=MIN_TOTAL, threshold=T_OVERALL)
    reasons = _exit_reasons(db, {t.exit_audit_id for t in trips})
    by_exit = sorted(_groups(trips, lambda t: _exit_label(t, reasons)), key=lambda g: -g["count"])
    order = {label: i for i, (_, _, label) in enumerate(_HOUR_BUCKETS)}
    by_hour = sorted(_groups(trips, _hour_label), key=lambda g: order.get(g["label"], 99))
    top3 = sum(sorted((t.net_pnl for t in trips), reverse=True)[:3])
    return {
        **base, "no_data": False, "closed_count": n,
        "gross_pnl_krw": int(gross), "cost_krw": int(cost), "net_pnl_krw": int(net),
        "expectancy_krw": round(net / n), "expectancy_pct": round(mean(pct), 3),
        "profit_factor": round(gain / loss, 2) if loss else None,
        "max_drawdown_krw": int(dd), "max_losing_streak": streak,
        "net_without_top3_krw": int(net - top3),
        "verdict": verdict, "by_exit": by_exit, "by_hour": by_hour,
        "suggestions": _suggestions(n=n, gross=gross, cost=cost, pct=pct, verdict=verdict,
                                    by_exit=by_exit, by_hour=by_hour),
    }


__all__ = ["compute_trade_review"]
