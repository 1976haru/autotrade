import asyncio
import datetime as dt

import pytest
from fastapi import HTTPException, Response

from app.api import routes_rebound as rb


def test_closed_universe():
    assert len(rb.CODES) == 75
    with pytest.raises(HTTPException) as err:
        asyncio.run(rb.data(rb.Selection(kind="charts", codes=["../secret"]), Response()))
    assert err.value.status_code == 422


def test_only_daily_and_financial_fields_are_returned():
    class Fake:
        def raise_for_status(self):
            pass

        async def get(self, url):
            self.url = url
            return self

        def json(self):
            if "integration" in self.url:
                return {"itemCode": "005930", "totalInfos": [{"code": "eps"}, {"code": "ignored"}]}
            return [{"closePrice": 200, "ignored": "none"}]

    day = dt.date(2026, 1, 2)
    fake = Fake()
    chart = asyncio.run(rb._read(fake, ("charts", "005930"), day))
    assert chart[0]["closePrice"] == 200 and "ignored" not in chart[0]
    assert "endDateTime=20260102" in fake.url
    data = asyncio.run(rb._read(fake, ("quality", "005930"), day))
    assert data["totalInfos"] == [{"code": "eps"}]
    assert asyncio.run(rb._read(fake, ("quality", "000660"), day)) is None


def test_no_stale_fallback(monkeypatch):
    async def empty(kind, codes):
        return {}

    monkeypatch.setattr(rb, "_batch", empty)
    with pytest.raises(HTTPException) as err:
        asyncio.run(rb.market(Response()))
    assert err.value.status_code == 502
