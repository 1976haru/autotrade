"""evaluate_gap — observe 모드(minutes_since_open 주입)에서 개장 60분 전 갭상승 BUY → HOLD."""
from __future__ import annotations

from app.agents.agent_council import CouncilAction, StrategyMarketInput, evaluate_gap


def _mi(**kw):
    base = dict(symbol="X", current_price=10_450, prev_close=10_000, open_price=10_400)
    base.update(kw)
    return StrategyMarketInput(**base)


def test_legacy_default_unchanged_buy():
    v = evaluate_gap(_mi())
    assert v.signal == CouncilAction.BUY
    assert v.reason_code == ""


def test_observe_30min_gap_up_is_hold():
    v = evaluate_gap(_mi(minutes_since_open=30))
    assert v.signal == CouncilAction.HOLD
    assert v.reason_code == "GAP_OBSERVING"


def test_observe_after_60min_buy_again():
    assert evaluate_gap(_mi(minutes_since_open=60)).signal == CouncilAction.BUY


def test_custom_observe_minutes():
    assert evaluate_gap(_mi(minutes_since_open=45, gap_observe_minutes=40)).signal == CouncilAction.BUY


def test_gap_down_sell_unchanged_in_observe():
    v = evaluate_gap(_mi(open_price=9_700, current_price=9_650, minutes_since_open=5))
    assert v.signal == CouncilAction.SELL


def test_identical_to_legacy_when_none():
    for kw in ({}, {"open_price": 10_100}, {"current_price": 10_300}):
        a = evaluate_gap(_mi(**kw))
        b = evaluate_gap(_mi(minutes_since_open=None, **kw))
        assert a == b
