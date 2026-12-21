"""ETF 추세 신호 — 미래 정보 차단, 자료 부족 시 현금, 하루 1회 조회, 주문 경로 미접촉."""
from __future__ import annotations

import ast
import inspect
from datetime import date, datetime, timedelta, timezone

import pytest

from app.api import routes_lowfreq as rl
from app.lowfreq import etf_trend as et


def _closes(end: date, n: int, f) -> list[tuple[str, float]]:
    days, d = [], end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return [(x.strftime("%Y%m%d"), float(f(i))) for i, x in enumerate(reversed(days))]


ASOF = date(2026, 12, 22)


def test_signal_ignores_current_month_prices():
    base = _closes(date(2026, 11, 30), 220, lambda i: 100 + i)
    a = et.month_end_signal("X", "x", base + [("20261221", 1.0)], asof=ASOF)
    b = et.month_end_signal("X", "x", base + [("20261221", 9e9)], asof=ASOF)
    assert a.above_trend is b.above_trend is True
    assert a.signal_date == b.signal_date == "20261130" and a.sma == b.sma


def test_below_trend_and_short_history_go_to_cash():
    up = _closes(date(2026, 11, 30), 220, lambda i: 100 + i)
    down = _closes(date(2026, 11, 30), 220, lambda i: 400 - i)
    syms = list(et.RISK_ASSETS)
    closes = {syms[0]: up, syms[1]: down, syms[2]: up[-199:], syms[3]: up, syms[4]: up,
              et.CASH_ASSET[0]: [("20261221", 100_000.0)]}
    plan = et.build_plan(closes, asof=ASOF, budget_krw=10_000_000)
    w = {r["symbol"]: r["target_weight"] for r in plan["rows"]}
    assert [w[s] for s in syms] == [0.2, 0.0, 0.0, 0.2, 0.2]
    assert w[et.CASH_ASSET[0]] == pytest.approx(0.4) and sum(w.values()) == pytest.approx(1.0)
    assert plan["complete"] is False and plan["is_order_signal"] is False
    assert plan["auto_order_supported"] is False


def test_stale_last_month_is_not_a_signal():
    s = et.month_end_signal("X", "x", _closes(date(2026, 10, 30), 220, lambda i: 100 + i), asof=ASOF)
    assert s.ok is False


class FakeClient:
    def __init__(self, end: date, *, fail: bool = False, bars: int = 400):
        self.rows, self.fail, self.calls = _closes(end, bars, lambda i: 1000 + i), fail, 0

    async def inquire_daily_itemchartprice(self, symbol, *, start_date, end_date, adjusted=True):
        self.calls += 1
        if self.fail:
            raise RuntimeError("boom")
        got = [r for r in self.rows if start_date <= r[0] <= end_date][-100:]
        return {"output2": [{"stck_bsop_date": d, "stck_clpr": str(int(c))} for d, c in reversed(got)]}


@pytest.fixture(autouse=True)
def _reset():
    rl.reset_cache_for_tests()
    yield
    rl.reset_cache_for_tests()


def _kst_today() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=9)).date()


def test_api_pages_history_and_calls_kis_once_per_day(client, monkeypatch):
    fake = FakeClient(_kst_today())
    monkeypatch.setattr(rl, "_client", lambda: fake)
    r = client.get("/api/lowfreq/etf-trend?budget_krw=1000000")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["complete"] is True and len(body["rows"]) == 6
    n = fake.calls
    assert 0 < n <= 21
    assert client.get("/api/lowfreq/etf-trend?budget_krw=2000000").json()["budget_krw"] == 2_000_000
    assert fake.calls == n                                   # 캐시 → 추가 호출 0


def test_api_failure_is_503_and_not_cached(client, monkeypatch):
    fake = FakeClient(_kst_today(), fail=True)
    monkeypatch.setattr(rl, "_client", lambda: fake)
    assert client.get("/api/lowfreq/etf-trend").status_code == 503
    fake.fail = False
    assert client.get("/api/lowfreq/etf-trend").status_code == 200


def test_api_without_kis_client_and_bad_budget(client, monkeypatch):
    monkeypatch.setattr(rl, "_client", lambda: None)
    assert client.get("/api/lowfreq/etf-trend").status_code == 503
    assert client.get("/api/lowfreq/etf-trend?budget_krw=1").status_code == 422


def test_never_touches_order_path():
    for mod in (rl, et):
        names = set()
        for node in ast.walk(ast.parse(inspect.getsource(mod))):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names.add(getattr(node, "module", "") or "")
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
        assert not names & {"route_order", "OrderExecutor", "place_order", "PermissionGate"}
        assert not any(n.startswith("app.execution") for n in names)
