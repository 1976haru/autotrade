"""오늘 분봉 증분 갱신 (Phase 1) — TTL 만료 시 하루 전체(최대 5콜) 대신 최신 창 1콜."""
from __future__ import annotations

import asyncio

import pytest

from app.market_data import kis_realtime as kr


def _row(d: str, t: str, c: float) -> dict:
    return {"stck_bsop_date": d, "stck_cntg_hour": t, "stck_oprc": c, "stck_hgpr": c,
            "stck_lwpr": c, "stck_prpr": c, "cntg_vol": 10}


class FakeClient:
    def __init__(self, windows: dict[str, list[dict]]):
        self.windows = windows      # hour → rows
        self.calls: list[str] = []

    async def inquire_time_dailychartprice(self, symbol, *, date, hour):
        self.calls.append(hour)
        return {"output2": self.windows.get(hour, [])}


DATE = "20261221"


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    kr.reset_bars_cache()
    monkeypatch.setattr(kr, "_FETCH_MIN_INTERVAL", 0.0, raising=False)
    monkeypatch.setattr(kr, "to_kst", lambda now: _FakeKst())
    yield
    kr.reset_bars_cache()


class _FakeKst:
    def __init__(self, hhmmss: str = "103000"):
        self._h = hhmmss

    def strftime(self, fmt: str) -> str:
        return DATE if fmt == "%Y%m%d" else self._h


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


def test_refresh_uses_single_call_and_merges(monkeypatch):
    cached = [kr._parse_intraday_ohlcv({"output2": [_row(DATE, f"10{m:02d}00", 100 + m)]})[0]
              for m in range(0, 20)]                      # 10:00~10:19
    client = FakeClient({"103000": [_row(DATE, f"10{m:02d}00", 200 + m) for m in range(15, 31)]})
    monkeypatch.setattr(kr, "_now_kst_hhmmss", lambda: "103000")
    out = _run(kr._refresh_today_minutes(client, "005930", DATE, cached))
    assert client.calls == ["103000"]                    # 증분 1콜만
    ts = [b["t"] for b in out]
    assert ts == sorted(ts) and ts[0] == "100000" and ts[-1] == "103000"
    assert len(ts) == len(set(ts)) == 31
    by_t = {b["t"]: b["c"] for b in out}
    assert by_t["101900"] == 219.0                      # 겹친 분(부분봉)은 최신값으로 덮어씀
    assert by_t["100500"] == 105.0                      # 창 밖 과거봉은 보존


def test_gap_falls_back_to_full_day(monkeypatch):
    cached = kr._parse_intraday_ohlcv({"output2": [_row(DATE, "090000", 100)]})
    windows = {"140000": [_row(DATE, f"13{m:02d}00", 300) for m in range(0, 60)]}
    client = FakeClient(windows)
    monkeypatch.setattr(kr, "_now_kst_hhmmss", lambda: "140000")
    called = {}

    async def _full(c, s, d):
        called["full"] = True
        return [{"d": d, "t": "090000", "o": 1, "h": 1, "l": 1, "c": 1, "v": 0}]
    monkeypatch.setattr(kr, "_fetch_full_day_minutes", _full)
    _run(kr._refresh_today_minutes(client, "005930", DATE, cached))
    assert called.get("full") is True                    # 빈틈 → 전체 재조회(정합성 우선)


def test_empty_window_keeps_cache(monkeypatch):
    cached = kr._parse_intraday_ohlcv({"output2": [_row(DATE, "100000", 100)]})
    client = FakeClient({})
    monkeypatch.setattr(kr, "_now_kst_hhmmss", lambda: "100500")
    out = _run(kr._refresh_today_minutes(client, "005930", DATE, cached))
    assert out == cached and client.calls == ["100500"]


def test_prior_day_not_refetched(monkeypatch):
    cached = kr._parse_intraday_ohlcv({"output2": [_row("20261218", "100000", 100)]})
    client = FakeClient({})
    out = _run(kr._refresh_today_minutes(client, "005930", "20261218", cached))
    assert out == cached and client.calls == []          # 과거 일자 → 호출 0


def test_hour_clamped_to_session():
    assert kr._incremental_hour("083000") == "090000"
    assert kr._incremental_hour("161500") == "153000"
    assert kr._incremental_hour("101500") == "101500"


def test_cached_wrapper_uses_incremental_after_ttl(monkeypatch):
    full_calls, inc_calls = [], []

    async def _full(c, s, d):
        full_calls.append(1)
        return [{"d": d, "t": "100000", "o": 1, "h": 1, "l": 1, "c": 1, "v": 0}]

    async def _inc(c, s, d, cached):
        inc_calls.append(len(cached))
        return cached + [{"d": d, "t": "100100", "o": 2, "h": 2, "l": 2, "c": 2, "v": 0}]
    monkeypatch.setattr(kr, "_fetch_full_day_minutes", _full)
    monkeypatch.setattr(kr, "_refresh_today_minutes", _inc)
    t = [1000.0]
    monkeypatch.setattr(kr._time, "perf_counter", lambda: t[0])
    _run(kr._fetch_full_day_minutes_cached(None, "005930", DATE))
    _run(kr._fetch_full_day_minutes_cached(None, "005930", DATE))      # TTL 내 → 캐시
    t[0] += kr._TODAY_MIN_TTL_SEC + 1
    out = _run(kr._fetch_full_day_minutes_cached(None, "005930", DATE))
    assert full_calls == [1] and inc_calls == [1] and len(out) == 2
