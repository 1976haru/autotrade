"""끝난 날 분봉 저장소 — 재조회 0, 온전한 하루만 저장, 분할 감지, 손상 파일 무해."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from app.market_data import kis_realtime as kr
from app.market_data import minute_bar_store as store

NOW = datetime(2026, 12, 22, 1, 0, tzinfo=timezone.utc)   # 화 10:00 KST


def _day(d: str, price: float = 100.0, last: str = "153000") -> list[dict]:
    return [{"d": d, "t": t, "o": price, "h": price, "l": price, "c": price, "v": 1.0}
            for t in ("090000", "100000", "130000", last)]


@pytest.fixture(autouse=True)
def _iso(tmp_path):
    kr.reset_bars_cache()
    kr._store_rechecked.clear()
    store.enable(tmp_path / "bars")
    yield
    store.enable(None)
    kr.reset_bars_cache()
    kr._store_rechecked.clear()


def _fake_fetch(monkeypatch, price=100.0, last="153000"):
    calls: list[str] = []

    async def fetch(_c, _s, d):
        calls.append(d)
        wd = datetime.strptime(d, "%Y%m%d").weekday()
        return _day(d, price, last) if wd < 5 else []
    monkeypatch.setattr(kr, "_fetch_full_day_minutes_cached", fetch)
    return calls


def test_restart_reuses_finished_days(monkeypatch):
    calls = _fake_fetch(monkeypatch)
    first = asyncio.run(kr._prior_days_bars(None, "005930", NOW))
    traded = [d for d in calls if datetime.strptime(d, "%Y%m%d").weekday() < 5]
    assert traded and first
    kr.reset_bars_cache()                                    # 앱 재시작
    calls.clear()
    assert asyncio.run(kr._prior_days_bars(None, "005930", NOW)) == first
    assert not set(calls) & set(traded)


def test_incomplete_day_is_not_saved(monkeypatch):
    calls = _fake_fetch(monkeypatch, last="133000")
    asyncio.run(kr._prior_days_bars(None, "005930", NOW))
    n = len(calls)
    kr.reset_bars_cache()
    asyncio.run(kr._prior_days_bars(None, "005930", NOW))
    assert len(calls) == 2 * n
    assert not store.is_complete_day(_day("20261221") + _day("20261220"), "20261221")


def test_split_drops_stored_bars_once(monkeypatch):
    calls = _fake_fetch(monkeypatch, price=100.0)
    prior = asyncio.run(kr._prior_days_bars(None, "005930", NOW))
    assert asyncio.run(kr._recheck_stored_bars(None, "005930", NOW, prior, 101.0)) is prior
    calls.clear()
    _fake = _fake_fetch(monkeypatch, price=20.0)             # 5:1 분할 후 다시 받은 값
    fixed = asyncio.run(kr._recheck_stored_bars(None, "005930", NOW, prior, 20.0))
    assert fixed[-1]["c"] == 20.0 and _fake
    _fake.clear()
    asyncio.run(kr._recheck_stored_bars(None, "005930", NOW, fixed, 5.0))
    assert _fake == []                                       # 종목당 하루 1회


def test_corrupt_file_and_other_interval_are_ignored(tmp_path):
    store.save("005930", "20261221", 30, _day("20261221"))
    assert store.load("005930", "20261221", 30)
    assert store.load("005930", "20261221", 60) is None
    (tmp_path / "bars" / "005930.json").write_text("{broken", encoding="utf-8")
    assert store.load("005930", "20261221", 30) is None
    assert store.load("../x", "20261221", 30) is None


def test_disabled_by_default_and_keeps_ten_days():
    for i in range(1, 15):
        store.save("000660", f"202612{i:02d}", 30, _day(f"202612{i:02d}"))
    assert store.load("000660", "20261204", 30) is None and store.load("000660", "20261205", 30)
    store.enable(None)
    assert store.load("000660", "20261214", 30) is None
