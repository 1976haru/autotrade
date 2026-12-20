"""KIS rate limiter 대기시간 기록 — 관측 전용, 대기 규칙 불변."""
from __future__ import annotations

import asyncio

from app.core.rate_limiter import SlidingWindowRateLimiter


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    async def sleep(self, s):
        await asyncio.sleep(0)   # 다른 코루틴에 양보(동시 대기 재현) 후 가짜 시계 진행
        self.t += s


def _rl(calls=1, window=1.1):
    c = _Clock()
    return SlidingWindowRateLimiter(max_calls=calls, window_seconds=window, now_fn=c.now, sleep_fn=c.sleep), c


def test_no_wait_under_limit():
    rl, _c = _rl(calls=3, window=1.0)

    async def go():
        for _ in range(3):
            await rl.acquire()
    asyncio.run(go())
    st = rl.wait_stats()
    assert st["lifetime"] == {"acquires": 3, "waited": 0, "avg_wait_seconds": 0.0, "max_wait_seconds": 0.0}
    assert st["last_1m"]["acquires"] == 3


def test_waits_recorded_when_saturated():
    rl, c = _rl(calls=1, window=1.1)

    async def go():
        for _ in range(3):
            await rl.acquire()
    asyncio.run(go())
    st = rl.wait_stats()["lifetime"]
    assert st["acquires"] == 3
    assert st["waited"] == 2
    # 첫 호출 0초, 이후 각 ~1.1초 대기 (sliding window: 경과 > window 여야 해제)
    assert 1.09 <= st["max_wait_seconds"] <= 1.2
    assert 0.7 <= st["avg_wait_seconds"] <= 0.8


def test_concurrent_burst_queues_and_records_lock_wait():
    rl, _c = _rl(calls=1, window=1.1)

    async def go():
        await asyncio.gather(*(rl.acquire() for _ in range(3)))
    asyncio.run(go())
    st = rl.wait_stats()
    # 동시 3건 → 3번째는 앞의 2건을 기다려 ~2.2초
    assert st["lifetime"]["waited"] == 2
    assert 2.1 <= st["lifetime"]["max_wait_seconds"] <= 2.4
    assert st["last_1m"]["p95_wait_seconds"] == st["last_1m"]["max_wait_seconds"]


def test_pacing_unchanged_by_recording():
    """기록 추가 후에도 호출 간격(대기 규칙)은 같다."""
    rl, c = _rl(calls=1, window=1.1)
    stamps = []

    async def go():
        for _ in range(4):
            await rl.acquire()
            stamps.append(c.t)
    asyncio.run(go())
    gaps = [round(b - a, 2) for a, b in zip(stamps, stamps[1:])]
    assert all(1.1 <= g <= 1.12 for g in gaps)


def test_recent_windows_age_out():
    rl, c = _rl(calls=10, window=1.0)

    async def go():
        await rl.acquire()
    asyncio.run(go())
    c.t += 120
    st = rl.wait_stats()
    assert st["last_1m"]["acquires"] == 0
    assert st["last_5m"]["acquires"] == 1
    c.t += 400
    asyncio.run(go())
    st = rl.wait_stats()
    assert st["last_5m"]["acquires"] == 1          # 오래된 기록은 정리
    assert st["lifetime"]["acquires"] == 2         # 누적은 유지


def test_capacity_and_limits_reported():
    rl, _c = _rl(calls=1, window=1.1)
    st = rl.wait_stats()
    assert st["max_calls"] == 1 and st["window_seconds"] == 1.1
    assert st["capacity_per_min"] == 54.55


def test_allow_does_not_record():
    rl, _c = _rl(calls=2, window=1.0)
    assert rl.allow() and rl.allow() and not rl.allow()
    assert rl.wait_stats()["lifetime"]["acquires"] == 0


def test_endpoint(client):
    r = client.get("/api/system/kis-rate-limiter")
    assert r.status_code == 200
    body = r.json()
    assert {"max_calls", "window_seconds", "capacity_per_min", "last_1m", "last_5m", "lifetime"} <= body.keys()
    assert body["is_live_authorization"] is False


def test_by_source_per_min_counts_each_tagged_call():
    """Phase 1: 출처별(엔진/ui/presweep) 호출 수 — 대기 규칙은 그대로, 집계만."""
    import asyncio

    from app.core.rate_limiter import SlidingWindowRateLimiter, kis_call_source

    clock = [100.0]

    async def _sleep(dt):
        clock[0] += dt

    lim = SlidingWindowRateLimiter(max_calls=100, window_seconds=1.0,
                                   now_fn=lambda: clock[0], sleep_fn=_sleep)

    async def _go():
        with kis_call_source("engine"):
            for _ in range(3):
                await lim.acquire()
        with kis_call_source("ui"):
            await lim.acquire()
        await lim.acquire()                      # 표시 없음 → other

    asyncio.run(_go())
    by = lim.wait_stats()["last_1m"]["by_source_per_min"]
    assert by == {"engine": 3.0, "other": 1.0, "ui": 1.0}


def test_source_context_restored_after_block():
    from app.core.rate_limiter import KIS_CALL_SOURCE, kis_call_source
    assert KIS_CALL_SOURCE.get() == "other"
    with kis_call_source("ui"):
        assert KIS_CALL_SOURCE.get() == "ui"
    assert KIS_CALL_SOURCE.get() == "other"
