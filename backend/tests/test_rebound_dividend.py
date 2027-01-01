import asyncio
from datetime import date

import pytest
from app.api import rebound_dividend as d
from app.api import rebound_mail as mail


def test_record_is_not_buy_date():
    assert d.dates(date(2026, 12, 31)) == (date(2026, 12, 28), date(2026, 12, 29))
    assert d.dates(date(2027, 2, 28)) == (date(2027, 2, 24), date(2027, 2, 25))
    assert d.dates(date(2027, 3, 2)) == (date(2027, 2, 25), date(2027, 2, 26))
    assert not d.session(date(2027, 7, 19))
    assert not d.session(date(2027, 1, 1))


def test_edges_and_correction():
    item = {"code": "123456", "record": "2026-12-31", "filing": "20261201000000"}

    def rows(day):
        return d.shortlist(
            [item, dict(item, filing="20261202000000")], date(2026, 12, day), set()
        )

    assert not rows(10)
    assert rows(11)[0]["days"] == 10
    assert len(rows(24)) == 1 and rows(24)[0]["filing"] == "20261202000000"
    assert rows(24)[0]["days"] == 1
    assert not rows(28)


def test_page_and_filing():
    src = (
        '<input name="month" value="2027-02"><input name="kind" value="record">'
        '금융감독원 DART<li data-event-kind="record"><time dateTime="2027-02-28">'
        '<a href="/stocks/123456#dividend-schedule"><span>가상회사</span></a>'
        '<a href="https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20270101000000">'
        "<p>1,000원<small>보통주 1주</small></p></li>page=2#calendar-results"
    )
    rows, more, skipped = d.parse_page(src, "2027-02", 1)
    assert more and not skipped and len(rows) == 1
    with pytest.raises(ValueError):
        d.parse_page(src, "2027-03", 1)
    with pytest.raises(ValueError):
        d.parse_page("timeout", "2027-02", 1)
    body = (
        "배당구분 분기배당 배당종류 현금배당 1주당 배당금(원) 보통주식 1,000 종류주식 - "
        "차등배당 여부 미해당 배당기준일 2027-02-28 배당금 지급 예정일자 2027-03-18"
    )
    row = d.details(body, rows[0])
    assert row["term"] == "분기배당" and row["payment"] == "2027-03-18"
    assert d.details(body.replace("분기", "중간"), rows[0])["term"] == "중간배당"
    assert d.details(body.replace("미해당", "해당"), rows[0])["differential"]
    assert d.details(body.replace("1,000", "2,000"), rows[0])["conflict"]
    assert d.details(body.replace("02-28", "02-27"), rows[0])["conflict"]
    assert not d.details("알 수 없음", rows[0])


def test_calendar_rollover(monkeypatch):
    async def fake(client, month):
        if month == "2027-02":
            return [
                {"code": "123456", "record": "2027-02-11", "filing": "20270101000000"}
            ], False
        raise ValueError

    async def skip(*args):
        return None

    monkeypatch.setattr(d, "month_rows", fake)
    monkeypatch.setattr(d, "enrich", skip)
    data = asyncio.run(d.collect(None, date(2027, 1, 29), set()))
    assert data["partial"] and data["rows"][0]["buy"] == "2027-02-05"
    with pytest.raises(d.HTTPException):
        asyncio.run(d.calendar(date(2028, 1, 1), set()))


def test_dividend_route(monkeypatch):
    async def fake(day, preferred):
        return {"day": day, "total": len(preferred)}

    monkeypatch.setattr(d, "calendar", fake)
    assert asyncio.run(mail.dividends())["total"] == 75
    messages = []
    monkeypatch.setattr(mail, "_read", lambda: ("self@naver.com", "fake"))
    monkeypatch.setattr(mail, "_send", lambda *args: messages.append(args))
    day = mail.dt.datetime.now(mail._tz).strftime("%Y%m%d")
    assert mail.send(mail.Report(day=day, mode="배당 일정", text="test"))["sent"]
    assert messages == [("self@naver.com", "fake", day + " 배당 일정", "test")]
