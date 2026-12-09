"""feat/max10-observe-then-enter — 동시진입 최대 10종목 (작업 A).

- 런타임 10 저장 → resolve_kis_paper_order_limits().max_positions == 10
- 11 / 0 → 검증 오류 (runtime-config 400, paper-capital-settings/validate 422)
- 실제 경로(BackgroundTickDriver → scan → execute → route_order → RiskManager)로
  PAPER BUY 10건 체결, 11번째는 route_order 의 RiskManager 가 max positions 로 REJECTED.
  (RiskPolicy.max_positions=5 / RISK_MAX_POSITIONS=5 가 PAPER 경로에 재적용되지 않음을 증명)
- 예산 부족 경고 문구
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.brokers.base import OrderRequest, OrderSide, OrderType
from app.core import runtime_config as rc
from app.core.modes import OperationMode
from app.db.base import Base
from app.execution.order_router import route_order
from app.kis_paper.order_limits import (
    PAPER_MAX_POSITIONS,
    budget_position_warning,
    fillable_positions,
    required_total_budget_krw,
    resolve_kis_paper_order_limits,
)
from app.risk.risk_manager import RiskManager, RiskPolicy
from tests.test_kis_paper_v22_multisymbol_integration import (
    NOW,
    FakeKisPaperBroker,
    _Council,
    _Loop,
    _market_input,
)

SYMBOLS11 = [f"1000{i:02d}" for i in range(1, 12)]


@pytest.fixture(autouse=True)
def _clean_runtime():
    rc.reset_runtime_overrides_for_tests()
    yield
    rc.reset_runtime_overrides_for_tests()


def test_hard_cap_is_ten():
    assert PAPER_MAX_POSITIONS == 10
    assert rc.MAX_CONCURRENT_MAX == 10


def test_runtime_10_resolves_to_10_positions():
    rc.set_runtime_overrides(max_concurrent_positions=10)
    from app.core.config import get_settings
    assert resolve_kis_paper_order_limits(get_settings()).max_positions == 10


@pytest.mark.parametrize("bad", [0, 11])
def test_runtime_out_of_range_rejected(bad):
    with pytest.raises(rc.RuntimeConfigValidationError):
        rc.set_runtime_overrides(max_concurrent_positions=bad)


@pytest.mark.parametrize("bad,status", [(11, 422), (0, 422)])
def test_capital_settings_validate_rejects_out_of_range(client, bad, status):
    r = client.post("/api/auto-paper/paper-capital-settings/validate",
                    json={"max_positions": bad})
    assert r.status_code == status


def test_capital_settings_validate_accepts_10_and_warns_budget(client):
    r = client.post("/api/auto-paper/paper-capital-settings/validate", json={
        "total_paper_capital": 10_000_000, "per_symbol_allocation": 1_000_000,
        "max_positions": 10,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["max_positions"] == 10
    w = body["budget_warning"]
    assert w["required_total_budget_krw"] == 10_100_000
    assert w["fillable_positions"] == 9
    assert w["message"] == (
        "10종목을 모두 채우려면 총 투자금이 최소 10,100,000원 필요해요"
        "(현재 10,000,000원 → 최대 9종목)."
    )
    assert "다음 승인부터" in body["limits_apply_note"]


def test_budget_warning_helpers():
    assert required_total_budget_krw(positions=10, per_symbol_krw=1_000_000) == 10_100_000
    assert fillable_positions(total_budget_krw=10_000_000, per_symbol_krw=1_000_000) == 9
    assert budget_position_warning(
        total_budget_krw=10_100_000, per_symbol_krw=1_000_000, max_positions=10) is None
    assert budget_position_warning(
        total_budget_krw=10_000_000, per_symbol_krw=1_000_000, max_positions=5) is None


def test_runtime_config_api_exposes_budget_warning(client):
    r = client.put("/api/runtime-config", json={"max_concurrent_positions": 10},
                   headers={"X-Desktop-Token": "x"})
    if r.status_code in (401, 403):  # 데스크톱 토큰 미들웨어가 켜진 환경 — GET 만 검증
        pass
    g = client.get("/api/runtime-config").json()
    assert g["max_concurrent_positions"]["max"] == 10
    assert "paper_budget_warning" in g


# ── 실제 주문 경로 통합 테스트 ────────────────────────────────────────────────

@pytest.fixture
def harness10(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    settings = SimpleNamespace(
        enable_ai_paper_background_tick=True, enable_kis_paper_auto_trading=True,
        kis_paper_auto_order_dry_run=False, kis_paper_fill_polling=True,
        kis_is_paper=True, enable_live_trading=False,
        default_mode=OperationMode.PAPER, market_data_provider="kis",
        kis_app_key="FAKE", kis_app_secret="FAKE", kis_account_no="1234567801",
        kis_product_code="01",
        kis_paper_auto_order_window_start="09:05", kis_paper_auto_order_window_end="14:50",
        kis_paper_auto_min_confidence=0.6, kis_paper_auto_min_quality_score=60,
        kis_paper_auto_max_order_notional=2_000_000,
        kis_paper_auto_max_orders_per_day=20,
        kis_paper_max_concurrent_positions=10,
        kis_paper_per_symbol_notional_krw=1_000_000,
        kis_paper_daily_buy_limit_krw=20_000_000,
        kis_paper_max_new_positions_per_tick=1, kis_paper_smoke_mode=False,
        ai_paper_tick_max_per_day=0, krx_calendar_override_path="",
        kis_paper_buy_cutoff_minutes_before_close=60,
        kis_paper_eod_flatten_minutes_before_close=15,
        kis_paper_eod_closing_auction_orders_enabled=False,
    )
    broker = FakeKisPaperBroker(starting_cash=20_000_000)
    broker.prices = {s: 10_000 for s in SYMBOLS11}
    # 일반(비-PAPER) RiskPolicy 는 여전히 max_positions=5 — PAPER 경로에서 대체돼야 한다.
    risk = RiskManager(RiskPolicy(
        max_order_notional=1_000_000, max_positions=5,
        max_symbol_exposure=1_500_000, max_total_exposure=10_000_000,
        max_daily_loss=10_000_000, enable_live_trading=False, enable_ai_execution=False,
        enforce_ai_reasoning=False, stale_price_max_age_seconds=0,
    ))
    monkeypatch.setattr(rc, "effective_per_stock_budget", lambda: 1_000_000)
    monkeypatch.setattr(rc, "effective_max_concurrent_positions", lambda: 10)
    monkeypatch.setattr(rc, "effective_daily_buy_limit", lambda: 20_000_000)
    monkeypatch.setattr(rc, "effective_total_paper_budget", lambda: 20_000_000)
    monkeypatch.setattr(rc, "effective_daily_buy_count", lambda settings=None: 20)
    from app.kis_paper import entry_config
    monkeypatch.setattr(entry_config, "DEFAULT_ENTRY_MODE", "legacy")

    from app.agents import agent_council
    from app.kis_paper import driver_bridge, one_click_session
    monkeypatch.setattr(agent_council, "run_agent_council",
                        lambda market, **kw: _Council(market.symbol, "BUY"))
    monkeypatch.setattr(driver_bridge, "_broker_is_kis_paper", lambda _b: True)
    # 승인 경계는 별도 테스트가 다룬다 — 여기서는 승인 레코드의 금액 한도를 20M 로 둔다.
    monkeypatch.setattr(one_click_session, "entry_budget_caps",
                        lambda db, **kw: (20_000_000, 20_000_000))
    import app.execution.order_router as orouter  # noqa: F401 — 지연 import 경로 확인

    from app.auto_paper.background_driver import BackgroundTickDriver
    from app.kis_paper.driver_bridge import kis_paper_realtime_scan_tick
    selected = {"symbols": []}
    loop = _Loop()

    async def auto_tick(*, now):
        res = await kis_paper_realtime_scan_tick(
            now=now, session_factory=session_factory, broker=broker, risk=risk,
            route_order_fn=route_order, settings=settings, market_input_fn=_market_input,
            universe_symbols=list(selected["symbols"]), client=object(),
        )
        selected["last_scan"] = res
        return res

    driver = BackgroundTickDriver(
        settings_provider=lambda: settings, loop_provider=lambda: loop,
        kis_auto_tick_fn=auto_tick, event_sink=lambda **kw: True,
        now_provider=lambda: NOW,
    )
    try:
        yield SimpleNamespace(driver=driver, broker=broker, risk=risk, settings=settings,
                              session_factory=session_factory, selected=selected)
    finally:
        engine.dispose()


def test_route_order_fills_ten_paper_buys_and_rejects_eleventh(harness10):
    h = harness10
    for sym in SYMBOLS11[:10]:
        h.selected["symbols"] = [sym]
        asyncio.run(h.driver.kis_paper_tick(NOW))
        assert h.broker.holdings.get(sym, 0) > 0, h.selected["last_scan"]
    assert len([q for q in h.broker.holdings.values() if q > 0]) == 10

    # 11번째: 공통 주문 진입점(route_order)에 직접 — bridge 사전가드 없이도 RiskManager 가 거부.
    db = h.session_factory()
    try:
        res = asyncio.run(route_order(
            order=OrderRequest(symbol=SYMBOLS11[10], side=OrderSide.BUY, quantity=10,
                               order_type=OrderType.MARKET, trade_reason="kis_paper_auto"),
            requested_by_ai=False, mode=OperationMode.PAPER, broker=h.broker,
            risk=h.risk, db=db, now=NOW,
        ))
    finally:
        db.close()
    assert str(getattr(res.decision, "value", res.decision)).upper() == "REJECTED"
    assert any("max positions" in r for r in res.reasons), res.reasons
    assert h.broker.holdings.get(SYMBOLS11[10], 0) == 0
