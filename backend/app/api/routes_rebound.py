"""Manual read-only KOSPI snapshots. No account, broker, or order dependencies."""
import asyncio
import datetime as dt
import time
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

router = APIRouter(prefix="/rebound", tags=["rebound"])
KST = dt.timezone(dt.timedelta(hours=9))
CODES = frozenset("005930 000660 042700 009150 066570 011070 005380 000270 012330 161390 105560 055550 086790 316140 024110 323410 032830 000810 005830 138040 006800 005940 071050 016360 039490 017670 030200 032640 018260 307950 064400 035420 035720 033780 003230 090430 021240 207940 068270 000100 128940 028260 034730 003550 267250 078930 006260 005490 047050 051910 096770 010950 015760 011200 003490 086280 010120 267260 298040 028050 000720 009540 329180 010140 042660 443060 373220 006400 034020 064350 012450 047810 079550 259960 352820".split())
MARKET = "https://m.stock.naver.com/api/stocks/marketValue/KOSPI?page=1&pageSize=100"
QUOTE = ("stockType stockEndType itemCode stockName closePrice fluctuationsRatio localTradedAt "
         "marketValue marketStatus tradeStopType tradableStatus").split()
BAR = "localDate closePrice openPrice highPrice lowPrice accumulatedTradingVolume".split()
_cache = {}
_lock = asyncio.Lock()


class Selection(BaseModel):
    kind: Literal["charts", "quality"]
    codes: list[str] = Field(min_length=1, max_length=75)


async def _read(client, key, day):
    kind, code = key
    if kind == "market":
        url = MARKET
    elif kind == "charts":
        start = day - dt.timedelta(days=140)
        url = (f"https://api.stock.naver.com/chart/domestic/item/{code}/day"
               f"?startDateTime={start:%Y%m%d}&endDateTime={day:%Y%m%d}")
    else:
        url = f"https://m.stock.naver.com/api/stock/{code}/integration"
    try:
        response = await client.get(url)
        response.raise_for_status()
        raw = response.json()
        if kind == "market":
            return {"stocks": [{k: x.get(k) for k in QUOTE} for x in raw["stocks"][:100]]}
        if kind == "charts":
            return [{k: x.get(k) for k in BAR} for x in raw[-140:]]
        if raw["itemCode"] != code:
            return None
        return {"itemCode": code, "iconInfos": raw.get("iconInfos"),
                "totalInfos": [r for r in raw["totalInfos"] if r.get("code") in ("eps", "per")]}
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
        return None


async def _batch(kind, codes):
    async with _lock:
        day = dt.datetime.now(KST).date()
        out, todo = {}, []
        for code in codes:
            key = (kind, code)
            entry = _cache.get(key)
            if entry and entry[0] == day and time.monotonic() - entry[1] < 40:
                out[code] = entry[2]
            else:
                todo.append(key)
        if todo:
            async with httpx.AsyncClient(timeout=6, follow_redirects=False) as client:
                for i in range(0, len(todo), 5):
                    if i:
                        await asyncio.sleep(0.4)
                    chunk = todo[i:i+5]
                    values = await asyncio.gather(*(_read(client, key, day) for key in chunk))
                    for key, value in zip(chunk, values):
                        if value is not None:
                            _cache[key] = day, time.monotonic(), value
                            out[key[1]] = value
        return out


@router.get("/market")
async def market(response: Response):
    response.headers["Cache-Control"] = "no-store"
    data = await _batch("market", ["kospi"])
    if not data.get("kospi"):
        raise HTTPException(502, "시가총액 목록을 불러오지 못했습니다.")
    return {**data["kospi"], "at": dt.datetime.now(KST).isoformat()}


@router.post("/data")
async def data(body: Selection, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not set(body.codes) <= CODES:
        raise HTTPException(422, "관찰 목록 외의 종목입니다.")
    try:
        return await asyncio.wait_for(_batch(body.kind, sorted(set(body.codes))), 55)
    except asyncio.TimeoutError:
        raise HTTPException(504, "자료 수집 시간 초과") from None
