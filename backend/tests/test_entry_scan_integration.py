"""관찰 후 진입 — 실제 스캔 경로에서 점수 순 매수 / 수급 없음 / 기관 TR 실패 / EOD 회귀."""
from __future__ import annotations

import pytest

from app.core import runtime_config as rc
from app.kis_paper import entry_market_cache as cache
from app.kis_paper.entry_filters import (
    ENTRY_CHASE_BLOCKED,
    ENTRY_FLOW_DATA_UNAVAILABLE,
    ENTRY_LOW_TRADING_VALUE,
)
from tests._entry_harness import build, held, kst, skipped_codes

DAY = (2026, 12, 10)
SYMS = ["111111", "222222", "333333"]


@pytest.fixture
def h(monkeypatch):
    harness = build(monkeypatch, SYMS)
    yield harness
    harness.engine.dispose()
    rc.reset_runtime_overrides_for_tests()


def test_flow_confirmed_symbol_bought_first_same_tick(h):
    # 222222 만 프로그램 순매수 5% → 같은 틱에서 먼저 매수 (스캔 순서는 111111 이 먼저)
    h.quotes["222222"]["program_net_buy_qty"] = 0.05 * 2_000_000_000 / 10_000
    h.quotes["111111"]["program_net_buy_qty"] = 0.0
    res = h.tick(kst(*DAY, 10, 30), ["111111", "222222"])
    assert res["orders_submitted"] == 1
    assert held(h) == {"222222"}
    assert res["scan_diagnostics"]["entry"]["buy_order"][0] == "222222"
    # 다음 틱: 슬롯이 남아 있으므로 수급 미확인 종목도 산다(점수 낮다고 버리지 않음)
    res2 = h.tick(kst(*DAY, 10, 31), ["111111"])
    assert res2["orders_submitted"] == 1 and held(h) == {"111111", "222222"}


def test_all_flow_none_still_buys_and_notes_unavailable(h):
    res = h.tick(kst(*DAY, 10, 30), ["111111"])
    assert res["orders_submitted"] == 1
    assert res["scan_diagnostics"]["entry"]["notes"].get(ENTRY_FLOW_DATA_UNAVAILABLE) == 1


def test_require_flow_data_blocks_all(h):
    rc.set_entry_settings({"entry_flow_require_data": True})
    res = h.tick(kst(*DAY, 10, 30), ["111111"])
    assert res["orders_submitted"] == 0
    assert ENTRY_FLOW_DATA_UNAVAILABLE in skipped_codes(res, "111111")


def test_flow_status_unavailable_after_samples(h):
    for s in range(cache.PROGRAM_MIN_SAMPLES):
        class Q:
            symbol, price, trading_value, program_net_buy_qty = f"Z{s}", 1.0, 1e9, None
        cache.record_quote(Q(), now=kst(*DAY, 10, 0))
    assert cache.flow_availability(kst(*DAY, 10, 0))["flow_status"] == "UNAVAILABLE"


def test_institution_tr_failure_loop_continues(h, monkeypatch):
    class Boom:
        async def inquire_investor_trend_estimate(self, symbol):
            raise TimeoutError
    from app.kis_paper import entry_runtime
    real = entry_runtime.fetch_institution_estimate

    async def via_boom(symbol, *, client, now, session_open):
        return await real(symbol, client=Boom(), now=now, session_open=session_open)
    monkeypatch.setattr(entry_runtime, "fetch_institution_estimate", via_boom)
    h.quotes["111111"]["program_net_buy_qty"] = 0.03 * 2_000_000_000 / 10_000
    rc.set_entry_settings({"entry_flow_mode": "gate"})
    res = h.tick(kst(*DAY, 10, 30), ["111111"])
    assert res["reason_code"] == "KIS_REALTIME_SCAN_DONE"
    assert res["orders_submitted"] == 1        # 프로그램 데이터로만 판단


def test_low_value_and_chase_blocked_others_buy(h):
    h.quotes["111111"]["trading_value"] = 300_000_000
    h.quotes["222222"].update(price=10_400, vwap=10_000)
    res = h.tick(kst(*DAY, 10, 30), SYMS)
    assert ENTRY_LOW_TRADING_VALUE in skipped_codes(res, "111111")
    assert ENTRY_CHASE_BLOCKED in skipped_codes(res, "222222")
    assert held(h) == {"333333"}


def test_eod_window_scan_never_buys_and_exits_owned_by_coordinator(h):
    """15:00 이후 스캔은 신규 BUY 0 (청산은 EOD coordinator 단독 — 기존 V2 불변식)."""
    res = h.tick(kst(*DAY, 15, 16), SYMS)
    assert res["reason_code"] == "EOD_COORDINATOR_OWNS_EXITS"
    assert res["orders_submitted"] == 0 and held(h) == set()
