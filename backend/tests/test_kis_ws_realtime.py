"""Phase 1 — KIS WebSocket 실시간 체결가: 파싱·구독 우선순위·청산선 깨우기·재연결.

실제 KIS 접속 0건(fake websocket). 이 모듈은 주문을 만들지 않는다는 것도 검증한다.
"""
from __future__ import annotations

import asyncio
import json

from app.market import kis_ws as kw


def _rec(sym: str, price: float, t: str = "093015") -> list[str]:
    f = [""] * kw.H0STCNT0_FIELDS
    f[0], f[1], f[2] = sym, t, str(price)
    f[5], f[6], f[7], f[8], f[9] = "1.5", "70500", "70000", "71500", "69800"
    f[13], f[14] = "123456", "8700000000"
    return f


def _msg(*recs: list[str]) -> str:
    return f"0|H0STCNT0|{len(recs)}|" + "^".join(x for r in recs for x in r)


def test_parse_single_and_multi_records():
    ticks = kw.parse_trade_message(_msg(_rec("005930", 71000), _rec("000660", 180000)),
                                   clock=lambda: 5.0)
    assert [t.symbol for t in ticks] == ["005930", "000660"]
    t = ticks[0]
    assert t.price == 71000 and t.vwap == 70500 and t.acml_value == 8.7e9
    assert t.received_mono == 5.0


def test_parse_ignores_garbage_and_other_tr():
    assert kw.parse_trade_message("") == []
    assert kw.parse_trade_message('{"header":{}}') == []
    assert kw.parse_trade_message("0|H0STASP0|1|a^b") == []
    assert kw.parse_trade_message("0|H0STCNT0|1|005930^0930") == []   # 필드 부족


def test_price_book_freshness():
    now = [100.0]
    book = kw.RealtimePriceBook(clock=lambda: now[0])
    book.update(kw.parse_trade_message(_msg(_rec("005930", 71000)), clock=lambda: now[0])[0])
    assert book.get("005930").price == 71000
    now[0] += 11
    assert book.get("005930", max_age_seconds=10) is None


def test_targets_priority_held_first_and_limit():
    tg = kw.RealtimeTargets()
    tg.publish(exit_levels={f"H{i:05d}": (1, 2) for i in range(3)},
               pending=["P00001", "H00000"], candidates=[f"C{i:05d}" for i in range(60)])
    d = tg.desired()
    assert len(d) == kw.MAX_SUBSCRIPTIONS
    assert d[:3] == ["H00000", "H00001", "H00002"] and d[3] == "P00001"
    assert d.count("H00000") == 1


def test_exit_cross_watcher_stop_take_and_cooldown():
    tg = kw.RealtimeTargets()
    tg.publish(exit_levels={"005930": (69000.0, 73000.0)})
    fired = []
    now = [0.0]
    w = kw.ExitCrossWatcher(tg, lambda s, k, p: fired.append((s, k)), cooldown_seconds=15,
                            clock=lambda: now[0])
    mk = lambda p: kw.parse_trade_message(_msg(_rec("005930", p)))[0]  # noqa: E731
    assert w.check(mk(70000)) is None
    assert w.check(mk(68900)) == "STOP_LOSS"
    assert w.check(mk(68800)) is None                 # 쿨다운
    now[0] += 16
    assert w.check(mk(73100)) == "TAKE_PROFIT"
    assert fired == [("005930", "STOP_LOSS"), ("005930", "TAKE_PROFIT")]


def test_watcher_ignores_unowned_symbols():
    tg = kw.RealtimeTargets()
    w = kw.ExitCrossWatcher(tg, lambda *a: (_ for _ in ()).throw(AssertionError("no")))
    assert w.check(kw.parse_trade_message(_msg(_rec("123456", 1)))[0]) is None


class FakeWS:
    def __init__(self, incoming: list[str], close_after: bool = True):
        self.sent: list[dict] = []
        self.raw_sent: list[str] = []
        self._in = list(incoming)
        self._close_after = close_after
        self.closed = False

    async def send(self, msg: str) -> None:
        self.raw_sent.append(msg)
        try:
            self.sent.append(json.loads(msg))
        except ValueError:
            pass

    async def recv(self):
        if self._in:
            return self._in.pop(0)
        if self._close_after:
            raise ConnectionError("closed")
        await asyncio.sleep(3600)

    async def close(self) -> None:
        self.closed = True


def _feed(ws_list, targets, watcher=None):
    it = iter(ws_list)

    async def connector(url):
        return next(it)

    async def approval():
        return "KEY"
    return kw.KisRealtimeFeed(url="ws://fake", approval=approval, book=kw.RealtimePriceBook(),
                              targets=targets, watcher=watcher, connector=connector,
                              reconcile_seconds=0.01, max_backoff_seconds=0.01)


def test_feed_subscribes_updates_book_and_wakes_on_stop_cross():
    tg = kw.RealtimeTargets()
    tg.publish(exit_levels={"005930": (69000.0, 0.0)})
    wakes = []
    w = kw.ExitCrossWatcher(tg, lambda s, k, p: wakes.append((s, k, p)))
    ping = json.dumps({"header": {"tr_id": "PINGPONG", "datetime": "20261221093000"}})
    ws = FakeWS([ping, _msg(_rec("005930", 68500))])
    feed = _feed([ws], tg, w)

    async def go():
        try:
            await asyncio.wait_for(feed._session(), timeout=2)
        except ConnectionError:
            pass
    asyncio.run(go())
    subs = [m for m in ws.sent if m.get("body")]
    assert subs[0]["body"]["input"] == {"tr_id": "H0STCNT0", "tr_key": "005930"}
    assert subs[0]["header"]["tr_type"] == "1" and subs[0]["header"]["approval_key"] == "KEY"
    assert ping in ws.raw_sent                         # PINGPONG 그대로 반송
    assert feed.book.get("005930").price == 68500
    assert wakes == [("005930", "STOP_LOSS", 68500.0)]
    assert ws.closed


def test_feed_unsubscribes_dropped_symbols():
    tg = kw.RealtimeTargets()
    tg.publish(candidates=["000001", "000002"])
    ws = FakeWS([])
    feed = _feed([ws], tg)

    async def go():
        await feed._sync_subscriptions(ws, "KEY")
        tg.publish(candidates=["000002", "000003"])
        await feed._sync_subscriptions(ws, "KEY")
    asyncio.run(go())
    ops = [(m["header"]["tr_type"], m["body"]["input"]["tr_key"]) for m in ws.sent]
    assert ops == [("1", "000001"), ("1", "000002"), ("2", "000001"), ("1", "000003")]
    assert feed.subscribed == {"000002", "000003"}


def test_feed_reconnects_and_resubscribes_after_drop():
    tg = kw.RealtimeTargets()
    tg.publish(exit_levels={"005930": (1.0, 0.0)})
    ws1, ws2 = FakeWS([]), FakeWS([], close_after=False)
    feed = _feed([ws1, ws2], tg)

    async def go():
        feed.start()
        for _ in range(200):
            await asyncio.sleep(0.01)
            if ws2.sent:
                break
        await feed.stop()
    asyncio.run(go())
    assert feed.reconnects >= 1
    assert ws2.sent and ws2.sent[0]["body"]["input"]["tr_key"] == "005930"


def test_build_feed_off_by_default_and_refuses_live():
    class S:
        kis_realtime_ws_enabled = False
        enable_live_trading = False
        kis_app_key = "k"
        kis_app_secret = "s"
        kis_is_paper = True
    assert kw.build_feed_from_settings(S(), lambda *a: None) is None
    S.kis_realtime_ws_enabled = True
    S.enable_live_trading = True
    assert kw.build_feed_from_settings(S(), lambda *a: None) is None
    S.enable_live_trading = False
    f = kw.build_feed_from_settings(S(), lambda *a: None)
    assert f is not None and f.url == kw.WS_URL_PAPER


def test_module_never_touches_order_path():
    """주문 경로를 import·호출하지 않는다(코드 문자열 기준, 주석·docstring 제외)."""
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(kw))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names.add(getattr(node, "module", "") or "")
            names.update(a.name for a in node.names)
        if isinstance(node, ast.Attribute):
            names.add(node.attr)
        if isinstance(node, ast.Name):
            names.add(node.id)
    for banned in ("route_order", "OrderExecutor", "place_order", "app.execution",
                   "get_broker", "PermissionGate"):
        assert banned not in names, banned
