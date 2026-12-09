"""순위 컷 없음 — 거래대금 순위는 우선순위에만 쓰고 통과/탈락은 최소 기준으로만."""
from __future__ import annotations

from dataclasses import replace

from app.kis_paper.entry_config import EntryConfig
from app.kis_paper.entry_filters import (
    ENTRY_LOW_TRADING_VALUE,
    evaluate_entry,
    order_passed,
    value_percentiles,
)
from tests.test_entry_filters import cand, ctx_at

CFG = EntryConfig()


def test_rank_50_of_100_with_1_5bn_passes():
    values = {f"S{i:03d}": 100_000_000_000 - i * 900_000_000 for i in range(100)}
    values["S049"] = 1_500_000_000          # 50위 근처 값으로 덮어써도 순위만 바뀐다
    pct = value_percentiles(values)
    ctx = ctx_at(10, 30, value_percentile=pct, leading_themes=frozenset())
    v = evaluate_entry(cand(symbol="S049", trading_value=1_500_000_000, primary_theme=""), ctx, CFG)
    assert v.passed, v.reason_code
    assert pct["S049"] < 0.6


def test_last_ranked_symbol_still_passes_if_above_minimum():
    values = {"TOP": 900e9, "LOW": 1.2e9}
    ctx = ctx_at(10, 30, value_percentile=value_percentiles(values))
    v = evaluate_entry(cand(symbol="LOW", trading_value=1.2e9), ctx, CFG)
    assert v.passed and v.detail["rank_parts"]["value"] == 0.0


def test_low_score_candidates_are_kept_in_order_not_dropped():
    ctx = ctx_at(10, 30, value_percentile={f"S{i}": i / 9 for i in range(10)})
    vs = [evaluate_entry(cand(symbol=f"S{i}", trading_value=2e9), ctx, CFG) for i in range(10)]
    ordered = order_passed(vs)
    assert len(ordered) == 10
    assert [v.symbol for v in ordered] == [f"S{i}" for i in range(9, -1, -1)]


def test_relative_basis_500m_pace_1_4_pass_0_6_fail():
    ctx = ctx_at(10, 30)
    r = ctx.elapsed_ratio
    assert evaluate_entry(cand(trading_value=5e8, avg_daily_value_20d=5e8 / (1.4 * r)), ctx, CFG).passed
    v = evaluate_entry(cand(trading_value=5e8, avg_daily_value_20d=5e8 / (0.6 * r)), ctx, CFG)
    assert v.reason_code == ENTRY_LOW_TRADING_VALUE


def test_value_score_mode_never_blocks():
    v = evaluate_entry(cand(trading_value=1e6), ctx_at(10, 30), replace(CFG, entry_value_mode="score"))
    assert v.passed
