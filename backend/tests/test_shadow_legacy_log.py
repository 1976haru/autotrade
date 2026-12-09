"""그림자 기록 — observe 모드에서 legacy 라면 샀을 종목을 주문 없이 기록 + 비교 API."""
from __future__ import annotations

import asyncio

import pytest

from app.core import runtime_config as rc
from app.kis_paper import entry_shadow
from app.kis_paper.entry_filters import ENTRY_OBSERVING
from tests._entry_harness import build, held, kst, skipped_codes

DAY = (2026, 12, 10)


@pytest.fixture
def h(monkeypatch):
    harness = build(monkeypatch, ["111111", "222222", "333333"])
    yield harness
    harness.engine.dispose()
    rc.reset_runtime_overrides_for_tests()


def _events(h):
    db = h.sf()
    try:
        return entry_shadow._events(db, "2026-12-10")
    finally:
        db.close()


def test_observing_tick_records_shadow_legacy_buy_without_order(h):
    res = h.tick(kst(*DAY, 9, 30), ["111111"])
    assert res["orders_submitted"] == 0 and held(h) == set()
    assert ENTRY_OBSERVING in skipped_codes(res, "111111")
    ev = _events(h)
    assert [(e["arm"], e["kind"], e["symbol"]) for e in ev] == [("shadow_legacy", "BUY", "111111")]
    assert h.broker.executed_orders == []          # 주문 0건
    assert res["scan_diagnostics"]["entry"]["shadow_legacy_buy"] == [{"symbol": "111111", "price": 10_000}]


def test_shadow_one_per_tick_and_actual_arm_recorded(h):
    h.tick(kst(*DAY, 9, 30), ["111111", "222222"])
    assert [e["symbol"] for e in _events(h) if e["arm"] == "shadow_legacy"] == ["111111"]
    res = h.tick(kst(*DAY, 9, 55), ["333333"])
    assert res["orders_submitted"] == 1
    arms = {(e["arm"], e["symbol"]) for e in _events(h)}
    assert ("observe_actual", "333333") in arms
    assert ("shadow_legacy", "333333") in arms


def test_shadow_exit_on_stop_loss_and_comparison(h):
    h.tick(kst(*DAY, 9, 30), ["111111"])                      # legacy shadow BUY @10,000
    h.quotes["111111"]["price"] = 9_700                         # -3% → 손절(기본 2%)
    h.actions["111111"] = "HOLD"
    h.tick(kst(*DAY, 9, 35), ["111111"])
    kinds = [(e["arm"], e["kind"]) for e in _events(h)]
    assert ("shadow_legacy", "SELL") in kinds

    db = h.sf()
    try:
        out = asyncio.run(entry_shadow.comparison(
            db, start_day="2026-12-10", end_day="2026-12-10", today="2026-12-11"))
    finally:
        db.close()
    leg = out["legacy_shadow"]
    assert leg["trades"] == 1 and leg["buys"] == 1
    assert leg["avg_net_return_per_trade"] == pytest.approx(-0.03 - 0.0033, abs=1e-6)
    assert out["adoption_criteria"]["verdict"] == "INSUFFICIENT_SAMPLE"


def test_unclosed_shadow_priced_at_close_fn(h):
    h.tick(kst(*DAY, 9, 30), ["111111"])

    async def close_fn(symbol, day):
        return 10_200.0
    db = h.sf()
    try:
        out = asyncio.run(entry_shadow.comparison(
            db, start_day="2026-12-10", end_day="2026-12-10", today="2026-12-11", close_fn=close_fn))
        again = asyncio.run(entry_shadow.comparison(   # 종가는 캐시돼 재호출 없이 동일
            db, start_day="2026-12-10", end_day="2026-12-10", today="2026-12-11"))
    finally:
        db.close()
    assert out["legacy_shadow"]["avg_net_return_per_trade"] == pytest.approx(0.02 - 0.0033, abs=1e-6)
    assert again["legacy_shadow"]["trades"] == 1


def test_legacy_mode_writes_no_shadow(h):
    rc.set_entry_settings({"entry_mode": "legacy"})
    h.tick(kst(*DAY, 9, 30), ["111111"])
    assert _events(h) == []
