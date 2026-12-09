"""관찰 후 진입 스캔 통합 테스트용 하네스 (pytest 수집 대상 아님).

실제 경로: kis_paper_realtime_scan_tick → entry_filters → _process_order →
execute_kis_paper_auto_order → route_order → RiskManager → OrderExecutor → FakeKisPaperBroker.
KIS 실호출 0건 (fake broker / fake quote).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agents.agent_council import StrategyMarketInput
from app.core.modes import OperationMode
from app.db.base import Base
from app.execution.order_router import route_order
from app.market_data.kis_realtime import KIS_PRICE_OK, KisRealtimeQuote
from app.risk.risk_manager import RiskManager, RiskPolicy
from tests.test_kis_paper_v22_multisymbol_integration import FakeKisPaperBroker, _Council

KST = timezone(timedelta(hours=9))


def kst(y, mo, d, hh, mm, ss=0) -> datetime:
    return datetime(y, mo, d, hh, mm, ss, tzinfo=KST).astimezone(timezone.utc)


DEFAULT_QUOTE = dict(
    price=10_000, open_price=9_950, prev_close=9_900, high=10_050, low=9_900, vwap=9_980,
    volume=200_000, trading_value=2_000_000_000, program_net_buy_qty=None,
    foreign_net_buy_qty=None, day_change_rate=1.0,
)


def build(monkeypatch, symbols, *, positions=10):
    from app.agents import agent_council
    from app.core import runtime_config as rc
    from app.kis_paper import driver_bridge, entry_runtime, entry_shadow

    entry_runtime.reset_for_tests()
    entry_shadow.reset_for_tests()
    rc.reset_runtime_overrides_for_tests()
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    settings = SimpleNamespace(
        enable_ai_paper_background_tick=True, enable_kis_paper_auto_trading=True,
        kis_paper_auto_order_dry_run=False, kis_paper_fill_polling=True,
        kis_is_paper=True, enable_live_trading=False, default_mode=OperationMode.PAPER,
        market_data_provider="kis", kis_app_key="FAKE", kis_app_secret="FAKE",
        kis_account_no="1234567801", kis_product_code="01",
        kis_paper_auto_order_window_start="09:05", kis_paper_auto_order_window_end="14:30",
        kis_paper_auto_min_confidence=0.6, kis_paper_auto_min_quality_score=60,
        kis_paper_auto_max_order_notional=2_000_000, kis_paper_auto_max_orders_per_day=20,
        kis_paper_max_concurrent_positions=positions,
        kis_paper_per_symbol_notional_krw=1_000_000, kis_paper_daily_buy_limit_krw=20_000_000,
        kis_paper_max_new_positions_per_tick=1, kis_paper_smoke_mode=False,
        ai_paper_tick_max_per_day=0, krx_calendar_override_path="",
        kis_paper_buy_cutoff_minutes_before_close=60,
        kis_paper_eod_flatten_minutes_before_close=15,
        kis_paper_eod_closing_auction_orders_enabled=False,
    )
    broker = FakeKisPaperBroker(starting_cash=20_000_000)
    broker.prices = {s: 10_000 for s in symbols}
    risk = RiskManager(RiskPolicy(
        max_order_notional=1_000_000, max_positions=positions, max_symbol_exposure=1_500_000,
        max_total_exposure=20_000_000, max_daily_loss=10_000_000, enable_live_trading=False,
        enable_ai_execution=False, enforce_ai_reasoning=False, stale_price_max_age_seconds=0,
    ))
    monkeypatch.setattr(rc, "effective_per_stock_budget", lambda: 1_000_000)
    monkeypatch.setattr(rc, "effective_max_concurrent_positions", lambda: positions)
    monkeypatch.setattr(rc, "effective_daily_buy_limit", lambda: 20_000_000)
    monkeypatch.setattr(rc, "effective_total_paper_budget", lambda: 20_000_000)
    monkeypatch.setattr(rc, "effective_daily_buy_count", lambda settings=None: 20)
    from app.kis_paper import one_click_session
    monkeypatch.setattr(one_click_session, "entry_budget_caps",
                        lambda db, **kw: (20_000_000, 20_000_000))
    actions: dict[str, str] = {}
    monkeypatch.setattr(agent_council, "run_agent_council",
                        lambda market, **kw: _Council(market.symbol, actions.get(market.symbol, "BUY")))
    monkeypatch.setattr(driver_bridge, "_broker_is_kis_paper", lambda _b: True)
    quotes: dict[str, dict] = {s: dict(DEFAULT_QUOTE) for s in symbols}

    async def market_input(symbol, *, client, now, market_is_open, **kw):
        q = quotes[symbol]
        mi = StrategyMarketInput(
            symbol=symbol, current_price=q["price"], prev_close=q["prev_close"],
            open_price=q["open_price"], vwap=q["vwap"], opening_range_high=q["high"],
            opening_range_low=q["low"], recent_closes=(9_900, 9_950, 10_000, 10_000, q["price"]),
            current_volume=200, avg_volume=100, market_regime="TREND_UP", regime_decision="ALLOW",
        )
        quote = KisRealtimeQuote(symbol=symbol, status=KIS_PRICE_OK, is_stale=False,
                                 timestamp=now.isoformat(), **q)
        broker.prices[symbol] = int(q["price"])
        return mi, quote

    def tick(now, scan, *, owned=None):
        from app.kis_paper.driver_bridge import kis_paper_realtime_scan_tick
        kw = {}
        if owned is not None:
            kw["_bot_owned_override"] = frozenset(owned)
        return asyncio.run(kis_paper_realtime_scan_tick(
            now=now, session_factory=sf, broker=broker, risk=risk, route_order_fn=route_order,
            settings=settings, market_input_fn=market_input, universe_symbols=list(scan),
            client=object(), presweep_enabled=False, **kw,
        ))

    return SimpleNamespace(engine=engine, sf=sf, settings=settings, broker=broker, risk=risk,
                           actions=actions, quotes=quotes, tick=tick)


def held(h) -> set[str]:
    return {s for s, q in h.broker.holdings.items() if q > 0}


def skipped_codes(res, symbol=None) -> list[str]:
    return [i.get("reason_code") for i in res.get("skipped", [])
            if symbol is None or i.get("symbol") == symbol]
