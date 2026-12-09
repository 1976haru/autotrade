"""관찰 후 진입 G0~G6 + rank_score — 순수 함수 (게이트별 파라미터화)."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, time, timedelta, timezone

import pytest

from app.kis_paper.entry_config import EntryConfig
from app.kis_paper.entry_filters import (
    ENTRY_CHASE_BLOCKED,
    ENTRY_FLOW_DATA_UNAVAILABLE,
    ENTRY_FLOW_SELLING,
    ENTRY_GAP_NOT_HELD,
    ENTRY_GAP_OBSERVING,
    ENTRY_LEVERAGED_EXCLUDED,
    ENTRY_LOW_TRADING_VALUE,
    ENTRY_NO_FLOW_CONFIRM,
    ENTRY_OBSERVING,
    ENTRY_OK,
    ENTRY_THEME_NOT_LEADING,
    ENTRY_VALUE_STALE,
    RANK_WEIGHTS,
    EntryCandidate,
    EntryContext,
    evaluate_entry,
    leading_themes,
    order_passed,
    rank_score,
    value_percentiles,
)

KST = timezone(timedelta(hours=9))
CFG = EntryConfig()


def ctx_at(hh, mm, ss=0, **kw) -> EntryContext:
    base = dict(
        now_kst=datetime(2026, 12, 10, hh, mm, ss, tzinfo=KST),
        session_open=time(9, 0), session_close=time(15, 30), entry_open=time(9, 50),
        value_percentile={"005930": 1.0}, leading_themes=frozenset({"semiconductor"}),
        theme_leader_up={"semiconductor": True}, program_available="AVAILABLE",
        flow_status="AVAILABLE",
    )
    base.update(kw)
    return EntryContext(**base)


def cand(**kw) -> EntryCandidate:
    base = dict(
        symbol="005930", price=10_000, name="삼성전자", primary_theme="semiconductor",
        open_price=9_950, prev_close=9_900, low=9_900, vwap=9_950,
        trading_value=1_500_000_000, program_net_buy_qty=None, day_change_rate=None,
        snapshot_age_sec=0.0, avg_daily_value_20d=None,
    )
    base.update(kw)
    return EntryCandidate(**base)


def test_defaults_match_spec():
    assert CFG.entry_mode == "observe_then_enter"
    assert CFG.entry_open_time == "09:50"
    assert CFG.entry_min_trading_value_krw == 1_000_000_000
    assert CFG.entry_min_value_pace == 1.0
    assert CFG.entry_rank_max_age_sec == 600
    assert (CFG.entry_value_mode, CFG.entry_flow_mode, CFG.entry_gap_mode,
            CFG.entry_chase_mode, CFG.entry_theme_mode) == ("gate", "score", "gate", "gate", "score")
    assert CFG.entry_flow_min_ratio == 0.02 and CFG.entry_flow_require_data is False
    assert (CFG.entry_gap_threshold, CFG.entry_gap_observe_min, CFG.entry_gap_max_fill) == (0.02, 60, 0.5)
    assert (CFG.entry_max_vwap_extension, CFG.entry_max_day_change) == (0.03, 0.15)
    assert CFG.entry_theme_top_k == 3


def test_rank_weights_fixed():
    assert RANK_WEIGHTS == {"value": 0.40, "pace": 0.20, "flow": 0.25, "theme": 0.15}


# ── G0 ──
def test_g0_observing_before_0950_and_open_after():
    v = evaluate_entry(cand(), ctx_at(9, 49, 59), CFG)
    assert not v.passed and v.reason_code == ENTRY_OBSERVING
    assert evaluate_entry(cand(), ctx_at(9, 50, 0), CFG).passed


# ── G1 ──
def test_g1_absolute_pass_and_low_value_fail():
    assert evaluate_entry(cand(trading_value=1_500_000_000), ctx_at(10, 30), CFG).passed
    v = evaluate_entry(cand(trading_value=500_000_000), ctx_at(10, 30), CFG)
    assert v.reason_code == ENTRY_LOW_TRADING_VALUE
    assert v.detail["trading_value"] == 500_000_000


def test_g1_relative_pace():
    # 10:30 → 경과 90/390 = 0.2308. 5억 / (avg × 0.2308) = 1.4 → avg ≈ 15.47억
    ctx = ctx_at(10, 30)
    ratio = 90 / 390
    avg_fast = 500_000_000 / (1.4 * ratio)
    avg_slow = 500_000_000 / (0.6 * ratio)
    ok = evaluate_entry(cand(trading_value=500_000_000, avg_daily_value_20d=avg_fast), ctx, CFG)
    assert ok.passed and ok.gates["G1"]["detail"]["basis"] == "pace"
    slow = evaluate_entry(cand(trading_value=500_000_000, avg_daily_value_20d=avg_slow), ctx, CFG)
    assert slow.reason_code == ENTRY_LOW_TRADING_VALUE
    assert slow.detail["pace"] == pytest.approx(0.6, abs=1e-3)


def test_g1_elapsed_ratio_floor():
    # 09:50 → 50/390 = 0.128 < 0.15 → 하한 0.15
    assert ctx_at(9, 50).elapsed_ratio == pytest.approx(0.15)


def test_g1_stale_snapshot_only_that_symbol():
    stale = evaluate_entry(cand(snapshot_age_sec=660), ctx_at(10, 30), CFG)
    assert stale.reason_code == ENTRY_VALUE_STALE
    fresh = evaluate_entry(cand(symbol="000660", snapshot_age_sec=30), ctx_at(10, 30), CFG)
    assert fresh.passed


# ── G2 ──
def _flow_cand(prog_ratio=None, inst_ratio=None, **kw):
    tv = 2_000_000_000
    price = 10_000
    prog = None if prog_ratio is None else prog_ratio * tv / price
    inst = None if inst_ratio is None else inst_ratio * tv / price
    return cand(price=price, trading_value=tv, program_net_buy_qty=prog,
                institution_net_buy_qty=inst, **kw)


def test_g2_score_mode_unconfirmed_still_buys_but_ranks_lower():
    ctx = ctx_at(10, 30, value_percentile={"A": 0.5, "B": 0.5})
    a = evaluate_entry(_flow_cand(prog_ratio=0.05, symbol="A"), ctx, CFG)
    b = evaluate_entry(_flow_cand(prog_ratio=0.0, symbol="B"), ctx, CFG)
    assert a.passed and b.passed
    assert a.rank_score > b.rank_score
    assert [v.symbol for v in order_passed([b, a])] == ["A", "B"]


def test_g2_score_mode_both_selling_blocks():
    v = evaluate_entry(_flow_cand(prog_ratio=-0.03, inst_ratio=-0.025), ctx_at(10, 30), CFG)
    assert v.reason_code == ENTRY_FLOW_SELLING
    # 한쪽만 매도면 막지 않음
    assert evaluate_entry(_flow_cand(prog_ratio=-0.03, inst_ratio=0.0), ctx_at(10, 30), CFG).passed


@pytest.mark.parametrize("prog,inst,ok", [
    (0.01, None, False), (0.03, None, True), (None, 0.015, True), (0.01, 0.005, False),
])
def test_g2_gate_mode(prog, inst, ok):
    cfg = replace(CFG, entry_flow_mode="gate")
    v = evaluate_entry(_flow_cand(prog_ratio=prog, inst_ratio=inst), ctx_at(10, 30), cfg)
    assert v.passed is ok
    if not ok:
        assert v.reason_code == ENTRY_NO_FLOW_CONFIRM


@pytest.mark.parametrize("mode", ["score", "gate"])
def test_g2_no_flow_data_never_blocks_unless_required(mode):
    cfg = replace(CFG, entry_flow_mode=mode)
    ctx = ctx_at(10, 30, program_available="UNAVAILABLE", flow_status="UNAVAILABLE")
    v = evaluate_entry(cand(), ctx, cfg)
    assert v.passed
    assert ENTRY_FLOW_DATA_UNAVAILABLE in v.notes
    req = evaluate_entry(cand(), ctx, replace(cfg, entry_flow_require_data=True))
    assert not req.passed and req.reason_code == ENTRY_FLOW_DATA_UNAVAILABLE


def test_g2_program_unavailable_ignores_program_values():
    ctx = ctx_at(10, 30, program_available="UNAVAILABLE")
    v = evaluate_entry(_flow_cand(prog_ratio=0.05), ctx, replace(CFG, entry_flow_mode="gate"))
    assert v.passed and ENTRY_FLOW_DATA_UNAVAILABLE in v.notes


def test_g2_foreign_is_log_only():
    a = evaluate_entry(cand(foreign_net_buy_qty=10**7), ctx_at(10, 30), CFG)
    b = evaluate_entry(cand(foreign_net_buy_qty=-10**7), ctx_at(10, 30), CFG)
    assert a.rank_score == b.rank_score and a.passed and b.passed


# ── G3 ──
def _gap(open_=10_400, low=10_300, price=10_450, vwap=10_420):
    return cand(prev_close=10_000, open_price=open_, low=low, price=price, vwap=vwap)


def test_g3_gap_observing_until_60min():
    v = evaluate_entry(_gap(), ctx_at(9, 55), CFG)
    assert v.reason_code == ENTRY_GAP_OBSERVING


def test_g3_gap_filled_60pct_not_held():
    # 갭 +4% (10,000→10,400), 저가가 갭의 60% 메움 = 10,160 < 하한 10,200
    v = evaluate_entry(_gap(low=10_160), ctx_at(10, 5), CFG)
    assert v.reason_code == ENTRY_GAP_NOT_HELD
    assert "gap_filled" in v.detail["failed"]


def test_g3_gap_held_above_vwap_passes():
    assert evaluate_entry(_gap(low=10_250), ctx_at(10, 5), CFG).passed


@pytest.mark.parametrize("price,vwap,why", [(10_350, 10_300, "below_open"), (10_450, 10_500, "below_vwap")])
def test_g3_must_hold_open_and_vwap(price, vwap, why):
    v = evaluate_entry(_gap(low=10_250, price=price, vwap=vwap), ctx_at(10, 5), CFG)
    assert v.reason_code == ENTRY_GAP_NOT_HELD and why in v.detail["failed"]


# ── G4 ──
def test_g4_vwap_extension_4pct_blocked():
    v = evaluate_entry(cand(price=10_400, vwap=10_000, open_price=10_000, prev_close=10_000, low=9_990),
                       ctx_at(10, 30), CFG)
    assert v.reason_code == ENTRY_CHASE_BLOCKED and "vwap_extension" in v.detail["conditions"]


def test_g4_day_change_16pct_blocked():
    v = evaluate_entry(cand(price=11_600, vwap=11_500, prev_close=10_000, open_price=10_100,
                            low=10_050, day_change_rate=16.0), ctx_at(10, 30), CFG)
    assert v.reason_code == ENTRY_CHASE_BLOCKED and "day_change" in v.detail["conditions"]


def test_g4_near_limit_up_27pct_blocked():
    v = evaluate_entry(cand(price=12_700, vwap=12_650, prev_close=10_000, open_price=10_100,
                            low=10_050, day_change_rate=27.0),
                       ctx_at(10, 30), replace(CFG, entry_max_day_change=0.3))
    assert v.reason_code == ENTRY_CHASE_BLOCKED
    assert v.detail["conditions"] == ["near_limit_up"]


# ── G5 ──
def test_g5_score_bonus_and_gate():
    lead = ctx_at(10, 30)
    other = ctx_at(10, 30, leading_themes=frozenset({"bio"}))
    a = evaluate_entry(cand(), lead, CFG)
    b = evaluate_entry(cand(), other, CFG)
    assert a.passed and b.passed and a.rank_score > b.rank_score
    g = evaluate_entry(cand(), other, replace(CFG, entry_theme_mode="gate"))
    assert g.reason_code == ENTRY_THEME_NOT_LEADING


def test_leading_themes_and_leader():
    lead, up = leading_themes(
        values={"A": 10.0, "B": 5.0, "C": 3.0, "D": 1.0},
        primary_theme={"A": "t1", "B": "t1", "C": "t2", "D": "t3"},
        order_index={"A": 5, "B": 1, "C": 2, "D": 3},
        day_change={"A": 0.01, "B": -0.01, "C": 0.0, "D": 0.02}, top_k=2,
    )
    assert lead == frozenset({"t1", "t2"})
    assert up == {"t1": False, "t2": True, "t3": True}   # t1 대장주 = B(순서 1) 하락


# ── G6 ──
@pytest.mark.parametrize("name", ["KODEX 레버리지", "TIGER 인버스", "KODEX 200선물인버스2X", "곱버스 ETN"])
def test_g6_leveraged_excluded(name):
    v = evaluate_entry(cand(name=name), ctx_at(10, 30), CFG)
    assert v.reason_code == ENTRY_LEVERAGED_EXCLUDED


# ── rank ──
def test_value_percentiles():
    assert value_percentiles({"a": 3, "b": 2, "c": 1, "d": None}) == {"a": 1.0, "b": 0.5, "c": 0.0}
    # 동률은 같은 백분위
    assert value_percentiles({"a": 5, "b": 5, "c": 1}) == {"a": 1.0, "b": 1.0, "c": 0.0}


def test_rank_flow_weight_redistributed_without_data():
    ctx = ctx_at(10, 30, value_percentile={"005930": 1.0})
    score, parts = rank_score(cand(), ctx, CFG)
    # value 0.4, pace 0.2, theme 0.15 → /0.75 배분, value=1·theme=1·pace=0
    assert "flow" not in parts
    assert score == pytest.approx((0.40 + 0.15) / 0.75)


def test_all_pass_reason_ok():
    v = evaluate_entry(cand(), ctx_at(10, 30), CFG)
    assert v.passed and v.reason_code == ENTRY_OK
    assert v.to_dict()["is_live_authorization"] is False
