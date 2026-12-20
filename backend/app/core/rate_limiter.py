import asyncio
import contextlib
import contextvars
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import lru_cache

# ── KIS 호출 출처 표시 (관측 전용, Phase 1) ───────────────────────────────────
#   엔진(자동매매 틱) / ui(화면 HTTP 요청) / presweep(진입 전 사전조회) / other.
#   limiter 대기 규칙에는 영향 없음 — 통계를 출처별로 나눠 보여줄 때만 쓴다.
KIS_CALL_SOURCE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "kis_call_source", default="other")


@contextlib.contextmanager
def kis_call_source(name: str):
    """with kis_call_source("engine"): ... — 블록 안 KIS 호출을 해당 출처로 집계."""
    token = KIS_CALL_SOURCE.set(str(name))
    try:
        yield
    finally:
        KIS_CALL_SOURCE.reset(token)


@dataclass
class SlidingWindowRateLimiter:
    """간단한 in-memory 호출 제한기. 운영 단계에서는 Redis 기반으로 교체한다.

    `allow()` is the cheap non-blocking check. `acquire()` blocks the current
    coroutine until a slot is available, then records the call — useful when
    wrapping outbound HTTP calls (e.g. KIS) so the caller does not have to
    handle the rate-limit decision itself.

    `now_fn` / `sleep_fn` default to the real monotonic clock and asyncio.sleep
    but are injectable so the pacing can be exercised deterministically and
    without real wall-clock waits in tests (e.g. the KIS 2 req/s measurement).
    """

    max_calls: int
    window_seconds: float
    calls: deque[float] = field(default_factory=deque)
    now_fn: Callable[[], float] = time.monotonic
    sleep_fn: Callable[[float], Awaitable[None]] = field(default=asyncio.sleep, repr=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)
    # 대기시간 기록(관측 전용) — acquire() 가 슬롯을 얻기까지 기다린 시간. 동작(대기 규칙)에는 영향 없음.
    _waits: deque[tuple[float, float, str]] = field(default_factory=deque, init=False, repr=False)
    _total_acquires: int = field(default=0, init=False, repr=False)
    _total_waited: int = field(default=0, init=False, repr=False)
    _total_wait_seconds: float = field(default=0.0, init=False, repr=False)
    _max_wait_seconds: float = field(default=0.0, init=False, repr=False)

    def allow(self) -> bool:
        now = self.now_fn()
        while self.calls and now - self.calls[0] > self.window_seconds:
            self.calls.popleft()
        if len(self.calls) >= self.max_calls:
            return False
        self.calls.append(now)
        return True

    async def acquire(self) -> None:
        """Block until under the limit, then record the call. Coroutine-safe.

        대기시간(락 대기 + 슬롯 대기)을 기록한다 — 관측 전용, 대기 규칙은 그대로.
        """
        started = self.now_fn()
        async with self._lock:
            while True:
                now = self.now_fn()
                while self.calls and now - self.calls[0] > self.window_seconds:
                    self.calls.popleft()
                if len(self.calls) < self.max_calls:
                    self.calls.append(now)
                    self._record_wait(now, max(0.0, now - started))
                    return
                wait = self.window_seconds - (now - self.calls[0])
                await self.sleep_fn(max(wait, 0.01))

    # ── 대기시간 기록 (관측 전용) ───────────────────────────────────────────
    _STATS_HORIZON_SECONDS = 300.0
    _WAITED_THRESHOLD_SECONDS = 0.01

    def _record_wait(self, now: float, waited: float) -> None:
        self._total_acquires += 1
        self._total_wait_seconds += waited
        if waited > self._WAITED_THRESHOLD_SECONDS:
            self._total_waited += 1
        if waited > self._max_wait_seconds:
            self._max_wait_seconds = waited
        self._waits.append((now, waited, KIS_CALL_SOURCE.get()))
        while self._waits and now - self._waits[0][0] > self._STATS_HORIZON_SECONDS:
            self._waits.popleft()

    def wait_stats(self) -> dict:
        """누적 + 최근 1분/5분 대기시간 요약 (초). 읽기 전용."""
        now = self.now_fn()

        def _window(seconds: float) -> dict:
            rows = [(w, src) for t, w, src in self._waits if now - t <= seconds]
            ws = sorted(w for w, _ in rows)
            n = len(ws)
            by_source: dict[str, float] = {}
            for _, src in rows:
                by_source[src] = by_source.get(src, 0) + 1
            by_source_per_min = {k: round(v * 60.0 / seconds, 2) for k, v in sorted(by_source.items())}
            if n == 0:
                return {"acquires": 0, "waited": 0, "avg_wait_seconds": 0.0,
                        "p95_wait_seconds": 0.0, "max_wait_seconds": 0.0, "acquires_per_min": 0.0,
                        "by_source_per_min": {}}
            return {
                "acquires": n,
                "waited": sum(1 for w in ws if w > self._WAITED_THRESHOLD_SECONDS),
                "avg_wait_seconds": round(sum(ws) / n, 3),
                "p95_wait_seconds": round(ws[min(n - 1, int(n * 0.95))], 3),
                "max_wait_seconds": round(ws[-1], 3),
                "acquires_per_min": round(n * 60.0 / seconds, 2),
                "by_source_per_min": by_source_per_min,
            }

        total = self._total_acquires
        return {
            "max_calls": self.max_calls,
            "window_seconds": self.window_seconds,
            "capacity_per_min": round(self.max_calls * 60.0 / self.window_seconds, 2) if self.window_seconds else None,
            "last_1m": _window(60.0),
            "last_5m": _window(self._STATS_HORIZON_SECONDS),
            "lifetime": {
                "acquires": total,
                "waited": self._total_waited,
                "avg_wait_seconds": round(self._total_wait_seconds / total, 3) if total else 0.0,
                "max_wait_seconds": round(self._max_wait_seconds, 3),
            },
        }


@lru_cache(maxsize=1)
def get_kis_rate_limiter() -> "SlidingWindowRateLimiter":
    """Process-wide *shared* KIS rate limiter.

    KIS 의 호출 제한은 *계좌(account) 단위* 다. KisClient 인스턴스마다 별도
    limiter 를 두면(per-instance) 동시에 도는 경로(유니버스 시세 스캔 + 체결
    폴링 + 잔고/포지션 UI 폴링)가 *각자* 한도 안이어도 *합산*으론 계좌 한도를
    초과해 EGW00201("초당 거래건수 초과") 폭주가 난다(2026-06-05: 4,556건).
    모든 KisClient 가 이 단일 limiter 를 공유해 aggregate 호출을 한도 이하로 묶는다.

    단일 asyncio 이벤트루프(uvicorn) 가정 — 내부 asyncio.Lock 은 첫 await 시점에
    현재 루프에 바인딩된다. (운영 단계 다중 프로세스는 Redis 기반으로 교체.)
    """
    from app.core.config import get_settings
    s = get_settings()
    return SlidingWindowRateLimiter(
        max_calls=int(s.kis_rate_limit_calls),
        window_seconds=float(s.kis_rate_limit_window_seconds),
    )
