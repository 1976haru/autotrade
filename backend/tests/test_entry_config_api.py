"""진입 설정 API + 진입 후보 / 탈락 집계 / 비교 API."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.core import runtime_config as rc
from app.kis_paper import entry_market_cache as cache
from app.kis_paper import entry_runtime
from app.kis_paper.entry_market_cache import EntrySnapshot
from tests._entry_harness import kst


@pytest.fixture(autouse=True)
def _clean():
    rc.reset_runtime_overrides_for_tests()
    entry_runtime.reset_for_tests()
    yield
    rc.reset_runtime_overrides_for_tests()
    entry_runtime.reset_for_tests()


def test_get_entry_config_defaults(client):
    r = client.get("/api/runtime-config/entry")
    assert r.status_code == 200
    body = r.json()
    assert body["values"]["entry_mode"] == "observe_then_enter"
    assert body["values"]["entry_open_time"] == "09:50"
    assert "09:30" in body["options"]["entry_open_time"]
    assert body["is_live_authorization"] is False


def test_put_entry_config_and_validation(client):
    r = client.put("/api/runtime-config/entry", json={"entry_open_time": "10:00", "entry_chase_mode": "off"})
    assert r.status_code == 200
    assert r.json()["values"]["entry_open_time"] == "10:00"
    assert {c["key"] for c in r.json()["changes"]} == {"entry_open_time", "entry_chase_mode"}
    assert client.put("/api/runtime-config/entry", json={"entry_open_time": "09:40"}).status_code == 400
    assert client.put("/api/runtime-config/entry", json={"enable_live_trading": True}).status_code == 400
    assert client.put("/api/runtime-config/entry", json={}).status_code == 400


def test_entry_settings_survive_reload():
    rc.set_entry_settings({"entry_flow_mode": "gate"})
    rc._cache = None   # 파일에서 다시 읽기
    from app.kis_paper.entry_config import effective_entry_config
    assert effective_entry_config().entry_flow_mode == "gate"


def test_safety_flags_not_overridable_via_entry():
    from app.kis_paper.entry_config import ENTRY_KEYS
    for flag in ("enable_live_trading", "kis_is_paper", "enable_ai_execution"):
        assert flag not in ENTRY_KEYS


class _S:
    kis_paper_auto_order_window_start = "09:05"
    kis_paper_auto_order_window_end = "14:30"
    krx_calendar_override_path = ""
    kis_paper_universe_size = 100


def _seed(now):
    for i, (sym, tv) in enumerate([("005930", 9e11), ("000660", 5e11), ("373220", 3e8)]):
        cache.put_snapshot_for_tests(EntrySnapshot(
            symbol=sym, price=10_000, fetched_at=now, open_price=9_950, prev_close=9_900,
            low=9_900, vwap=9_980, trading_value=tv, day_change_rate=1.0), now=now)


def test_build_entry_candidates_rows_and_phase(client):
    from app.api.routes_entry_mode import build_entry_candidates
    now = kst(2026, 12, 10, 9, 45)
    _seed(now)
    db = client.test_db_factory()
    try:
        out = build_entry_candidates(db, now=now, settings=_S())
    finally:
        db.close()
    assert out["phase"]["phase"] == "OBSERVING"
    assert out["phase"]["message_ko"] == "관찰 중 — 09:50부터 진입해요"
    assert [r["symbol"] for r in out["rows"]][:2] == ["005930", "000660"]
    low = next(r for r in out["rows"] if r["symbol"] == "373220")
    assert low["gates"]["G0"]["status"] == "fail"
    assert out["summary"]["text_ko"].startswith("스캔 3종목 중 진입 조건 통과 0종목")
    out2 = None
    db = client.test_db_factory()
    try:
        out2 = build_entry_candidates(db, now=kst(2026, 12, 10, 10, 30), settings=_S())
    finally:
        db.close()
    assert out2["phase"]["message_ko"] == "진입 가능 시간"


def test_flow_badge_when_unavailable(client):
    from app.api.routes_entry_mode import build_entry_candidates
    now = kst(2026, 12, 10, 10, 30)
    for i in range(cache.PROGRAM_MIN_SAMPLES):
        cache.put_snapshot_for_tests(EntrySnapshot(
            symbol=f"Z{i}", price=1.0, fetched_at=now, trading_value=1e9), now=now)
    db = client.test_db_factory()
    try:
        out = build_entry_candidates(db, now=now, settings=_S())
    finally:
        db.close()
    assert out["flow_badge_ko"] == "수급 데이터 없음 — 수급 가산점 없이 진입 중"


def test_rejection_counts_exact(client):
    from app.api.routes_entry_mode import entry_rejection_counts, _top3
    from app.db.models import AgentDecisionLog
    now = kst(2026, 12, 10, 11, 0)
    db = client.test_db_factory()
    try:
        def row(skipped, at):
            db.add(AgentDecisionLog(created_at=at.replace(tzinfo=None), agent_name="kis_paper_scan_audit",
                                    mode="PAPER", decision="INFO", reasons=[], meta={"skipped": skipped}))
        today = now.astimezone(timezone.utc)
        row([{"reason_code": "ENTRY_CHASE_BLOCKED"}] * 3 + [{"reason_code": "HOLD_NO_SIGNAL"}], today)
        row([{"reason_code": "ENTRY_LOW_TRADING_VALUE"}, {"reason_code": "ENTRY_CHASE_BLOCKED"},
             {"reason_code": "ENTRY_GAP_OBSERVING"}, {"reason_code": "ENTRY_GAP_OBSERVING"}], today)
        row([{"reason_code": "ENTRY_CHASE_BLOCKED"}], kst(2026, 12, 9, 11, 0))  # 어제 — 제외
        db.commit()
        counts = entry_rejection_counts(db, now)
    finally:
        db.close()
    assert counts == {"ENTRY_CHASE_BLOCKED": 4, "ENTRY_GAP_OBSERVING": 2, "ENTRY_LOW_TRADING_VALUE": 1}
    assert [t["label"] for t in _top3(counts)] == ["추격 금지", "갭 관찰 중", "거래 부진"]


def test_comparison_endpoint(client):
    r = client.get("/api/auto-paper/entry-mode-comparison?start=2026-12-01&end=2026-12-09")
    assert r.status_code == 200
    body = r.json()
    assert body["observe_then_enter"]["trades"] == 0
    assert body["adoption_criteria"]["verdict"] == "INSUFFICIENT_SAMPLE"
    assert client.get("/api/auto-paper/entry-mode-comparison?start=bad").status_code == 400


def test_candidates_endpoint_smoke(client):
    r = client.get("/api/auto-paper/entry-candidates")
    assert r.status_code == 200
    assert r.json()["is_order_signal"] is False


def test_entry_codes_have_korean_no_trade_titles():
    from app.auto_paper.no_trade_reasons import NO_TRADE_REASON_TITLES_KO, normalize_no_trade_reason_code
    from app.kis_paper.entry_filters import ENTRY_BLOCK_CODES
    for code in ENTRY_BLOCK_CODES:
        assert normalize_no_trade_reason_code(code) == code
        assert NO_TRADE_REASON_TITLES_KO[code]
