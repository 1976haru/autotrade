"""Single source of truth for KIS PAPER automatic-entry limits."""

from __future__ import annotations

from dataclasses import dataclass

PAPER_ORDER_LIMITS_POLICY_VERSION = "KIS_PAPER_V2.2"
PAPER_TOTAL_BUDGET_KRW = 10_000_000
PAPER_MAX_TOTAL_BUDGET_KRW = 50_000_000
PAPER_MAX_ORDER_KRW = 2_000_000
# 2026-12-09 (feat/max10-observe-then-enter): 동시진입 5→10, 일일 매수 횟수 상한 10→20.
#   *상한*만 올린다 — 기본값(동시 5 / 일일 10회)은 runtime_config / config 에서 그대로.
PAPER_MAX_POSITIONS = 10
PAPER_MAX_BUYS_PER_DAY = 20
PAPER_MAX_DAILY_BUY_KRW = 50_000_000
PAPER_MAX_BUYS_PER_TICK = 1
PAPER_COST_RESERVE_BPS = 100


def safe_market_buy_quantity(
    *, target_budget_krw: int, quote_price_krw: int,
    calculation_price_krw: int, no_credit_buy_quantity: int,
    no_credit_buy_amount_krw: int, orderable_cash_krw: int,
    cost_reserve_bps: int = PAPER_COST_RESERVE_BPS,
    remaining_total_budget_krw: int | None = None,
) -> int:
    """Conservatively size a market BUY using KIS's cash-only capacity fields.

    The KIS calculation price is not required to equal the quote. Use the
    higher unit price for budget reservation, and cap by KIS's no-credit qty.
    Missing/invalid values fail closed as zero quantity.
    """
    values = (
        target_budget_krw, quote_price_krw, calculation_price_krw,
        no_credit_buy_quantity, no_credit_buy_amount_krw, orderable_cash_krw,
        cost_reserve_bps,
    )
    if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
        return 0
    if min(quote_price_krw, calculation_price_krw) <= 0:
        return 0
    if min(target_budget_krw, no_credit_buy_quantity, no_credit_buy_amount_krw,
           orderable_cash_krw, cost_reserve_bps) < 0:
        return 0
    budget = min(target_budget_krw, no_credit_buy_amount_krw, orderable_cash_krw)
    if remaining_total_budget_krw is not None:
        if isinstance(remaining_total_budget_krw, bool) or not isinstance(remaining_total_budget_krw, int):
            return 0
        if remaining_total_budget_krw < 0:
            return 0
        budget = min(budget, remaining_total_budget_krw)
    conservative_unit_price = max(quote_price_krw, calculation_price_krw)
    denominator = conservative_unit_price * (10_000 + cost_reserve_bps)
    budget_quantity = (budget * 10_000) // denominator
    return min(no_credit_buy_quantity, budget_quantity)


@dataclass(frozen=True)
class KisPaperOrderLimits:
    policy_version: str
    total_budget_krw: int
    per_symbol_krw: int
    max_order_krw: int
    max_positions: int
    daily_buy_count: int
    daily_buy_krw: int
    buys_per_tick: int
    cost_reserve_bps: int


def resolve_kis_paper_order_limits(settings) -> KisPaperOrderLimits:
    """Resolve overrides while retaining immutable PAPER hard ceilings.

    Generic RISK_* settings are deliberately not read or changed here; those
    continue to govern the non-PAPER risk path.
    """
    from app.core.runtime_config import (
        effective_daily_buy_count,
        effective_daily_buy_limit,
        effective_max_concurrent_positions,
        effective_per_stock_budget,
        effective_total_paper_budget,
    )

    configured_order_cap = int(
        getattr(settings, "kis_paper_auto_max_order_notional", PAPER_MAX_ORDER_KRW)
        or PAPER_MAX_ORDER_KRW
    )
    per_symbol = min(
        max(0, int(effective_per_stock_budget())),
        PAPER_MAX_ORDER_KRW,
        max(0, configured_order_cap),
    )
    positions = min(
        max(1, int(effective_max_concurrent_positions())), PAPER_MAX_POSITIONS,
    )
    daily = min(
        max(0, int(effective_daily_buy_limit())), PAPER_MAX_DAILY_BUY_KRW,
    )
    count = min(
        max(0, int(effective_daily_buy_count(settings))),
        PAPER_MAX_BUYS_PER_DAY,
    )
    buys_per_tick = min(
        max(1, int(getattr(settings, "kis_paper_max_new_positions_per_tick", 1) or 1)),
        PAPER_MAX_BUYS_PER_TICK,
    )
    return KisPaperOrderLimits(
        policy_version=PAPER_ORDER_LIMITS_POLICY_VERSION,
        total_budget_krw=min(PAPER_MAX_TOTAL_BUDGET_KRW, effective_total_paper_budget()),
        per_symbol_krw=per_symbol,
        max_order_krw=min(PAPER_MAX_ORDER_KRW, max(0, configured_order_cap), per_symbol),
        max_positions=positions,
        daily_buy_count=count,
        daily_buy_krw=daily,
        buys_per_tick=buys_per_tick,
        cost_reserve_bps=PAPER_COST_RESERVE_BPS,
    )


def required_total_budget_krw(
    *, positions: int, per_symbol_krw: int,
    cost_reserve_bps: int = PAPER_COST_RESERVE_BPS,
) -> int:
    """`positions` 종목을 모두 채우는 데 필요한 최소 총 투자금(비용 예비 포함)."""
    positions = max(0, int(positions))
    per_symbol_krw = max(0, int(per_symbol_krw))
    return (positions * per_symbol_krw * (10_000 + int(cost_reserve_bps)) + 9_999) // 10_000


def fillable_positions(
    *, total_budget_krw: int, per_symbol_krw: int,
    cost_reserve_bps: int = PAPER_COST_RESERVE_BPS,
) -> int:
    """총 투자금으로 실제로 채울 수 있는 최대 종목 수(종목당 금액 + 비용 예비 기준)."""
    unit = max(0, int(per_symbol_krw)) * (10_000 + int(cost_reserve_bps))
    if unit <= 0:
        return 0
    return max(0, int(total_budget_krw)) * 10_000 // unit


def budget_position_warning(
    *, total_budget_krw: int, per_symbol_krw: int, max_positions: int,
    cost_reserve_bps: int = PAPER_COST_RESERVE_BPS,
) -> dict | None:
    """총 투자금이 설정한 종목 수를 다 채우지 못하면 경고(advisory). 충분하면 None.

    기본값(총 1,000만 / 종목당 100만 / 예비 1%)이면 10종목 설정 시 9종목까지만 찬다.
    값은 바꾸지 않고 안내만 한다.
    """
    need = required_total_budget_krw(
        positions=max_positions, per_symbol_krw=per_symbol_krw,
        cost_reserve_bps=cost_reserve_bps,
    )
    if int(total_budget_krw) >= need:
        return None
    can = min(int(max_positions), fillable_positions(
        total_budget_krw=total_budget_krw, per_symbol_krw=per_symbol_krw,
        cost_reserve_bps=cost_reserve_bps,
    ))
    return {
        "code": "PAPER_BUDGET_BELOW_MAX_POSITIONS",
        "required_total_budget_krw": need,
        "total_budget_krw": int(total_budget_krw),
        "max_positions": int(max_positions),
        "fillable_positions": can,
        "message": (
            f"{int(max_positions)}종목을 모두 채우려면 총 투자금이 최소 {need:,}원 필요해요"
            f"(현재 {int(total_budget_krw):,}원 → 최대 {can}종목)."
        ),
    }
