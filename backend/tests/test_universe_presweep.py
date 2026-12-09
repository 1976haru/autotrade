"""사전 스윕 — rate limiter 준수(공유 client), 틱 비차단, 실패 종목 건너뜀, 부분 완료로도 순위."""
from __future__ import annotations

import asyncio
import time as _time

from app.kis_paper import entry_market_cache as cache
from app.kis_paper import entry_runtime
from app.kis_paper.entry_config import EntryConfig
from app.core.rate_limiter import SlidingWindowRateLimiter
from tests._entry_harness import kst

NOW = kst(2026, 12, 10, 9, 41)


class _Client:
    """get_price 만 — 공유 rate limiter 경유(KisClient._throttle 과 동일)."""

    def __init__(self, limiter, fail=()):
        self.limiter, self.fail, self.calls = limiter, set(fail), []

    async def get_price(self, symbol):
        await self.limiter.acquire()
        self.calls.append(_time.monotonic())
        if symbol in self.fail:
            raise RuntimeError("EGW00201")
        n = int(symbol[-3:])
        return {"output": {"stck_prpr": "10000", "acml_tr_pbmn": str((n + 1) * 10_000_000),
                           "stck_oprc": "9900", "stck_sdpr": "9800"}}


class S:
    kis_paper_auto_order_window_start = "09:05"
    kis_paper_auto_order_window_end = "14:30"
    krx_calendar_override_path = ""


def setup_function():
    entry_runtime.reset_for_tests()


def test_presweep_100_symbols_respects_limiter_and_skips_failures():
    syms = [f"S{i:03d}" for i in range(100)]
    limiter = SlidingWindowRateLimiter(max_calls=50, window_seconds=1.0)
    client = _Client(limiter, fail={"S007", "S050"})
    out = asyncio.run(entry_runtime.run_presweep(
        syms, client=client, now_fn=lambda: NOW, include_daily=False))
    assert out["total"] == 100 and out["done"] == 100 and out["failed"] == 2
    assert out["duration_sec"] is not None
    snaps = cache.snapshots(NOW)
    assert len(snaps) == 98 and "S007" not in snaps
    # 1초 창에 50회를 넘지 않음
    calls = sorted(client.calls)
    for i in range(len(calls) - 50):
        assert calls[i + 50] - calls[i] >= 0.99
    ctx = entry_runtime.build_entry_context(settings=S(), cfg=EntryConfig(), now=NOW)
    assert ctx.value_percentile["S099"] == 1.0


def test_partial_sweep_still_ranks_available_data():
    syms = [f"S{i:03d}" for i in range(10)]
    limiter = SlidingWindowRateLimiter(max_calls=100, window_seconds=1.0)
    asyncio.run(entry_runtime.run_presweep(
        syms[:5], client=_Client(limiter), now_fn=lambda: NOW, include_daily=False))
    ctx = entry_runtime.build_entry_context(settings=S(), cfg=EntryConfig(), now=NOW, universe=syms)
    assert set(ctx.value_percentile) == set(syms[:5])


def test_presweep_is_background_and_does_not_block_tick():
    async def main():
        limiter = SlidingWindowRateLimiter(max_calls=5, window_seconds=1.0)
        client = _Client(limiter)
        t0 = _time.monotonic()
        started = entry_runtime.maybe_start_presweep(
            cfg=EntryConfig(), settings=S(), now=NOW, symbols=[f"S{i:03d}" for i in range(30)],
            client=client)
        elapsed = _time.monotonic() - t0
        again = entry_runtime.maybe_start_presweep(
            cfg=EntryConfig(), settings=S(), now=NOW, symbols=["S001"], client=client)
        entry_runtime.reset_for_tests()   # cancel background task
        await asyncio.sleep(0)
        return started, again, elapsed
    started, again, elapsed = asyncio.run(main())
    assert started is True and again is False      # 하루 1회
    assert elapsed < 0.2


def test_presweep_due_window():
    cfg = EntryConfig()
    assert not entry_runtime.presweep_due(cfg=cfg, settings=S(), now=kst(2026, 12, 10, 9, 39))
    assert entry_runtime.presweep_due(cfg=cfg, settings=S(), now=kst(2026, 12, 10, 9, 40))
    from dataclasses import replace
    assert not entry_runtime.presweep_due(cfg=replace(cfg, entry_mode="legacy"),
                                          settings=S(), now=kst(2026, 12, 10, 9, 45))
