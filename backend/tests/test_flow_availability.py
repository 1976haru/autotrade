"""수급 데이터 가용성 — 프로그램 필드 / 기관 추정가집계 TR 실패 처리."""
from __future__ import annotations

import asyncio
from datetime import time

from app.kis_paper import entry_market_cache as cache
from app.kis_paper import entry_runtime
from app.market_data.kis_entry_data import parse_investor_estimate
from app.market_data.kis_realtime import _extract_snapshot
from tests._entry_harness import kst


def setup_function():
    entry_runtime.reset_for_tests()


def test_snapshot_parses_new_fields_and_tolerates_missing():
    raw = {"output": {"stck_prpr": "10000", "acml_tr_pbmn": "1500000000", "pgtr_ntby_qty": "-1200",
                      "frgn_ntby_qty": "3400", "prdy_ctrt": "2.15"}}
    s = _extract_snapshot(raw)
    assert (s["trading_value"], s["program_net_buy_qty"], s["foreign_net_buy_qty"], s["day_change_rate"]) == (
        1_500_000_000.0, -1200.0, 3400.0, 2.15)
    s2 = _extract_snapshot({"output": {"stck_prpr": "10000"}})
    assert s2["trading_value"] is None and s2["program_net_buy_qty"] is None


class _Q:
    def __init__(self, sym, prog):
        self.symbol, self.price, self.trading_value = sym, 10_000, 1e9
        self.program_net_buy_qty = prog


def test_program_all_none_becomes_unavailable():
    now = kst(2026, 12, 10, 10, 0)
    for i in range(cache.PROGRAM_MIN_SAMPLES):
        cache.record_quote(_Q(f"S{i}", None), now=now)
    fa = cache.flow_availability(now)
    assert fa["program"] == "UNAVAILABLE" and fa["flow_status"] == "UNAVAILABLE"


def test_program_nonzero_available():
    now = kst(2026, 12, 10, 10, 0)
    cache.record_quote(_Q("A", 500), now=now)
    assert cache.flow_availability(now)["flow_status"] == "AVAILABLE"


def test_institution_parser_takes_latest_bucket():
    raw = {"output2": [
        {"bsop_hour_gb": "1", "frgn_fake_ntby_qty": "100", "orgn_fake_ntby_qty": ""},
        {"bsop_hour_gb": "2", "frgn_fake_ntby_qty": "120", "orgn_fake_ntby_qty": "5000"},
    ]}
    p = parse_investor_estimate(raw)
    assert p["institution_qty"] == 5000.0 and p["hour_gb"] == 2
    assert parse_investor_estimate({})["institution_qty"] is None


class _FailClient:
    calls = 0

    async def inquire_investor_trend_estimate(self, symbol):
        type(self).calls += 1
        raise TimeoutError("kis timeout")


class _OkClient:
    calls = 0

    async def inquire_investor_trend_estimate(self, symbol):
        type(self).calls += 1
        return {"output2": [{"bsop_hour_gb": "2", "orgn_fake_ntby_qty": "7000"}]}


def test_institution_before_1000_not_called():
    _OkClient.calls = 0
    q = asyncio.run(entry_runtime.fetch_institution_estimate(
        "A", client=_OkClient(), now=kst(2026, 12, 10, 9, 55), session_open=time(9, 0)))
    assert q is None and _OkClient.calls == 0


def test_institution_failure_returns_none_and_marks_unavailable():
    _FailClient.calls = 0
    for i, sym in enumerate(["A", "B", "C"]):
        q = asyncio.run(entry_runtime.fetch_institution_estimate(
            sym, client=_FailClient(), now=kst(2026, 12, 10, 10, 5 + i), session_open=time(9, 0)))
        assert q is None
    assert cache.flow_availability(kst(2026, 12, 10, 10, 10))["institution"] == "UNAVAILABLE"


def test_institution_cached_10min():
    _OkClient.calls = 0
    now = kst(2026, 12, 10, 10, 5)
    for m in (0, 3, 9):
        assert asyncio.run(entry_runtime.fetch_institution_estimate(
            "A", client=_OkClient(), now=kst(2026, 12, 10, 10, 5 + m), session_open=time(9, 0))) == 7000.0
    assert _OkClient.calls == 1
    asyncio.run(entry_runtime.fetch_institution_estimate(
        "A", client=_OkClient(), now=kst(2026, 12, 10, 10, 15, 1), session_open=time(9, 0)))
    assert _OkClient.calls == 2
    assert cache.flow_availability(now)["institution"] == "AVAILABLE"
