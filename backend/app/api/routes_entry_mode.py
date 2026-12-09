"""관찰 후 진입(OBSERVE_THEN_ENTER) — 홈 화면용 read-only API.

- GET /api/auto-paper/entry-candidates      오늘의 진입 후보(상위 20) + 단계 + 수급 + 탈락 상위3
- GET /api/auto-paper/entry-rejections      오늘 게이트별 탈락 집계
- GET /api/auto-paper/entry-mode-comparison 실제(observe) vs legacy 그림자 비교 (기간)

주문 0건 · broker 주문 API / route_order / OrderExecutor 호출 0건.
시세는 이미 받아 둔 캐시만 쓴다(비교 API 의 종가 조회만 read-only 일봉 1회/종목·일).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.scheduler.market_clock import to_kst

router = APIRouter(prefix="/auto-paper", tags=["auto-paper-entry"])

_TOP_N = 20


def _day_start_utc(now: datetime) -> datetime:
    k = to_kst(now)
    start = datetime(k.year, k.month, k.day, tzinfo=k.tzinfo)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


def entry_rejection_counts(db: Session, now: datetime) -> dict[str, int]:
    """오늘 스캔 감사 행(kis_paper_scan_audit)의 skipped 중 ENTRY_* 사유 건수(평가 횟수 기준)."""
    from app.db.models import AgentDecisionLog
    from app.kis_paper.entry_filters import ENTRY_BLOCK_CODES

    counts: dict[str, int] = {}
    rows = (db.query(AgentDecisionLog)
            .filter(AgentDecisionLog.agent_name == "kis_paper_scan_audit",
                    AgentDecisionLog.created_at >= _day_start_utc(now))
            .all())
    for r in rows:
        for item in (r.meta or {}).get("skipped") or []:
            code = str((item or {}).get("reason_code") or "")
            if code in ENTRY_BLOCK_CODES:
                counts[code] = counts.get(code, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def _top3(counts: dict[str, int]) -> list[dict[str, Any]]:
    from app.kis_paper.entry_filters import ENTRY_REASON_SHORT_KO
    return [{"reason_code": c, "label": ENTRY_REASON_SHORT_KO.get(c, c), "count": n}
            for c, n in list(counts.items())[:3]]


def _buys_today(db: Session, now: datetime) -> int:
    from app.db.models import OrderAuditLog
    try:
        return (db.query(OrderAuditLog)
                .filter(OrderAuditLog.trade_reason == "kis_paper_auto",
                        OrderAuditLog.side == "BUY",
                        OrderAuditLog.executed.is_(True),
                        OrderAuditLog.created_at >= _day_start_utc(now))
                .count())
    except Exception:  # noqa: BLE001
        return 0


def entry_phase(settings: Any, cfg: Any, now: datetime) -> dict[str, Any]:
    from app.kis_paper.entry_filters import effective_entry_open
    from app.kis_paper.entry_runtime import schedule_times

    if not cfg.observe:
        return {"phase": "LEGACY", "entry_open": None,
                "message_ko": "기존 방식 — 자동매매 시작 시각부터 진입해요"}
    times = schedule_times(settings, now)
    if times is None:
        return {"phase": "CLOSED", "entry_open": None, "message_ko": "오늘은 거래일이 아니에요"}
    session_open, session_close, entry_start = times
    eo = effective_entry_open(cfg, entry_start=entry_start, session_open=session_open)
    hm = eo.strftime("%H:%M") if eo else None
    t = to_kst(now).time()
    if eo is not None and t < eo:
        return {"phase": "OBSERVING", "entry_open": hm,
                "message_ko": f"관찰 중 — {hm}부터 진입해요"}
    if t >= session_close:
        return {"phase": "CLOSED", "entry_open": hm, "message_ko": "장이 끝났어요"}
    return {"phase": "OPEN", "entry_open": hm, "message_ko": "진입 가능 시간"}


def build_entry_candidates(db: Session, *, now: datetime, settings: Any) -> dict[str, Any]:
    from app.kis_paper import entry_market_cache as cache
    from app.kis_paper import entry_runtime, entry_shadow
    from app.kis_paper.driver_bridge import _full_universe_pool
    from app.kis_paper.entry_config import effective_entry_config
    from app.kis_paper.entry_filters import evaluate_entry

    cfg = effective_entry_config()
    universe = _full_universe_pool(settings)
    ctx = entry_runtime.build_entry_context(settings=settings, cfg=cfg, now=now, universe=universe)
    snaps = cache.snapshots(now)
    council = cache.council_actions(now)
    allowed = set(universe)
    rows: list[dict[str, Any]] = []
    passed = 0
    if ctx is not None:
        for sym in snaps:
            if sym not in allowed:
                continue
            _fresh, inst = cache.institution_cached(sym, now=now)
            c = entry_runtime.build_candidate(sym, now=now, institution_qty=inst)
            if c is None:
                continue
            v = evaluate_entry(c, ctx, cfg)
            passed += int(v.passed)
            g1 = (v.gates.get("G1") or {}).get("detail") or {}
            g2 = (v.gates.get("G2") or {}).get("detail") or {}
            g3 = (v.gates.get("G3") or {}).get("detail") or {}
            g4 = (v.gates.get("G4") or {}).get("detail") or {}
            rows.append({
                "symbol": sym, "name": c.name, "theme": c.primary_theme,
                "trading_value": c.trading_value, "pace": g1.get("pace"),
                "program_net_buy_qty": c.program_net_buy_qty,
                "institution_net_buy_qty": c.institution_net_buy_qty,
                "program_ratio": g2.get("program_ratio"),
                "institution_ratio": g2.get("institution_ratio"),
                "gap": g3.get("gap"), "vwap_extension": g4.get("vwap_extension"),
                "passed": v.passed, "reason_code": v.reason_code,
                "reason_message_ko": v.to_dict()["reason_message_ko"],
                "rank_score": round(v.rank_score, 4),
                "council_action": council.get(sym),
                "gates": {k: {"status": g["status"], "message_ko": g.get("message_ko", "")}
                          for k, g in v.gates.items()},
            })
    rows.sort(key=lambda r: (-r["rank_score"], r["symbol"]))
    rejections = entry_rejection_counts(db, now)
    fa = cache.flow_availability(now)
    return {
        "entry_mode": cfg.entry_mode,
        "phase": entry_phase(settings, cfg, now),
        "summary": {
            "scanned": len(rows), "passed": passed, "buys_today": _buys_today(db, now),
            "text_ko": (f"스캔 {len(rows)}종목 중 진입 조건 통과 {passed}종목 · "
                        f"오늘 매수 {_buys_today(db, now)}건"),
        },
        "rows": rows[:_TOP_N],
        "flow": fa,
        "flow_badge_ko": ("수급 데이터 없음 — 수급 가산점 없이 진입 중"
                          if fa["flow_status"] == "UNAVAILABLE" and cfg.entry_flow_mode != "off"
                          else None),
        "rejections_top3": _top3(rejections),
        "rejections": rejections,
        "presweep": cache.presweep_state(now).to_dict(),
        "shadow_today": entry_shadow.today_counts(db, now),
        "is_order_signal": False, "is_live_authorization": False,
    }


@router.get("/entry-candidates")
def get_entry_candidates(db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.core.config import get_settings
    from app.kis_paper.one_click_session import effective_session_settings
    now = datetime.now(timezone.utc)
    return build_entry_candidates(db, now=now, settings=effective_session_settings(get_settings()))


@router.get("/entry-rejections")
def get_entry_rejections(db: Session = Depends(get_db)) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    counts = entry_rejection_counts(db, now)
    return {"trading_date": to_kst(now).date().isoformat(), "counts": counts,
            "top3": _top3(counts), "basis": "스캔 평가 횟수(같은 종목이 회전마다 다시 셈)",
            "is_live_authorization": False}


async def _kis_close_price(symbol: str, day: str) -> float | None:
    """read-only 일봉 종가 1회 — 그림자 가상 청산 가격(EOD)용."""
    from app.api.deps import get_broker
    client = getattr(get_broker(), "client", None)
    reader = getattr(client, "inquire_daily_itemchartprice", None)
    if not callable(reader):
        return None
    ymd = day.replace("-", "")
    raw = await reader(symbol, start_date=ymd, end_date=ymd)
    for row in (raw or {}).get("output2") or []:
        if str((row or {}).get("stck_bsop_date")) == ymd:
            try:
                return float(str(row.get("stck_clpr")).replace(",", ""))
            except (TypeError, ValueError):
                return None
    return None


@router.get("/entry-mode-comparison")
async def get_entry_mode_comparison(
    start: str | None = None, end: str | None = None, db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.kis_paper import entry_shadow
    today = to_kst(datetime.now(timezone.utc)).date()
    try:
        d1 = date.fromisoformat(end) if end else today
        d0 = date.fromisoformat(start) if start else d1 - timedelta(days=30)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="날짜는 YYYY-MM-DD 형식이어야 해요.") from exc
    if d0 > d1 or (d1 - d0).days > 370:
        raise HTTPException(status_code=400, detail="기간은 1년 이내여야 해요.")
    return await entry_shadow.comparison(
        db, start_day=d0.isoformat(), end_day=d1.isoformat(), today=today.isoformat(),
        close_fn=_kis_close_price)
