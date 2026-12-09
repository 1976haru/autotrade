"""각 게이트 off → 해당 사유 코드가 발생하지 않음 (파라미터화)."""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.kis_paper.entry_config import EntryConfig, validate_entry_settings, EntryConfigValidationError
from app.kis_paper.entry_filters import (
    ENTRY_CHASE_BLOCKED,
    ENTRY_FLOW_DATA_UNAVAILABLE,
    ENTRY_FLOW_SELLING,
    ENTRY_GAP_OBSERVING,
    ENTRY_LEVERAGED_EXCLUDED,
    ENTRY_LOW_TRADING_VALUE,
    ENTRY_NO_FLOW_CONFIRM,
    ENTRY_THEME_NOT_LEADING,
    evaluate_entry,
)
from tests.test_entry_filters import _flow_cand, ctx_at, cand

CFG = EntryConfig()

CASES = [
    # (mode key, failing setup, gate cfg override, blocked code)
    ("entry_value_mode", lambda: cand(trading_value=1e6), {}, ENTRY_LOW_TRADING_VALUE),
    ("entry_flow_mode", lambda: _flow_cand(prog_ratio=-0.05, inst_ratio=-0.05), {}, ENTRY_FLOW_SELLING),
    ("entry_flow_mode", lambda: _flow_cand(prog_ratio=0.001), {"entry_flow_mode": "gate"}, ENTRY_NO_FLOW_CONFIRM),
    ("entry_gap_mode", lambda: cand(prev_close=10_000, open_price=10_400, low=10_300, price=10_450, vwap=10_420),
     {}, ENTRY_GAP_OBSERVING),
    ("entry_chase_mode", lambda: cand(price=10_400, vwap=10_000, open_price=10_000, prev_close=10_000, low=9_990),
     {}, ENTRY_CHASE_BLOCKED),
    ("entry_theme_mode", lambda: cand(primary_theme="bio"), {"entry_theme_mode": "gate"}, ENTRY_THEME_NOT_LEADING),
    ("entry_leveraged_mode", lambda: cand(name="KODEX 레버리지"), {}, ENTRY_LEVERAGED_EXCLUDED),
]


@pytest.mark.parametrize("key,mk,override,code", CASES)
def test_gate_on_blocks_and_off_never_emits_code(key, mk, override, code):
    ctx = ctx_at(9, 55)   # 갭 관찰 구간 포함
    on = evaluate_entry(mk(), ctx, replace(CFG, **override))
    assert on.reason_code == code
    off = evaluate_entry(mk(), ctx, replace(CFG, **{**override, key: "off"}))
    codes = {g.get("reason_code") for g in off.gates.values()}
    assert code not in codes
    assert off.reason_code != code


def test_flow_off_suppresses_data_unavailable_note():
    ctx = ctx_at(10, 30, program_available="UNAVAILABLE")
    off = evaluate_entry(cand(), ctx, replace(CFG, entry_flow_mode="off"))
    assert ENTRY_FLOW_DATA_UNAVAILABLE not in off.notes


@pytest.mark.parametrize("bad", [
    {"entry_mode": "aggressive"}, {"entry_open_time": "09:40"}, {"entry_gap_mode": "score"},
    {"entry_min_trading_value_krw": -1}, {"entry_flow_require_data": "yes"}, {"unknown_key": 1},
])
def test_invalid_settings_rejected(bad):
    with pytest.raises(EntryConfigValidationError):
        validate_entry_settings(bad)


def test_valid_partial_settings():
    assert validate_entry_settings({"entry_open_time": "09:30", "entry_flow_mode": "GATE"}) == {
        "entry_open_time": "09:30", "entry_flow_mode": "gate"}
