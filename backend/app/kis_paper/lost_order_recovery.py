"""응답을 못 받은 주문의 사후 확인 + 장마감 사고의 자동 해소 (LOST-ORDER-RECOVERY-V1).

배경(2026-12-22 실사고): 15:05 장마감 매도 POST 가 ReadTimeout. KIS 는 접수·체결했지만
응답이 없어 원장에는 주문번호 없는 APPROVED 행만 남았다. KIS 잔고 0주·원장 14주 →
EOD_OWNERSHIP_UNKNOWN → 다음 거래일 신규 BUY 전면 차단, 이후에도 스스로 풀리지 않았다.

1. ``link_lost_orders`` — 주문번호 없는 APPROVED 행을 KIS 일별체결의 *유일하게 일치하는*
   주문에 연결한다(종목·방향·수량·주문시각, 이미 다른 행이 쓰는 번호 제외). 후보가 둘
   이상이면 연결하지 않는다 — 추정으로 원장을 고치지 않는다.
2. ``run_lost_order_step`` — 지난 날의 그런 행을 확인하고, 미해결 사고로 BUY 가 막혀 있으면
   계좌 전체를 다시 대조해 *모든 수량이 0* 일 때만 검증 기록(MorningRecoveryVerification)을
   남긴다. BUY 게이트는 기존 규칙 그대로 그 기록을 읽는다. 사고 행 자체는 고치지 않는다.

주문·취소 전송 0건 — KIS 는 조회만 한다. route_order / OrderExecutor import 0건.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.scheduler.market_clock import to_kst

log = logging.getLogger("autotrade.kis_paper.lost_order_recovery")

# 전송이 아직 진행 중일 수 있는 행은 건드리지 않는다 (KIS HTTP timeout 보다 길게).
MIN_AGE = timedelta(seconds=30)
LOOKBACK = timedelta(days=14)
# audit 시각(PC 시계)과 KIS 주문시각의 허용 차이.
_EARLY = timedelta(seconds=60)
_LATE = timedelta(seconds=120)
_RETRY_BASE_SECONDS = 60
_RETRY_MAX_SECONDS = 1800

ZERO_FIELDS = {
    "broker_managed_qty": "managed_qty", "program_ledger_qty": "ledger_qty",
    "account_open_order_qty": "account_open_order_qty",
    "program_open_buy_qty": "program_open_buy_qty", "open_sell_qty": "open_sell_qty",
    "unconfirmed_eod_qty": "unconfirmed_eod_qty",
}

# key -> (실패/미해결 횟수, 다음 시도 가능 시각 epoch). 프로세스 메모리 — 재시작 시 즉시 재확인.
_retry: dict[str, tuple[int, float]] = {}


def reset_for_tests() -> None:
    _retry.clear()


def _due(key: str, now: datetime) -> bool:
    return now.timestamp() >= _retry.get(key, (0, 0.0))[1]


def _defer(key: str, now: datetime) -> None:
    n = _retry.get(key, (0, 0.0))[0] + 1
    _retry[key] = (n, now.timestamp() + min(_RETRY_BASE_SECONDS * 2 ** (n - 1),
                                            _RETRY_MAX_SECONDS))


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _kst_day(dt: datetime) -> str:
    return to_kst(_utc(dt)).date().isoformat()


def lost_rows(db: Any, *, now: datetime) -> list[Any]:
    """승인 후 전송했지만 KIS 응답(주문번호·상태)이 기록되지 않은 프로그램 주문."""
    from app.db.models import OrderAuditLog
    from app.kis_paper.account_scope import (
        PROGRAM_TRADE_REASON, current_account_scope, scope_query,
    )
    now = _utc(now)
    rows = scope_query(
        db.query(OrderAuditLog)
        .filter(OrderAuditLog.decision == "APPROVED")
        .filter(OrderAuditLog.trade_reason == PROGRAM_TRADE_REASON)
        .filter(OrderAuditLog.order_type != "CANCEL")
        .filter(OrderAuditLog.executed.is_(False))
        .filter(OrderAuditLog.broker_order_id.is_(None))
        .filter(OrderAuditLog.broker_status.is_(None))
        .filter(OrderAuditLog.created_at >= (now - LOOKBACK).replace(tzinfo=None)),
        OrderAuditLog, current_account_scope(),
    ).order_by(OrderAuditLog.id.asc()).all()
    return [r for r in rows if now - _utc(r.created_at) >= MIN_AGE]


def _order_time(order: dict[str, Any], day: str) -> datetime | None:
    raw = str(order.get("ord_tmd") or "")
    if len(raw) != 6 or not raw.isdigit():
        return None
    try:
        return to_kst(datetime.fromisoformat(f"{day}T{raw[:2]}:{raw[2:4]}:{raw[4:]}+09:00"))
    except ValueError:
        return None


def _matches(row: Any, order: dict[str, Any], day: str) -> bool:
    if (order.get("canceled") or not order.get("odno")
            or order.get("symbol") != row.symbol
            or order.get("side") != str(row.side or "").upper()
            or int(order.get("ord_qty", 0) or 0) != int(row.quantity or 0)):
        return False
    at = _order_time(order, day)
    if at is None:
        return False
    delta = _utc(at) - _utc(row.created_at)
    return -_EARLY <= delta <= _LATE


def link_lost_orders(db: Any, orders: list[dict[str, Any]], *, trading_date: str,
                     now: datetime | None = None) -> int:
    """`trading_date`(KST) 의 KIS 주문 목록으로 미확인 행을 연결. 연결한 행 수 반환."""
    now = now or datetime.now(timezone.utc)
    rows = [r for r in lost_rows(db, now=now) if _kst_day(r.created_at) == trading_date]
    if not rows:
        return 0
    from app.db.models import OrderAuditLog
    start = datetime.fromisoformat(trading_date) - timedelta(hours=9)
    # KIS 주문번호는 영업일마다 재사용된다 → 같은 날 행만 '이미 쓰인 번호'로 본다.
    used = {str(o) for (o,) in db.query(OrderAuditLog.broker_order_id)
            .filter(OrderAuditLog.broker_order_id.isnot(None))
            .filter(OrderAuditLog.created_at >= start)
            .filter(OrderAuditLog.created_at < start + timedelta(days=1)).all()}
    free = [o for o in orders if str(o.get("odno") or "") not in used]
    found = {r.id: [o for o in free if _matches(r, o, trading_date)] for r in rows}
    claims: dict[str, int] = {}
    for cands in found.values():
        for o in cands:
            claims[o["odno"]] = claims.get(o["odno"], 0) + 1
    linked = 0
    for row in rows:
        cands = found[row.id]
        if len(cands) != 1 or claims[cands[0]["odno"]] != 1:
            if cands:
                log.warning("[lost-order] audit %s: 일치 주문이 유일하지 않아 연결하지 않음", row.id)
            continue
        o = cands[0]
        filled = min(int(row.quantity or 0), int(o.get("filled", 0) or 0))
        row.broker_order_id = str(o["odno"])
        row.broker_org_no = str(o.get("ord_gno_brno") or "") or None
        row.executed = True
        row.filled_quantity = filled
        row.avg_fill_price = int(o.get("avg_price", 0) or 0) or row.avg_fill_price
        row.broker_status = ("FILLED" if filled >= int(row.quantity or 0) else
                             "PARTIALLY_FILLED" if filled > 0 else "RECEIVED")
        row.message = "응답 시간초과 — KIS 일별체결로 접수 확인"
        linked += 1
        log.warning("[lost-order] audit %s %s %s %s주 → KIS 주문 확인(체결 %s주)",
                    row.id, row.symbol, row.side, row.quantity, filled)
    if linked:
        db.commit()
    return linked


async def check_lost_orders(db: Any, broker: Any, *, now: datetime) -> int:
    """미확인 행이 있는 날짜만 KIS 에 조회해 연결. 미확인 행이 없으면 KIS 호출 0."""
    linked = 0
    for day in sorted({_kst_day(r.created_at) for r in lost_rows(db, now=now)}):
        ids = [r.id for r in lost_rows(db, now=now) if _kst_day(r.created_at) == day]
        key = f"day:{day}:{ids}"
        if not _due(key, now):
            continue
        _defer(key, now)
        try:
            orders = await broker.list_today_orders(kst_date=day.replace("-", ""))
        except Exception as exc:  # noqa: BLE001 — 다음 시도로 미룬다.
            log.warning("[lost-order] %s 주문 조회 실패: %s", day, type(exc).__name__)
            continue
        linked += link_lost_orders(db, orders, trading_date=day, now=now)
    return linked


async def verify_flat_checkpoint(db: Any, broker: Any, *, now: datetime) -> str | None:
    """미해결 사고가 있을 때 계좌 전체를 재대조. 전부 0이면 VERIFIED 기록 후 사고일 반환."""
    from app.db.models import MorningRecoveryVerification
    from app.kis_paper.account_scope import current_account_scope
    from app.kis_paper.eod_liquidation import reconcile
    from app.kis_paper.intraday_buy_gate import eod_incident_block

    scope = current_account_scope()
    if not scope:
        return None
    incident = eod_incident_block(db, now, account_scope=scope)
    # 날짜가 아닌 값(계좌 불명·구계좌 사고)은 이 계좌의 대조로 해소할 수 없다.
    if not incident or len(incident) != 10:
        return None
    today = to_kst(now).date().isoformat()
    key = f"flat:{today}:{incident}"
    if not _due(key, now):
        return None
    _defer(key, now)
    rec = await reconcile(db, broker, trading_date=today)
    if not rec.ok:
        return None
    evidence = {k: rec.totals.get(src) for k, src in ZERO_FIELDS.items()}
    if any(type(v) is not int or v != 0 for v in evidence.values()):
        log.info("[lost-order] %s 사고 — 아직 0이 아닌 수량이 있어 차단 유지: %s", incident, evidence)
        return None
    stamp = _utc(now).replace(tzinfo=None)
    row = (db.query(MorningRecoveryVerification)
           .filter_by(incident_date=incident, recovery_date=today, account_key=scope).first())
    if row is None:
        row = MorningRecoveryVerification(incident_date=incident, recovery_date=today,
                                          account_key=scope, created_at=stamp)
        db.add(row)
    row.status = "VERIFIED"
    row.updated_at = row.verified_at = stamp
    row.reason_code = "AUTO_FLAT_RECONCILED"
    row.summary = {**evidence, "last_reconcile_ok": True, "orders_submitted": 0,
                   "basis": "KIS_BALANCE_ORDERS_LEDGER_ALL_ZERO"}
    db.commit()
    log.warning("[lost-order] %s 장마감 사고 해소 확인 — 잔고·원장·미체결 모두 0", incident)
    return incident


async def run_lost_order_step(*, now: datetime | None = None, settings: Any = None,
                              session_factory: Callable[[], Any] | None = None,
                              broker: Any = None) -> dict[str, Any]:
    """EodGuardian 이 매 interval 호출. 할 일이 없으면 DB read 만 하고 끝난다."""
    now = now or datetime.now(timezone.utc)
    if settings is None:
        from app.core.config import get_settings
        settings = get_settings()
    out: dict[str, Any] = {"linked": 0, "resolved_incident": None, "is_live_authorization": False}
    if not getattr(settings, "kis_is_paper", False) or getattr(settings, "enable_live_trading", False):
        return {**out, "status": "SKIPPED"}
    # dry_run·자동매매 스위치는 보지 않는다: 설치본에서 그 값은 당일 승인이 덧씌우므로
    # 승인 전 기본값만 보면 항상 건너뛴다. 이 단계는 조회만 하므로 승인이 필요 없다.
    if str(getattr(settings, "market_data_provider", "") or "").strip().lower() != "kis":
        return {**out, "status": "SKIPPED"}
    if session_factory is None:
        from app.db.session import SessionLocal
        session_factory = SessionLocal
    if broker is None:
        from app.api.deps import get_kis_paper_broker
        broker = get_kis_paper_broker(settings)
    from app.kis_paper.eod_liquidation import _broker_is_kis_paper
    if not _broker_is_kis_paper(broker):
        return {**out, "status": "SKIPPED"}
    db = session_factory()
    try:
        out["linked"] = await check_lost_orders(db, broker, now=now)
        out["resolved_incident"] = await verify_flat_checkpoint(db, broker, now=now)
    finally:
        db.close()
    return {**out, "status": "OK"}


__all__ = ["lost_rows", "link_lost_orders", "check_lost_orders", "verify_flat_checkpoint",
           "run_lost_order_step", "reset_for_tests"]
