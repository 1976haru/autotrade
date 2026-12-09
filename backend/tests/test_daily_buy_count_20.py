"""일일 매수 횟수 상한 10→20 (거래 활발도). 기본값은 10 그대로.

동시 10종목 + 하루 10회면 아침에 10종목을 채운 뒤 청산된 자리를 다시 채울 수 없다.
하드 상한(PAPER_MAX_BUYS_PER_DAY)을 20 으로 올리고, 런타임 오버라이드(1~20)로 조정.
"""
from __future__ import annotations

import pytest

from app.core import runtime_config as rc
from app.core.config import get_settings
from app.kis_paper.auto_permission import (
    KisPaperPermReason,
    evaluate_kis_paper_order_permission,
)
from app.kis_paper.order_limits import (
    PAPER_MAX_BUYS_PER_DAY,
    PAPER_MAX_BUYS_PER_TICK,
    resolve_kis_paper_order_limits,
)
from tests.test_kis_paper_auto_trading_pipeline import _perm_input


@pytest.fixture(autouse=True)
def _clean():
    rc.reset_runtime_overrides_for_tests()
    yield
    rc.reset_runtime_overrides_for_tests()


def test_hard_caps():
    assert PAPER_MAX_BUYS_PER_DAY == 20
    assert PAPER_MAX_BUYS_PER_TICK == 1       # 변경 금지


def test_default_stays_ten():
    assert resolve_kis_paper_order_limits(get_settings()).daily_buy_count == 10
    assert rc.get_runtime_config()["daily_buy_count"] == {
        "value": 10, "source": "env", "min": 1, "max": 20,
    }


def test_override_20_applies():
    rc.set_runtime_overrides(daily_buy_count=20)
    assert resolve_kis_paper_order_limits(get_settings()).daily_buy_count == 20


@pytest.mark.parametrize("bad", [0, 21, -3])
def test_override_out_of_range_rejected(bad):
    with pytest.raises(rc.RuntimeConfigValidationError):
        rc.set_runtime_overrides(daily_buy_count=bad)


def test_api_put_21_is_400(client):
    r = client.put("/api/runtime-config", json={"daily_buy_count": 21})
    assert r.status_code == 400
    assert "일일 매수 횟수" in r.json()["detail"]


def test_api_put_20_is_saved(client):
    r = client.put("/api/runtime-config", json={"daily_buy_count": 20})
    assert r.status_code == 200
    assert r.json()["daily_buy_count"]["value"] == 20
    assert r.json()["paper_entry_limits"]["daily_buy_count"] == 20


def test_twentieth_buy_allowed_twenty_first_blocked():
    rc.set_runtime_overrides(daily_buy_count=20)
    cap = resolve_kis_paper_order_limits(get_settings()).daily_buy_count
    # 19건 체결 후 20번째 BUY → 허용
    ok = evaluate_kis_paper_order_permission(
        _perm_input(daily_order_count=19, max_orders_per_day=cap))
    assert ok.allowed
    # 20건 체결 후 21번째 BUY → 차단
    blocked = evaluate_kis_paper_order_permission(
        _perm_input(daily_order_count=20, max_orders_per_day=cap))
    assert not blocked.allowed
    assert blocked.reason_code == KisPaperPermReason.KIS_PAPER_ORDER_LIMIT_EXCEEDED.value


def test_sell_never_limited_by_daily_count():
    blocked_count = evaluate_kis_paper_order_permission(_perm_input(
        side="SELL", daily_order_count=99, max_orders_per_day=20, has_exit_plan=True))
    assert blocked_count.reason_code != KisPaperPermReason.KIS_PAPER_ORDER_LIMIT_EXCEEDED.value


def test_approval_record_freezes_count_at_approval_time():
    """승인 레코드는 승인 시점 daily_buy_count 를 고정 — authorize_order 는 레코드 값을 쓴다."""
    from pathlib import Path

    import app.kis_paper.one_click_session as ocs
    # conftest 가 authorize_order 를 fake 로 바꾸므로 모듈 소스 파일을 직접 읽는다.
    src = Path(ocs.__file__).read_text(encoding="utf-8")
    assert 'int(limits.get("daily_buy_count", 0) or 0)' in src
    assert '"daily_buy_count": limits.daily_buy_count' in src
