"""Read-only cash dividends. Keep calendar discovery separate from filing verification."""

import asyncio
import datetime as dt
import html
import re
import time

import httpx
from fastapi import HTTPException

BASE = "https://plainratio.com/dividends/calendar"
DART = "https://dart.fss.or.kr"
DAY = dt.timedelta(days=1)
# 2027 KASA annual calendar plus KRX year end. No speculative dates for later years.
HOLIDAYS = {
    "20261225",
    "20261231",
    "20270101",
    "20270208",
    "20270209",
    "20270301",
    "20270503",
    "20270505",
    "20270513",
    "20270719",
    "20270816",
    "20270914",
    "20270915",
    "20270916",
    "20271004",
    "20271011",
    "20271227",
    "20271231",
}
FIRST = dt.date(2026, 12, 1)
LAST = dt.date(2027, 12, 31)
_lock = asyncio.Lock()
_cache = None


def session(d):
    return d.weekday() < 5 and d.strftime("%Y%m%d") not in HOLIDAYS


def dates(record):
    """Last settlement on or before record, ex, and cum date in reverse order."""
    d = record
    days = []
    while len(days) < 3:
        if session(d):
            days.append(d)
        d -= DAY
    return days[2], days[1]


def visible(s):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s)).split())


def parse_page(source, month, page):
    s = source.split("</main>")[0]
    if (
        f'name="month" value="{month}"' not in s
        or 'name="kind" value="record"' not in s
        or "금융감독원 DART" not in s
    ):
        raise ValueError
    rows = []
    parts = s.split('data-event-kind="record"')[1:]
    for part in parts:
        block = part.split("</li>", 1)[0]
        date = re.search(r'dateTime="([0-9-]{10})"', block)
        company = re.search(
            r'href="/stocks/(\d{6})#dividend-schedule"><span>([^<]+)</span>', block
        )
        filing = re.search(
            r'https://dart\.fss\.or\.kr/dsaf001/main\.do\?rcpNo=([0-9]{14})"', block
        )
        amount = re.search(r">([0-9,.]+)원<small>보통주 1주", block)
        if not (date and company and filing and amount and date[1][:7] == month):
            continue
        name = visible(company[2])
        cash = float(amount[1].replace(",", ""))
        if not re.fullmatch(r"[\w .&()+·-]{1,40}", name) or not 0 < cash <= 10000000:
            continue
        rows.append(
            {
                "record": date[1],
                "name": name,
                "code": company[1],
                "filing": filing[1],
                "cash": cash,
            }
        )
    if not parts and "표시할 수 있는 공시 일정이 없습니다" not in s:
        raise ValueError
    more = f"page={page + 1}#calendar-results" in s
    return rows, more, len(parts) - len(rows)


async def read(client, url):
    r = await client.get(url)
    r.raise_for_status()
    if len(r.content) > 2500000:
        raise ValueError
    try:
        return r.content.decode("utf-8")
    except UnicodeDecodeError:
        return r.content.decode("cp949")


async def month_rows(client, month):
    url = f"{BASE}?month={month}&kind=record"
    found = []
    skipped = 0
    for page in range(1, 26):
        try:
            source = await read(client, url + (f"&page={page}" if page > 1 else ""))
            rows, more, count = parse_page(source, month, page)
        except (httpx.HTTPError, ValueError):
            if not found:
                raise
            break
        found.extend(rows)
        skipped += count
        if not more:
            return found, bool(skipped)
    return found, True


def details(source, x):
    s = re.sub(r"\s", "", visible(source))
    period = re.search(r"배당구분(분기|중간|반기|결산|기말)배당", s)
    record = re.search(r"배당기준일(\d{4}-\d\d-\d\d)", s)
    payment = re.search(r"배당금지급예정일자?(\d{4}-\d\d-\d\d)", s)
    # Keep cell boundaries so the next numbered heading cannot become part of the amount.
    cells = visible(source).replace(",", "")
    amount = re.search(r"1주당\s*배당금\s*\(원\)\s*보통주(?:식)?\s*([0-9.]+)", cells)
    if (record and record[1] != x["record"]) or (
        amount and float(amount[1]) != x["cash"]
    ):
        return {"conflict": True}
    if not record or not amount or not period or "배당종류현금배당" not in s:
        return {}
    return {
        "term": period[1] + "배당",
        "payment": payment[1] if payment else None,
        "differential": "차등배당여부해당" in s,
    }


async def enrich(client, x, limit):
    async with limit:
        try:
            rid = x["filing"]
            page = await read(client, f"{DART}/dsaf001/main.do?rcpNo={rid}")
            m = re.search(
                r'viewDoc\("' + rid + r'",\s*"(\d+)",\s*"0",\s*"0",\s*"0",\s*"HTML"',
                page,
            )
            if m:
                doc = await read(
                    client,
                    f"{DART}/report/viewer.do?rcpNo={rid}&dcmNo={m[1]}"
                    "&eleId=0&offset=0&length=0&dtd=HTML",
                )
                x.update(details(doc, x))
        except (httpx.HTTPError, ValueError):
            pass


def shortlist(raw, today, preferred):
    unique = {}
    for event in raw:
        record = dt.date.fromisoformat(event["record"])
        if not today <= record <= LAST:
            continue
        buy, ex = dates(record)
        if buy <= today:
            continue
        days = sum(session(today + DAY * n) for n in range(1, (buy - today).days + 1))
        if days > 10:
            continue
        key = event["code"], event["record"]
        if key not in unique or event["filing"] > unique[key]["filing"]:
            unique[key] = dict(
                event,
                buy=buy.isoformat(),
                ex=ex.isoformat(),
                days=days,
                tracked=event["code"] in preferred,
            )
    return sorted(
        unique.values(), key=lambda x: (not x["tracked"], x["days"], x["code"])
    )


async def collect(client, today, preferred):
    # Include non-trading record dates after the twelfth session.
    end = today
    remaining = 13
    while remaining and end < LAST:
        end += DAY
        remaining -= int(session(end))
    months = sorted(
        {
            today.strftime("%Y-%m"),
            end.strftime("%Y-%m"),
            (today.replace(day=1) + 32 * DAY).strftime("%Y-%m"),
        }
    )
    months = [m for m in months if m <= end.strftime("%Y-%m")]
    results = await asyncio.gather(
        *(month_rows(client, m) for m in months), return_exceptions=True
    )
    ok = [r for r in results if isinstance(r, tuple)]
    if not ok:
        raise ValueError
    partial = len(ok) < len(months) or any(r[1] for r in ok)
    rows = shortlist([x for group, _ in ok for x in group], today, preferred)
    limit = asyncio.Semaphore(3)
    tasks = [asyncio.create_task(enrich(client, x, limit)) for x in rows[:20]]
    if tasks:
        try:
            await asyncio.wait(tasks, timeout=17)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    return {
        "day": today.strftime("%Y%m%d"),
        "trading": session(today),
        "partial": partial,
        "rows": [x for x in rows if not x.get("conflict")],
        "conflicts": sum(bool(x.get("conflict")) for x in rows),
        "months": months,
    }


async def calendar(today, preferred):
    global _cache
    if not FIRST <= today <= LAST:
        raise HTTPException(409, "배당 거래일 달력 업데이트가 필요합니다.")
    async with _lock:
        if _cache and _cache[0] == today and time.monotonic() - _cache[1] < 300:
            return _cache[2]
        try:
            async with httpx.AsyncClient(
                timeout=6, follow_redirects=False, trust_env=False
            ) as client:
                result = await asyncio.wait_for(
                    collect(client, today, preferred), timeout=40
                )
        except (TimeoutError, httpx.HTTPError, ValueError):
            raise HTTPException(
                502, "배당 공시 조회 실패 · 자료 형식 또는 연결을 확인하세요."
            ) from None
        _cache = today, time.monotonic(), result
        return result
