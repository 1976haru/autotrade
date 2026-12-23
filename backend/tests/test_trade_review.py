"""매매 복기 — 비용 반영, 표본 정직성, 자동 적용 없음."""
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.db.models import AgentDecisionLog, OrderAuditLog
from app.performance.trade_review import compute_trade_review

START, END = date(2026, 1, 1), date(2026, 12, 31)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


def trade(db, i, buy, sell, *, utc_hour=1, exit_code=None, strategy="ORB"):
    t0 = datetime(2026, 12, 1, utc_hour, 0) + timedelta(minutes=i % 50)
    for side, px, t in (("BUY", buy, t0), ("SELL", sell, t0 + timedelta(minutes=5))):
        row = OrderAuditLog(created_at=t, mode="PAPER", symbol=f"{i:06d}", side=side, quantity=10,
                            order_type="MARKET", latest_price=px, decision="APPROVED", reasons=[],
                            executed=True, filled_quantity=10, avg_fill_price=px,
                            strategy=strategy if side == "SELL" else "ORB")
        db.add(row)
        db.flush()
    if exit_code:
        db.add(AgentDecisionLog(agent_name="x", symbol=f"{i:06d}", mode="PAPER", decision="SELL",
                                confidence=0, reasons=[],
                                meta={"audit_id": row.id, "sell_reason_code": exit_code}))
    db.commit()


def review(db):
    return compute_trade_review(db, start=START, end=END)


def test_no_trades_is_no_data(db):
    out = review(db)
    assert out["no_data"] is True and "net_pnl_krw" not in out


def test_costs_grouping_and_metrics(db):
    trade(db, 1, 10_000, 10_300, exit_code="TAKE_PROFIT")
    trade(db, 2, 10_000, 9_850, exit_code="STOP_LOSS", utc_hour=4)
    trade(db, 3, 10_000, 9_990, strategy="EOD_FLATTEN", utc_hour=4)
    trade(db, 4, 10_000, 10_000)
    out = review(db)
    assert out["net_pnl_krw"] == out["gross_pnl_krw"] - out["cost_krw"]
    assert out["max_losing_streak"] == 3          # 본전 매도도 비용 때문에 손실
    assert {g["label"]: g["count"] for g in out["by_exit"]} == {
        "익절": 1, "손절": 1, "장마감 청산": 1, "기록 없음": 1}
    assert {g["label"]: g["count"] for g in out["by_hour"]} == {"10시대": 2, "13시 이후": 2}
    assert out["verdict"] == "TOO_FEW" and "일러요" in out["suggestions"][0]
    assert out["auto_apply"] is False and out["is_live_authorization"] is False


def test_noise_is_not_reported_as_profit_or_loss(db):
    for i in range(40):
        trade(db, i, 10_000, 10_233 if i % 2 else 9_833)
    out = review(db)
    assert out["verdict"] == "UNCLEAR"
    assert all(g["verdict"] == "UNCLEAR" for g in out["by_hour"])


def test_consistent_losing_hour_is_suggested_but_not_applied(db):
    for i in range(40):
        trade(db, i, 10_000, 9_900 + i % 3 * 10, utc_hour=4, exit_code="STOP_LOSS")
    out = review(db)
    assert out["verdict"] == "LOSS"
    assert any("13시 이후" in s for s in out["suggestions"])
    assert any("실전 전환은 하지 마세요" in s for s in out["suggestions"])


def test_api_route_is_read_only(client):
    r = client.get("/api/performance/review?period=all")
    assert r.status_code == 200 and r.json()["auto_apply"] is False
