from __future__ import annotations

import asyncio
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.db.models import EodLiquidationState
from app.kis_paper.eod_liquidation import Reconciliation
from app.kis_paper import morning_recovery as mr

KST = timezone(timedelta(hours=9))
MONDAY = datetime(2026, 11, 30, 9, 5, tzinfo=KST)
ACCOUNT = "paper-account-fingerprint"


@pytest.fixture
def factory():
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def make_settings(**overrides):
    values = dict(kis_is_paper=True, enable_live_trading=False,
                  ai_paper_tick_interval_seconds=30,
                  kis_paper_eod_max_attempts_per_symbol=3)
    values.update(overrides)
    return SimpleNamespace(**values)


def record_incident(factory):
    db = factory()
    db.add(EodLiquidationState(
        trading_date=mr.INCIDENT_DATE, account_key=ACCOUNT,
        state="FLATTEN_INCOMPLETE", reason_code="EOD_POSITIONS_REMAIN",
        is_live_authorization=False, summary={
            "totals": {"managed_qty": 172},
            "symbols": {s: {"managed_qty": q, "kis_hldg": q, "bot_net": q}
                        for s, q in mr.INCIDENT_HOLDINGS.items()},
        },
    ))
    db.commit()
    db.close()


def reconciliation(quantities, *, open_orders=0, filled=0, eod_fills=None, ok=True, error=None):
    eod_fills = eod_fills or {}
    symbols = {s: {"symbol": s, "managed_qty": q, "bot_net": q,
                   "kis_hldg": q, "ord_psbl": q, "pnl_bp": 0,
                   "open_sell_qty": 0, "unconfirmed_eod_qty": 0,
                   "eod_attempts": 0,
                   "eod_orders": ([{"filled": int(eod_fills.get(s, 0))}]
                                  if eod_fills.get(s, 0) else [])}
               for s, q in quantities.items()}
    total = sum(quantities.values())
    return Reconciliation(ok, error, symbols, [], [], {
        "managed_qty": total, "ledger_qty": total,
        "account_open_order_qty": open_orders, "program_open_buy_qty": 0,
        "open_sell_qty": 0, "unconfirmed_eod_qty": 0,
        "eod_filled_qty": filled,
    })


def install_fakes(monkeypatch, factory, recs, *, approval_status="SCHEDULED",
                  allowed_sides=("BUY", "SELL"), mode_dry=False, submit_result=1):
    from app.kis_paper import account_scope
    from app.kis_paper import one_click_session as ocs
    from app.auto_paper import paper_auto_mode

    monkeypatch.setattr(account_scope, "current_account_scope", lambda settings=None: ACCOUNT)
    monkeypatch.setattr(mr, "reconcile", lambda *a, **k: asyncio.sleep(0, result=recs.pop(0)))
    submitted = []

    async def fake_submit(*args, **kwargs):
        submitted.append(kwargs.get("max_symbols"))
        return submit_result

    monkeypatch.setattr(mr, "_submit_sells", fake_submit)
    monkeypatch.setattr(ocs, "load_approval", lambda db=None: {
        "status": approval_status, "target_date": mr.RECOVERY_DATE,
        "allowed_sides": list(allowed_sides), "account_fingerprint": "test",
    })
    monkeypatch.setattr(ocs, "public_status", lambda approval: {
        "status": approval_status, "target_date": mr.RECOVERY_DATE,
        "allowed_sides": list(allowed_sides),
    })
    monkeypatch.setattr(ocs, "session_exit_authorized", lambda *a, **k: True)
    monkeypatch.setattr(ocs, "effective_exit_settings", lambda s, **k: s)
    monkeypatch.setattr(paper_auto_mode, "resolve_paper_auto_mode", lambda s: SimpleNamespace(
        mode="KIS_REALTIME_PAPER_AUTO", kis_realtime=True, dry_run=mode_dry,
    ))
    return submitted


def test_monday_0905_recovery_records_separate_proof_and_keeps_incident(factory, monkeypatch):
    record_incident(factory)
    before = reconciliation(mr.INCIDENT_HOLDINGS)
    after = reconciliation({s: 0 for s in mr.INCIDENT_HOLDINGS}, filled=172,
                           eod_fills=mr.INCIDENT_HOLDINGS)
    submitted = install_fakes(monkeypatch, factory, [before, after])
    result = asyncio.run(mr.run_morning_recovery_step(
        now=MONDAY, settings=make_settings(), session_factory=factory,
        broker=object(), broker_is_kis_paper=True,
    ))
    assert result["status"] == mr.VERIFIED
    assert result["orders_submitted_this_step"] == 1
    assert submitted == [1]
    db = factory()
    incident = db.query(EodLiquidationState).one()
    proof = mr.get_verification(db, account_key=ACCOUNT)
    assert incident.state == "FLATTEN_INCOMPLETE"
    assert proof.status == mr.VERIFIED and proof.verified_at is not None
    assert mr.recovery_buy_block_reason(db, now=MONDAY, account_key=ACCOUNT) is None
    from app.kis_paper.intraday_buy_gate import eod_incident_block
    assert eod_incident_block(db, MONDAY, account_scope=ACCOUNT) is None
    db.close()


def test_open_or_partial_sell_waits_and_never_submits_duplicate(factory, monkeypatch):
    record_incident(factory)
    partial = reconciliation(mr.INCIDENT_HOLDINGS, open_orders=3, filled=20)
    submitted = install_fakes(monkeypatch, factory, [partial])
    result = asyncio.run(mr.run_morning_recovery_step(
        now=MONDAY, settings=make_settings(), session_factory=factory,
        broker=object(), broker_is_kis_paper=True,
    ))
    assert result["status"] == "WAITING"
    assert result["reason_code"] == "RECOVERY_ACCOUNT_OPEN_ORDERS_PRESENT"
    assert submitted == []
    db = factory()
    assert mr.get_verification(db, account_key=ACCOUNT).status == "WAITING"
    assert mr.recovery_buy_block_reason(db, now=MONDAY, account_key=ACCOUNT) == mr.INCIDENT_DATE
    from app.kis_paper.intraday_buy_gate import eod_incident_block
    assert eod_incident_block(db, MONDAY, account_scope=ACCOUNT) == mr.INCIDENT_DATE
    db.close()


def test_position_query_failure_fails_closed_without_sell(factory, monkeypatch):
    record_incident(factory)
    failed = reconciliation({}, ok=False, error="EOD_POSITIONS_QUERY_FAILED")
    submitted = install_fakes(monkeypatch, factory, [failed])
    result = asyncio.run(mr.run_morning_recovery_step(
        now=MONDAY, settings=make_settings(), session_factory=factory,
        broker=object(), broker_is_kis_paper=True,
    ))
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "EOD_POSITIONS_QUERY_FAILED"
    assert submitted == []


def test_exit_only_approval_allows_recovery_sell_but_not_buy_authority(factory, monkeypatch):
    record_incident(factory)
    submitted = install_fakes(
        monkeypatch, factory,
        [reconciliation(mr.INCIDENT_HOLDINGS),
         reconciliation(mr.INCIDENT_HOLDINGS, open_orders=1)],
        approval_status="EXIT_ONLY", allowed_sides=("SELL",),
    )
    result = asyncio.run(mr.run_morning_recovery_step(
        now=MONDAY, settings=make_settings(), session_factory=factory,
        broker=object(), broker_is_kis_paper=True,
    ))
    assert result["status"] == "WAITING"
    assert submitted == [1]


def test_live_or_virtual_mode_never_sends_recovery_order(factory, monkeypatch):
    record_incident(factory)
    submitted = install_fakes(monkeypatch, factory, [], mode_dry=True)
    live = asyncio.run(mr.run_morning_recovery_step(
        now=MONDAY, settings=make_settings(enable_live_trading=True),
        session_factory=factory, broker=object(), broker_is_kis_paper=True,
    ))
    assert live["reason_code"] == "RECOVERY_LIVE_ENABLED"
    virtual = asyncio.run(mr.run_morning_recovery_step(
        now=MONDAY, settings=make_settings(), session_factory=factory,
        broker=object(), broker_is_kis_paper=True,
    ))
    assert virtual["reason_code"] == "RECOVERY_PAPER_ORDER_PATH_NOT_ARMED"
    assert submitted == []

@pytest.mark.parametrize("minute", [5, 42])
@pytest.mark.parametrize("scenario", ["FILLED", "LOST", "LEVEL_1", "LEVEL_2", "LEVEL_3", "LIVE"])
def test_recovery_orders_through_real_paper_route(factory, monkeypatch, minute, scenario):
    from app.brokers.base import Balance, OrderResult, OrderStatus, Position, Quote
    from app.brokers.kis import KisBrokerAdapter
    from app.core.config import Settings
    from app.db.models import OrderAuditLog
    from app.kis_paper import account_scope, one_click_session as ocs
    from app.kis_paper.auto_executor import KisPaperAutoDecision, execute_kis_paper_auto_order
    from app.execution.order_router import route_order
    from app.risk.risk_manager import RiskManager, RiskPolicy
    from app.risk.emergency_stop import KillSwitchLevel, apply_kill_switch_to_risk

    account = "1234567801"
    scope = account_scope.account_id_for(account)
    now = MONDAY.replace(minute=minute)
    settings = Settings(
        default_mode="PAPER", kis_account_no=account, kis_app_key="test-key",
        kis_app_secret="test-secret", kis_is_paper=True, enable_live_trading=scenario == "LIVE",
        enable_kis_paper_auto_trading=True, kis_paper_auto_order_dry_run=False,
        use_real_tick_runner=True, market_data_provider="kis", kis_paper_fill_polling=True,
    )
    monkeypatch.setattr(account_scope, "current_account_scope", lambda settings=None: scope)
    approval = {
        "status": "EXIT_ONLY", "target_date": mr.RECOVERY_DATE,
        "expires_at": now.replace(hour=16).isoformat(), "allowed_sides": ["SELL"],
        "account_fingerprint": ocs.account_fingerprint(account),
        "limits": {"max_order_krw": 1_000_000, "total_budget_krw": 20_000_000},
    }
    monkeypatch.setattr(ocs, "load_approval", lambda db=None: approval.copy())
    monkeypatch.setattr(ocs, "_write_atomic", lambda record: None)

    class SessionClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(ocs, "datetime", SessionClock)
    record_incident(factory)
    with factory() as db:
        db.query(EodLiquidationState).one().account_key = scope
        for symbol, quantity in mr.INCIDENT_HOLDINGS.items():
            db.add(OrderAuditLog(
                mode="PAPER", account_id=scope, symbol=symbol, side="BUY", quantity=quantity,
                order_type="MARKET", latest_price=10_000, decision="APPROVED", reasons=[],
                executed=True, broker_order_id=f"prior-{symbol}", broker_status="FILLED",
                filled_quantity=quantity, avg_fill_price=10_000, trade_reason="kis_paper_auto",
                created_at=now - timedelta(days=3),
            ))
        for n in range(1, 4):
            db.add(OrderAuditLog(
                mode="PAPER", account_id=scope, symbol="001740", side="SELL", quantity=155,
                order_type="MARKET", latest_price=10000, decision="REJECTED", reasons=["PRE_ROUTE_BLOCK"],
                executed=False, client_order_id=f"eod-d20261130-s001740-n{n}", created_at=now,
            ))
        db.commit()

    class Broker(KisBrokerAdapter):
        def __init__(self):
            super().__init__(app_key="test", app_secret="test", account_no=account, is_paper=True)
            self.holdings = {**mr.INCIDENT_HOLDINGS, "005930": 3}
            self.orders = []

        async def get_price(self, symbol):
            price = {"001740": 5_120, "103140": 47_750, "267260": 412_500}.get(symbol, 10_000)
            return Quote(symbol=symbol, price=price, timestamp=datetime.now(timezone.utc).isoformat(), source="kis")

        async def get_positions(self):
            return [Position(symbol=s, quantity=q, avg_price=10_000, market_price=10_000,
                             sellable_quantity=q) for s, q in self.holdings.items() if q]

        async def get_balance(self):
            return Balance(cash=20_000_000, equity=22_000_000, buying_power=20_000_000)

        async def list_today_orders(self, *, kst_date):
            return [dict(o) for o in self.orders]

        async def get_orderable_buy_capacity(self, *, symbol, price):
            return {"orderable_cash_krw": 20_000_000, "no_credit_buy_amount_krw": 20_000_000,
                    "no_credit_buy_quantity": 2_000, "calculation_price_krw": price}

        async def place_order(self, order):
            assert self.is_paper
            if order.side.value == "BUY":
                buy_orders.append(order)
                return OrderResult(order_id="buy-1", status=OrderStatus.RECEIVED, symbol=order.symbol,
                                   side=order.side, quantity=order.quantity)
            number = str(len(self.orders) + 1)
            self.orders.append({"odno": number, "symbol": order.symbol, "side": "SELL",
                                "filled": 0, "remaining": order.quantity})
            if scenario == "LOST":
                raise TimeoutError("simulated lost order response")
            return OrderResult(order_id=number, status=OrderStatus.RECEIVED, symbol=order.symbol,
                               side=order.side, quantity=order.quantity)

        def fill(self, quantity):
            order = self.orders[-1]
            self.holdings[order["symbol"]] -= quantity
            order["filled"] += quantity
            order["remaining"] -= quantity

    buy_orders = []
    broker = Broker()
    risk = RiskManager(RiskPolicy(max_order_notional=20_000_000))
    if scenario.startswith("LEVEL_"):
        apply_kill_switch_to_risk(risk, KillSwitchLevel(scenario))

    def step(at=now):
        return asyncio.run(mr.run_morning_recovery_step(
            now=at, settings=settings, session_factory=factory, broker=broker, risk=risk,
        ))

    def try_buy():
        with factory() as db:
            return asyncio.run(execute_kis_paper_auto_order(
                db, decision=KisPaperAutoDecision(
                    symbol="005930", side="BUY", quantity=1, price=10_000,
                    confidence=0.99, quality_score=100, has_exit_plan=True, price_source="kis",
                ),
                settings=settings, broker=broker, risk=risk, now=now,
                broker_is_kis_paper=True, credentials_present=True, route_order_fn=route_order,
                record=False,
            ))

    assert step(MONDAY - timedelta(seconds=1))["reason_code"] == "RECOVERY_OUTSIDE_NORMAL_ORDER_WINDOW"
    assert broker.orders == []
    with factory() as db:
        assert asyncio.run(ocs.authorize_order(
            db=db, settings=settings, broker=broker, risk=risk, now=now,
            side="SELL", symbol="001740", quantity=1, order_purpose="MORNING_RECOVERY_EXIT",
        )) == (False, "RECOVERY_LEASE_OR_SCOPE_INVALID")
    first = step()
    if scenario in {"LEVEL_2", "LEVEL_3", "LIVE"}:
        assert first["reason_code"] == (
            "RECOVERY_LIVE_ENABLED" if scenario == "LIVE" else "EMERGENCY_STOP_ENABLED")
        assert broker.orders == []
        return
    assert len(broker.orders) == 1, repr(first)
    assert first["status"] == "WAITING"
    if scenario == "FILLED":
        assert try_buy().reason_code == "BUY_BLOCKED_BY_EOD_INCIDENT"
    assert buy_orders == []
    with factory() as db:
        assert mr.recovery_buy_block_reason(db, now=now, account_key=scope) == mr.INCIDENT_DATE
    broker.fill(1)
    assert step()["reason_code"] in {"RECOVERY_ACCOUNT_OPEN_ORDERS_PRESENT",
                                    "RECOVERY_OPEN_OR_UNKNOWN_PROGRAM_ORDER"}
    assert len(broker.orders) == 1
    broker.fill(broker.orders[-1]["remaining"])
    if scenario == "LOST":
        assert step()["reason_code"] == "RECOVERY_OPEN_OR_UNKNOWN_PROGRAM_ORDER"
        assert len(broker.orders) == 1
        return
    for count in (2, 3):
        result = step()
        assert len(broker.orders) == count, repr(result)
        broker.fill(broker.orders[-1]["remaining"])
    assert step()["status"] == mr.VERIFIED
    with factory() as db:
        assert mr.recovery_buy_block_reason(db, now=now, account_key=scope) is None
    assert sum(o["filled"] for o in broker.orders) == 172
    assert broker.holdings["005930"] == 3
    assert approval["limits"]["total_budget_krw"] == 20_000_000
    if scenario == "FILLED":
        assert not try_buy().submitted
        assert buy_orders == []
        approval.update(status="SCHEDULED", allowed_sides=["BUY", "SELL"])
        approval["limits"].update(per_symbol_krw=1_000_000, daily_buy_count=10)
        result = try_buy()
        assert result.submitted, (result.reason_code, result.reason_message)
        assert len(buy_orders) == 1
