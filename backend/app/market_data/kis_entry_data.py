"""관찰 후 진입 필터용 KIS 시세 응답 파서 — read-only, 순수 함수.

- 일봉(FHKST03010100) → 최근 N거래일 평균 거래대금
- 종목별 외인기관 추정가집계(HHPTJ04160200) → 최신 기관/외국인 추정 순매수 수량

broker / OrderExecutor / route_order import 0건. 키 부재는 None (관용 파싱).
"""
from __future__ import annotations

from typing import Any

from app.market_data.kis_realtime import _to_float


def parse_daily_trading_values(raw: dict | None) -> list[tuple[str, float]]:
    """일봉 응답 → [(YYYYMMDD, 거래대금)] 오름차순.

    `acml_tr_pbmn` 이 없거나 0 이면 '종가×거래량' 으로 근사한다.
    """
    rows = (raw or {}).get("output2") or []
    out: dict[str, float] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        d = str(row.get("stck_bsop_date") or "").strip()
        if len(d) != 8 or not d.isdigit():
            continue
        tv = _to_float(row.get("acml_tr_pbmn"))
        if not tv or tv <= 0:
            close = _to_float(row.get("stck_clpr"))
            vol = _to_float(row.get("acml_vol"))
            tv = (close * vol) if (close and vol) else None
        if tv and tv > 0:
            out[d] = float(tv)
    return sorted(out.items())


def average_daily_trading_value(
    rows: list[tuple[str, float]], *, before_date: str, days: int = 20,
) -> float | None:
    """`before_date`(YYYYMMDD, 당일) *이전* 최근 `days` 거래일 평균. 표본 5일 미만이면 None."""
    prior = [v for d, v in rows if d < before_date]
    sample = prior[-days:]
    if len(sample) < 5:
        return None
    return sum(sample) / len(sample)


# bsop_hour_gb: 1=09:30(외국인), 2=10:00(기관), 3=11:20, 4=13:20, 5=14:30
def parse_investor_estimate(raw: dict | None) -> dict[str, Any]:
    """추정가집계 응답 → 가장 늦은 집계 구간의 기관/외국인 추정 순매수 수량.

    반환: {"institution_qty", "foreign_qty", "hour_gb", "rows"} — 값 없으면 None.
    """
    rows = (raw or {}).get("output2") or (raw or {}).get("output") or []
    if isinstance(rows, dict):
        rows = [rows]
    best: dict[str, Any] | None = None
    best_gb = -1
    n = 0
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        n += 1
        try:
            gb = int(str(row.get("bsop_hour_gb") or "0").strip() or 0)
        except ValueError:
            gb = 0
        inst = _to_float(row.get("orgn_fake_ntby_qty"))
        frgn = _to_float(row.get("frgn_fake_ntby_qty"))
        if inst is None and frgn is None:
            continue
        if gb >= best_gb:
            best_gb = gb
            best = {"institution_qty": inst, "foreign_qty": frgn, "hour_gb": gb}
    if best is None:
        return {"institution_qty": None, "foreign_qty": None, "hour_gb": None, "rows": n}
    best["rows"] = n
    return best


__all__ = [
    "parse_daily_trading_values",
    "average_daily_trading_value",
    "parse_investor_estimate",
]
