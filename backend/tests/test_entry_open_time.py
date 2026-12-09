"""G0 관찰 구간 — 실제 스캔 경로 (now= 주입, KIS 실호출 0건)."""
from __future__ import annotations

from datetime import time

import pytest

from app.core import runtime_config as rc
from app.kis_paper.entry_config import EntryConfig, effective_entry_config
from app.kis_paper.entry_filters import ENTRY_OBSERVING, effective_entry_open
from tests._entry_harness import build, held, kst, skipped_codes

DAY = (2026, 12, 10)   # 목요일, 정상 거래일


@pytest.fixture
def h(monkeypatch):
    harness = build(monkeypatch, ["111111", "222222"])
    yield harness
    harness.engine.dispose()
    rc.reset_runtime_overrides_for_tests()


def test_production_default_is_observe_then_enter():
    rc.reset_runtime_overrides_for_tests()
    assert effective_entry_config().entry_mode == "observe_then_enter"


def test_0949_59_no_buy_then_0950_buys(h):
    res = h.tick(kst(*DAY, 9, 49, 59), ["111111"])
    assert res["orders_submitted"] == 0
    assert ENTRY_OBSERVING in skipped_codes(res, "111111")
    assert held(h) == set()
    res2 = h.tick(kst(*DAY, 9, 50, 0), ["111111"])
    assert res2["orders_submitted"] == 1, res2["skipped"]
    assert held(h) == {"111111"}
    assert res2["scan_diagnostics"]["entry"]["entry_open"] == "09:50"


def test_entry_open_0930_setting(h):
    rc.set_entry_settings({"entry_open_time": "09:30"})
    res = h.tick(kst(*DAY, 9, 29, 59), ["111111"])
    assert ENTRY_OBSERVING in skipped_codes(res, "111111")
    res = h.tick(kst(*DAY, 9, 30, 0), ["111111"])
    assert res["orders_submitted"] == 1


def test_window_start_later_than_entry_open_wins():
    cfg = EntryConfig(entry_open_time="09:30")
    assert effective_entry_open(cfg, entry_start=time(9, 45), session_open=time(9, 0)) == time(9, 45)


def test_stop_loss_sell_at_0920_not_blocked_by_g0(h):
    # 09:10 legacy 로 봇이 매수(프로그램 소유) → observe 모드 09:20 에 SELL(손절) 신호.
    rc.set_entry_settings({"entry_mode": "legacy"})
    assert h.tick(kst(*DAY, 9, 10, 0), ["222222"])["orders_submitted"] == 1
    assert held(h) == {"222222"}
    rc.set_entry_settings({"entry_mode": "observe_then_enter"})
    h.quotes["222222"]["price"] = 9_700
    h.actions["222222"] = "SELL"
    res = h.tick(kst(*DAY, 9, 20, 0), ["222222"])
    assert h.broker.holdings["222222"] == 0, [
        {k: v for k, v in o.items() if "reason" in k} for o in res["orders"]]
    assert ENTRY_OBSERVING not in skipped_codes(res)


def test_special_day_delayed_open_entry_1050(monkeypatch):
    """2026-01-02 (10:00 지연 개장) → 진입 시작 10:50."""
    from app.kis_paper import entry_runtime
    from app.kis_paper.entry_filters import evaluate_entry
    from tests.test_entry_filters import cand

    rc.reset_runtime_overrides_for_tests()
    entry_runtime.reset_for_tests()

    class S:
        kis_paper_auto_order_window_start = "09:05"
        kis_paper_auto_order_window_end = "14:30"
        krx_calendar_override_path = ""

    cfg = EntryConfig()
    ctx = entry_runtime.build_entry_context(settings=S(), cfg=cfg, now=kst(2026, 1, 2, 10, 49))
    assert ctx.session_open == time(10, 0)
    assert ctx.entry_open == time(10, 50)
    assert evaluate_entry(cand(), ctx, cfg).reason_code == ENTRY_OBSERVING
    ctx2 = entry_runtime.build_entry_context(settings=S(), cfg=cfg, now=kst(2026, 1, 2, 10, 50))
    assert evaluate_entry(cand(), ctx2, cfg).passed


def test_legacy_mode_buys_at_0910(h):
    rc.set_entry_settings({"entry_mode": "legacy"})
    res = h.tick(kst(*DAY, 9, 10, 0), ["111111"])
    assert res["orders_submitted"] == 1
    assert "entry" not in res["scan_diagnostics"]
