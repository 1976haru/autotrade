"""LOST-ORDER-RECOVERY-V1 — 2026-12-22 / 12-04 실사고 재현 + fail-closed 경계."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.brokers.base import OrderRequest, OrderSide, OrderStatus, OrderType, Position
from app.brokers.kis import KisBrokerAdapter, parse_ccld_row
from app.brokers.kis_client import KisApiError
from app.db.base import Base
from app.db.models import EodLiquidationState, MorningRecoveryVerification, OrderAuditLog
from app.kis_paper import lost_order_recovery as lor
from app.kis_paper.eod_liquidation import reconcile
from app.kis_paper.intraday_buy_gate import eod_incident_block

KST = timezone(timedelta(hours=9))
ACCOUNT = "kis-paper-test"
DAY = "2026-12-22"
NEXT = datetime(2026, 12, 24, 8, 30, tzinfo=KST)


def at(day: str, hms: str) -> datetime:
    return datetime.fromisoformat(f"{day}T{hms}+09:00").astimezone(timezone.utc)


@pytest.fixture
def factory(monkeypatch):
    from app.kis_paper import account_scope
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(account_scope, "current_account_scope", lambda settings=None: ACCOUNT)
    lor.reset_for_tests()
    yield sessionmaker(bind=engine, expire_on_commit=False)
    lor.reset_for_tests()
    engine.dispose()


def audit(db, symbol, side, qty, when, *, odno=None, filled=0, status=None, **kw):
    row = OrderAuditLog(
        created_at=when.replace(tzinfo=None), mode="PAPER", requested_by_ai=False,
        symbol=symbol, side=side, quantity=qty, order_type="MARKET", latest_price=53_300,
        decision="APPROVED", reasons=[], trade_reason="kis_paper_auto",
        executed=odno is not None, broker_order_id=odno, broker_status=status,
        filled_quantity=filled, account_id=ACCOUNT, **kw)
    db.add(row)
    db.commit()
    return row


def order(odno, symbol, side, qty, hms, *, filled=None, price=53_100, canceled=False):
    filled = qty if filled is None else filled
    return {"odno": odno, "symbol": symbol, "side": side, "ord_qty": qty, "filled": filled,
            "avg_price": price, "remaining": 0 if canceled else qty - filled,
            "canceled": canceled, "ord_tmd": hms, "ord_gno_brno": "00950"}


class Broker(KisBrokerAdapter):
    def __init__(self, by_day=None, held=None, fail=False):
        self.is_paper, self.account_no = True, "1234567801"
        self.by_day, self.held, self.fail, self.queries = by_day or {}, held or {}, fail, []

    async def list_today_orders(self, *, kst_date):
        self.queries.append(kst_date)
        if self.fail:
            raise httpx.ReadTimeout("")
        return self.by_day.get(kst_date, [])

    async def get_positions(self):
        return [Position(symbol=s, quantity=q, avg_price=1, market_price=1)
                for s, q in self.held.items()]

    async def place_order(self, order):  # pragma: no cover - 호출되면 실패
        raise AssertionError("recovery must never send orders")

    cancel_order = place_order


def seed_incident(db):
    """12-22: 14주 매수 체결 → 장마감 매도 응답 시간초과."""
    audit(db, "005850", "BUY", 14, at(DAY, "11:51:20"), odno="0000021861", filled=14, status="FILLED")
    lost = audit(db, "005850", "SELL", 14, at(DAY, "15:05:00"), client_order_id="eod-d20261222-s005850-n1")
    for d in (DAY, "2026-12-23"):
        db.add(EodLiquidationState(trading_date=d, account_key=ACCOUNT, state="FLATTEN_INCOMPLETE",
                                   reason_code="EOD_OWNERSHIP_UNKNOWN", summary={}))
    db.commit()
    return lost


def run(factory, broker, now=NEXT, **settings):
    s = SimpleNamespace(**{**dict(
        kis_is_paper=True, enable_live_trading=False, market_data_provider="kis",
        enable_kis_paper_auto_trading=True, kis_paper_auto_order_dry_run=False,
        kis_paper_smoke_mode=False, default_mode="PAPER"), **settings})
    return asyncio.run(lor.run_lost_order_step(now=now, settings=s, session_factory=factory, broker=broker))


def test_dec22_timeout_is_linked_and_next_day_buy_reopens(factory):
    db = factory()
    seed_incident(db)
    assert eod_incident_block(db, NEXT, account_scope=ACCOUNT)
    broker = Broker({"20261222": [order("0000021861", "005850", "BUY", 14, "115121"),
                                  order("0000029750", "005850", "SELL", 14, "150502")]})
    out = run(factory, broker)
    assert (out["linked"], out["resolved_incident"]) == (1, "2026-12-23")
    db.expire_all()
    row = db.query(OrderAuditLog).filter_by(side="SELL").one()
    assert (row.broker_order_id, row.filled_quantity, row.avg_fill_price, row.executed) == (
        "0000029750", 14, 53_100, True)
    assert eod_incident_block(db, NEXT, account_scope=ACCOUNT) is None
    # 사고 기록은 그대로 남는다.
    assert {r.state for r in db.query(EodLiquidationState)} == {"FLATTEN_INCOMPLETE"}


@pytest.mark.parametrize("orders", [
    [],                                                                 # KIS 에 주문이 없음
    [order("1", "005850", "SELL", 14, "093000")],                       # 시각이 다름
    [order("1", "005850", "SELL", 13, "150502")],                       # 수량이 다름
    [order("1", "005850", "BUY", 14, "150502")],                        # 방향이 다름
    [order("1", "005850", "SELL", 14, "150502"),
     order("2", "005850", "SELL", 14, "150510")],                       # 후보가 둘
    [order("0000021861", "005850", "SELL", 14, "150502")],              # 이미 쓰인 번호
])
def test_unproven_order_is_not_linked_and_buy_stays_blocked(factory, orders):
    db = factory()
    seed_incident(db)
    out = run(factory, Broker({"20261222": orders}))
    assert (out["linked"], out["resolved_incident"]) == (0, None)
    assert eod_incident_block(db, NEXT, account_scope=ACCOUNT)


@pytest.mark.parametrize("extra", [
    {"held": {"005850": 14}},
    {"today": [order("9", "000660", "BUY", 1, "083000", filled=0)]},
])
def test_any_remaining_quantity_keeps_block(factory, extra):
    db = factory()
    seed_incident(db)
    db.query(OrderAuditLog).filter_by(side="SELL").delete()
    if "today" in extra:
        db.query(OrderAuditLog).delete()
    db.commit()
    run(factory, Broker({"20261224": extra.get("today", [])}, held=extra.get("held")))
    assert db.query(MorningRecoveryVerification).count() == 0
    assert eod_incident_block(db, NEXT, account_scope=ACCOUNT)


def test_query_failure_fails_closed_and_backs_off(factory):
    db = factory()
    seed_incident(db)
    broker = Broker(fail=True)
    run(factory, broker)
    first = len(broker.queries)
    run(factory, broker, now=NEXT + timedelta(seconds=30))
    assert len(broker.queries) == first
    assert eod_incident_block(db, NEXT, account_scope=ACCOUNT)


def test_no_lost_order_and_no_incident_makes_no_kis_call(factory):
    broker = Broker()
    assert run(factory, broker)["status"] == "OK"
    assert broker.queries == []


@pytest.mark.parametrize("override", [{"kis_is_paper": False}, {"enable_live_trading": True},
                                      {"market_data_provider": "mock"}])
def test_skipped_outside_kis_paper(factory, override):
    db = factory()
    seed_incident(db)
    broker = Broker()
    assert run(factory, broker, **override)["status"] == "SKIPPED"
    assert broker.queries == []


def test_runs_before_the_daily_session_overlay_is_applied(factory):
    """설치본 기본값(자동매매 OFF·dry-run ON)에서도 아침 복구가 동작해야 한다."""
    db = factory()
    seed_incident(db)
    broker = Broker({"20261222": [order("0000029750", "005850", "SELL", 14, "150502")]})
    out = run(factory, broker, enable_kis_paper_auto_trading=False,
              kis_paper_auto_order_dry_run=True)
    assert out["resolved_incident"] == "2026-12-23"


def test_guardian_runs_the_recovery_step(monkeypatch):
    from app.auto_paper.background_driver import EodGuardian
    from app.kis_paper import morning_recovery
    seen = []

    async def step(**kw):
        seen.append(kw["now"])
        return {"status": "OK"}

    async def other(**kw):
        return {}

    monkeypatch.setattr(lor, "run_lost_order_step", step)
    monkeypatch.setattr(morning_recovery, "run_morning_recovery_step", other)

    class Driver:
        def _settings(self):
            return SimpleNamespace()

        async def maybe_eod_step(self, now):
            return None

    guardian = EodGuardian(Driver())
    asyncio.run(guardian.run_once(NEXT))
    assert seen == [NEXT] and guardian.last_lost_order_result == {"status": "OK"}


def test_in_flight_order_is_left_alone(factory):
    db = factory()
    audit(db, "005850", "BUY", 1, at(DAY, "10:00:00"))
    assert lor.link_lost_orders(db, [order("1", "005850", "BUY", 1, "100000")],
                                trading_date=DAY, now=at(DAY, "10:00:10")) == 0


def test_dec04_reused_order_number_does_not_inflate_another_symbol(factory):
    db = factory()
    audit(db, "010120", "BUY", 5, at("2026-12-03", "10:00:00"), odno="0000009613", filled=5, status="FILLED")
    audit(db, "010120", "SELL", 5, at("2026-12-03", "14:00:00"), odno="0000020000", filled=5, status="FILLED")
    audit(db, "047810", "BUY", 6, at("2026-12-04", "10:00:00"), odno="0000009613", filled=6, status="FILLED")
    audit(db, "047810", "SELL", 6, at("2026-12-04", "14:00:00"), odno="0000020001", filled=6, status="FILLED")
    broker = Broker({"20261204": [order("0000009613", "047810", "BUY", 6, "100001"),
                                  order("0000020001", "047810", "SELL", 6, "140001")]})
    rec = asyncio.run(reconcile(db, broker, trading_date="2026-12-04"))
    assert rec.ok and rec.totals["ledger_qty"] == 0


def _place(side, text):
    class Client:
        async def place_order(self, *a, **k):
            raise KisApiError(text)
    ad = KisBrokerAdapter(app_key="k", app_secret="s", account_no="1234567801",
                          is_paper=True, client=Client())
    return asyncio.run(ad.place_order(OrderRequest(
        symbol="005850", side=side, quantity=1, order_type=OrderType.MARKET)))


def test_rate_limited_sell_is_a_definite_rejection_only_for_sell():
    msg = 'KIS order-cash endpoint returned 500: {"rt_cd":"1","msg_cd":"EGW00201"}'
    assert _place(OrderSide.SELL, msg).status == OrderStatus.REJECTED
    with pytest.raises(KisApiError):
        _place(OrderSide.BUY, msg)
    with pytest.raises(KisApiError):      # 결과를 알 수 없는 오류는 거절로 단정하지 않는다
        _place(OrderSide.SELL, "KIS order-cash endpoint returned 502: ")


def test_ccld_row_carries_average_price():
    assert parse_ccld_row({"odno": "1", "pdno": "005850", "ord_qty": "1", "tot_ccld_qty": "1",
                           "avg_prvs": "53100.0000"})["avg_price"] == 53_100
