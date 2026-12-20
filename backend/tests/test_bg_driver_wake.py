"""Phase 1 — 실시간 청산선 돌파 시 엔진 틱 앞당기기(request_wake)."""
from __future__ import annotations

import asyncio
import time

from app.auto_paper.background_driver import get_background_tick_driver


def test_wake_cuts_sleep_short():
    d = get_background_tick_driver()

    async def go():
        d._stop_event = asyncio.Event()
        d._wake_event = asyncio.Event()
        d._last_tick_mono = 0.0                    # 직전 틱이 오래전 → 간격 대기 없음
        t0 = time.monotonic()
        task = asyncio.create_task(d._sleep_or_wake(30))
        await asyncio.sleep(0.05)
        assert d.request_wake("STOP_LOSS:005930") is True
        await task
        return time.monotonic() - t0
    elapsed = asyncio.run(go())
    assert elapsed < 1.0
    assert d.last_wake_reason == "STOP_LOSS:005930"


def test_wake_respects_min_spacing_after_recent_tick(monkeypatch):
    d = get_background_tick_driver()
    monkeypatch.setattr(type(d), "WAKE_MIN_SPACING_SECONDS", 0.3)

    async def go():
        d._stop_event = asyncio.Event()
        d._wake_event = asyncio.Event()
        d._last_tick_mono = time.monotonic()       # 방금 틱 시작
        d._wake_event.set()
        t0 = time.monotonic()
        await d._sleep_or_wake(30)
        return time.monotonic() - t0
    assert 0.25 <= asyncio.run(go()) < 1.0


def test_request_wake_noop_when_not_running():
    d = get_background_tick_driver()
    d._stop_event = None
    assert d.request_wake("x") is False


def test_publish_exit_levels_only_bot_owned():
    from app.kis_paper.driver_bridge import _publish_realtime_exit_levels
    from app.market.kis_ws import get_realtime_targets
    held = {"005930": {"avg_price": 70000}, "000660": {"avg_price": 180000},
            "035720": {"avg_price": 0}}
    _publish_realtime_exit_levels(held, frozenset({"005930", "035720"}))
    lv = get_realtime_targets().exit_levels
    assert set(lv) == {"005930"}                  # 수동 보유·평단 미상 제외
    stop, take = lv["005930"]
    assert stop < 70000 < take
    _publish_realtime_exit_levels(held, None)     # 소유 미상 → 아무것도 게시 안 함
    assert get_realtime_targets().exit_levels == {}
