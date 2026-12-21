"""KIS 실시간 시세 read-only 어댑터 — Paper Auto Loop V2.

CONNECT-KIS-REALTIME-PRICE-TO-PAPER-AUTO-LOOP-V2:
AutoPaperLoop 가 mock 합성가가 아니라 *실시간 KIS 시세* 로 판단하도록, KIS 의
**read-only 시세 조회**(현재가 inquire-price[FHKST01010100] + 분봉
inquire-time-dailychartprice[FHKST03010230])만 사용해 `StrategyMarketInput`
을 구성한다.

절대 원칙:
- **주문 API 호출 0건** — 본 모듈은 `KisClient.place_order` / `route_order` /
  `OrderExecutor` 를 import 하지도 호출하지도 않는다 (정적 grep 가드). KIS read-
  only 시세 메서드(`get_price` / `inquire_time_dailychartprice`)만 사용.
- **mock 으로 silent fallback 금지** — 시세 조회 실패 시 명확한 reason_code
  (`KIS_MARKET_DATA_UNAVAILABLE` / `KIS_PRICE_STALE` / `KIS_PRICE_INVALID`)
  를 반환하고, caller(파이프라인/bridge)는 HOLD/BLOCK 한다.
- `price_source="kis"` 영구. `is_live_authorization=False` / `is_order_signal=
  False` 불변(dataclass `__post_init__` 가드).

client 는 *주입 가능* — 테스트는 fake client(async `get_price` /
`inquire_time_dailychartprice`)를 주입해 실 KIS 호출 0건으로 검증한다.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time as _time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Optional

from app.agents.agent_council import StrategyMarketInput
from app.market_data import minute_bar_store
from app.scheduler.market_clock import to_kst


_log = logging.getLogger("autotrade.market_data.kis_realtime")


# ── reason codes (사용자 요청서 §2) ──────────────────────────────────────────
KIS_PRICE_OK                = "KIS_PRICE_OK"
KIS_MARKET_DATA_UNAVAILABLE = "KIS_MARKET_DATA_UNAVAILABLE"
KIS_PRICE_STALE             = "KIS_PRICE_STALE"
KIS_PRICE_INVALID           = "KIS_PRICE_INVALID"


class KisRealtimeStatus(StrEnum):
    OK          = KIS_PRICE_OK
    UNAVAILABLE = KIS_MARKET_DATA_UNAVAILABLE
    STALE       = KIS_PRICE_STALE
    INVALID     = KIS_PRICE_INVALID


_STATUS_MESSAGE_KO: dict[str, str] = {
    KIS_PRICE_OK:                "KIS 실시간 현재가 조회 성공",
    KIS_MARKET_DATA_UNAVAILABLE: "KIS 실시간 시세 조회에 실패해 판단을 진행하지 않습니다 (mock 대체 안 함).",
    KIS_PRICE_STALE:             "KIS 시세가 오래되어(stale) 매수/매도 판단을 보류합니다.",
    KIS_PRICE_INVALID:           "KIS 현재가가 0 이하/비정상이라 판단을 차단합니다.",
}

# 에러 메시지에서 secret 추정 토큰 마스킹 (Bearer / appkey 등 노출 차단).
_SECRET_PATTERNS = (
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{12,}"),
    re.compile(r"PST[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\b\d{6,}-\d{2,}\b"),
)


def _redact(text: str) -> str:
    out = str(text)
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out[:300]


# ── ⓑ 봉주기 신호 모드 (2026-06-18 60분봉 → 2026-06-21 5/30/60 일반화) ─────────
# 라이브 신호 입력을 1분봉 당일 → BAR_INTERVAL_MINUTES분봉 멀티데이로 전환. 청산(30초
# 틱·실시간가)은 driver_bridge 가 그대로 — 본 모듈은 *진입 voter 입력*만 N분봉으로 구성.
# ★봉주기 전환 = 아래 한 줄(BAR_INTERVAL_MINUTES). 5/30/60 = 리샘플 경로, 0 = legacy 1분봉
#   경로(원 코드 보존, 롤백/하위호환). git checkout 으로도 복귀.
BAR_INTERVAL_MINUTES = 30   # ← 봉주기(5/30/60) 또는 0=legacy 1분봉. 30분봉 전환(드라이런 검증완료).
_RECENT_BARS = 30           # momentum/vwap 룩백 *봉 수*(N무관 유지; 실제기간=30×N분)
_SESSION_MIN = 390          # 장중 09:00~15:30 = 390분
_ORB_START, _ORB_END = "090000", "093000"   # ORB 레인지 09:00–09:30(봉주기 무관, 1분봉서 계산)
# 과거일 N분봉 캐시: (symbol, asof_date_kst, N) -> list[dict OHLCV]. 하루 1회만 채움.
_prior_bars_cache: dict[tuple[str, str, int], list[dict]] = {}
_prior_bars_inflight: dict[tuple[str, str, int], asyncio.Task] = {}
_prior_bars_inflight: dict[tuple[str, str, int], asyncio.Task] = {}

# 5/30/60 = 멀티데이 리샘플 경로, 그 외(0/1) = legacy 1분봉 당일 경로.
_USE_INTRADAY_RESAMPLE = BAR_INTERVAL_MINUTES in (5, 30, 60)


def _bars_per_day() -> int:
    """장중 1일 N분봉 개수 (60→6, 30→13, 5→78)."""
    return max(1, _SESSION_MIN // BAR_INTERVAL_MINUTES)


def _prior_days() -> int:
    """룩백 _RECENT_BARS 봉을 채우는 데 필요한 과거 거래일 수 = ceil(30/봉수per일)+1 버퍼."""
    return max(1, -(-_RECENT_BARS // _bars_per_day()) + 1)


def _prior_max_cal() -> int:
    """과거 거래일 채우기 위한 최대 역행 달력일(주말·공휴일 흡수)."""
    return _prior_days() * 3


def reset_bars_cache() -> None:
    """테스트/드라이런용 — 과거일 N분봉 캐시 비우기."""
    _prior_bars_cache.clear()
    _prior_bars_inflight.clear()
    _today_min_cache.clear()
    _today_min_inflight.clear()
    _prior_bars_inflight.clear()
    _today_min_cache.clear()
    _today_min_inflight.clear()


# 하위호환 alias(기존 호출부 보존).
reset_60m_cache = reset_bars_cache


def status_message_ko(code: str) -> str:
    return _STATUS_MESSAGE_KO.get(code, code)


def _to_float(value: Any) -> float | None:
    """KIS 응답 문자열 숫자를 float 로. 빈 값/파싱 실패는 None."""
    if value is None:
        return None
    try:
        s = str(value).replace(",", "").strip()
        if s == "" or s in ("-", "."):
            return None
        return float(s)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class KisRealtimeQuote:
    """KIS 실시간 현재가 스냅샷 — *시세*, 주문 아님.

    `price_source="kis"` 영구. `is_live_authorization=False` 불변.
    """

    symbol:         str
    status:         str
    price:          float | None
    timestamp:      str | None  = None      # 조회 시점 ISO UTC
    is_stale:       bool        = False
    reason_message: str         = ""
    open_price:     float | None = None
    prev_close:     float | None = None
    high:           float | None = None
    low:            float | None = None
    volume:         float | None = None
    vwap:           float | None = None
    # feat/max10-observe-then-enter: 같은 inquire-price 응답에서 버리던 필드(관용 파싱).
    trading_value:        float | None = None   # acml_tr_pbmn 누적 거래대금(원)
    program_net_buy_qty:  float | None = None   # pgtr_ntby_qty 프로그램 순매수 수량
    foreign_net_buy_qty:  float | None = None   # frgn_ntby_qty 외국인 순매수 수량(로그용)
    day_change_rate:      float | None = None   # prdy_ctrt 전일 대비율(%)
    price_source:   str         = "kis"
    is_order_signal:        bool = False
    is_live_authorization:  bool = False

    def __post_init__(self) -> None:
        if self.price_source != "kis":
            raise ValueError("KisRealtimeQuote.price_source must be 'kis'")
        if self.is_order_signal is not False:
            raise ValueError("KisRealtimeQuote.is_order_signal must be False")
        if self.is_live_authorization is not False:
            raise ValueError("KisRealtimeQuote.is_live_authorization must be False")

    @property
    def ok(self) -> bool:
        return self.status == KIS_PRICE_OK and not self.is_stale

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol":         self.symbol,
            "status":         self.status,
            "price":          self.price,
            "timestamp":      self.timestamp,
            "is_stale":       bool(self.is_stale),
            "reason_message": self.reason_message or status_message_ko(self.status),
            "open_price":     self.open_price,
            "prev_close":     self.prev_close,
            "high":           self.high,
            "low":            self.low,
            "volume":         self.volume,
            "vwap":           self.vwap,
            "trading_value":        self.trading_value,
            "program_net_buy_qty":  self.program_net_buy_qty,
            "foreign_net_buy_qty":  self.foreign_net_buy_qty,
            "day_change_rate":      self.day_change_rate,
            "price_source":   self.price_source,
            "is_order_signal":       self.is_order_signal,
            "is_live_authorization": self.is_live_authorization,
        }


def _extract_snapshot(raw: dict) -> dict[str, float | None]:
    """inquire-price output → 표준 필드. 키 부재는 None (관용 파싱)."""
    out = (raw or {}).get("output") or {}
    return {
        "price":      _to_float(out.get("stck_prpr")),
        "open_price": _to_float(out.get("stck_oprc")),
        "high":       _to_float(out.get("stck_hgpr")),
        "low":        _to_float(out.get("stck_lwpr")),
        "prev_close": _to_float(out.get("stck_sdpr")),   # 기준가 (전일 종가/기준)
        "volume":     _to_float(out.get("acml_vol")),
        "vwap":       _to_float(out.get("wghn_avrg_stck_prc")),
        # #9: 거래정지 플래그(Y/N) — KIS inquire-price 에 거래소 타임스탬프가 없어
        #   stale 를 시각으로 못 재는 대신, 정지종목을 fail-closed 차단하는 근거.
        "temp_stop_yn": str(out.get("temp_stop_yn") or "").upper(),
        # 진입 필터(G1/G2/G4)용 — 키 부재/빈값은 None. 기존 필드 의미 무변경.
        "trading_value":       _to_float(out.get("acml_tr_pbmn")),
        "program_net_buy_qty": _to_float(out.get("pgtr_ntby_qty")),
        "foreign_net_buy_qty": _to_float(out.get("frgn_ntby_qty")),
        "day_change_rate":     _to_float(out.get("prdy_ctrt")),
    }


def _extra_fields(snap: dict) -> dict[str, float | None]:
    return {k: snap.get(k) for k in (
        "trading_value", "program_net_buy_qty", "foreign_net_buy_qty", "day_change_rate")}


async def fetch_realtime_quote(
    symbol: str,
    *,
    client: Any,
    now: datetime | None = None,
    market_is_open: bool = True,
) -> KisRealtimeQuote:
    """KIS read-only 현재가 1회 조회. 실패/비정상은 reason_code 로 반환.

    `client.get_price(symbol)` (read-only quote) 만 호출 — 주문 API 0건.
    `market_is_open=False` 면 스냅샷을 STALE 로 표시(장중이 아니므로 의사결정용
    실시세가 아님). mock 대체 0건.
    """
    now = now or datetime.now(timezone.utc)
    ts = now.isoformat()

    try:
        raw = await client.get_price(symbol)
    except Exception as exc:  # noqa: BLE001 — 어떤 시세 오류도 mock 대체하지 않음.
        _log.warning("[kis-realtime] get_price failed for %s: %s",
                     symbol, _redact(f"{type(exc).__name__}: {exc}"))
        return KisRealtimeQuote(
            symbol=symbol, status=KIS_MARKET_DATA_UNAVAILABLE, price=None,
            timestamp=ts, reason_message=status_message_ko(KIS_MARKET_DATA_UNAVAILABLE),
        )

    snap = _extract_snapshot(raw if isinstance(raw, dict) else {})
    price = snap["price"]
    if price is None:
        return KisRealtimeQuote(
            symbol=symbol, status=KIS_MARKET_DATA_UNAVAILABLE, price=None,
            timestamp=ts, reason_message=status_message_ko(KIS_MARKET_DATA_UNAVAILABLE),
        )
    if price <= 0:
        return KisRealtimeQuote(
            symbol=symbol, status=KIS_PRICE_INVALID, price=price,
            timestamp=ts, reason_message=status_message_ko(KIS_PRICE_INVALID),
        )
    # #9 fail-closed: 거래정지(temp_stop_yn=Y) 종목은 시세가 actionable 하지 않다 →
    #   INVALID 로 차단(caller 가 skip). 정상종목(N/빈값)은 그대로 통과 — 거짓차단 0.
    if snap.get("temp_stop_yn") == "Y":
        return KisRealtimeQuote(
            symbol=symbol, status=KIS_PRICE_INVALID, price=price, timestamp=ts,
            is_stale=True, reason_message="거래정지 종목 — 판단 보류",
        )
    if not market_is_open:
        return KisRealtimeQuote(
            symbol=symbol, status=KIS_PRICE_STALE, price=price, timestamp=ts,
            is_stale=True, reason_message=status_message_ko(KIS_PRICE_STALE),
            open_price=snap["open_price"], prev_close=snap["prev_close"],
            high=snap["high"], low=snap["low"], volume=snap["volume"], vwap=snap["vwap"],
            **_extra_fields(snap),
        )
    return KisRealtimeQuote(
        symbol=symbol, status=KIS_PRICE_OK, price=price, timestamp=ts, is_stale=False,
        reason_message=status_message_ko(KIS_PRICE_OK),
        open_price=snap["open_price"], prev_close=snap["prev_close"],
        high=snap["high"], low=snap["low"], volume=snap["volume"], vwap=snap["vwap"],
        **_extra_fields(snap),
    )


def _parse_intraday_closes(raw: dict) -> list[float]:
    """inquire-time-dailychartprice output2 → 종가 리스트(시간 오름차순)."""
    rows = (raw or {}).get("output2") or []
    closes: list[tuple[str, float]] = []
    for row in rows:
        c = _to_float(row.get("stck_prpr"))
        t = str(row.get("stck_cntg_hour") or row.get("stck_bsop_date") or "")
        if c is not None and c > 0:
            closes.append((t, c))
    # KIS 분봉은 보통 최신→과거 순. 시간 문자열로 정렬해 오름차순(마지막=최신).
    closes.sort(key=lambda kv: kv[0])
    return [c for _, c in closes]


# ── ⓑ 60분봉: 분봉 OHLCV 파싱 / 리샘플 / 멀티데이 fetch + 캐시 ────────────────
def _parse_intraday_ohlcv(raw: dict) -> list[dict]:
    """inquire-time-dailychartprice output2 → 분봉 OHLCV(시간 오름차순).

    필드: stck_bsop_date(일자) / stck_cntg_hour(HHMMSS) / stck_oprc·hgpr·lwpr·prpr(OHLC) /
    cntg_vol(체결량). 일부 필드 누락 시 종가(prpr)로 보정.
    """
    rows = (raw or {}).get("output2") or []
    out: list[dict] = []
    for row in rows:
        c = _to_float(row.get("stck_prpr"))
        if c is None or c <= 0:
            continue
        out.append({
            "d": str(row.get("stck_bsop_date") or ""),
            "t": str(row.get("stck_cntg_hour") or ""),
            "o": _to_float(row.get("stck_oprc")) or c,
            "h": _to_float(row.get("stck_hgpr")) or c,
            "l": _to_float(row.get("stck_lwpr")) or c,
            "c": c,
            "v": _to_float(row.get("cntg_vol")) or 0.0,
        })
    out.sort(key=lambda b: (b["d"], b["t"]))
    return out


def _resample_bars(minute_bars: list[dict]) -> list[dict]:
    """1분봉 → BAR_INTERVAL_MINUTES분봉(OHLCV). 버킷=(일자, N분슬롯). 부분봉 최신가 반영.

    N=60 이면 slot=(HH*60+MM)//60=HH → 기존 *시 단위* 버킷과 비트-동일(회귀 보존).
    """
    n = BAR_INTERVAL_MINUTES
    buckets: dict[tuple[str, int], dict] = {}
    order: list[tuple[str, int]] = []
    for b in minute_bars:
        t = b["t"] or "000000"
        slot = (int(t[:2]) * 60 + int(t[2:4])) // n     # N분 슬롯(60→시단위 동일)
        key = (b["d"], slot)
        if key not in buckets:
            hhmm = f"{(slot * n) // 60:02d}{(slot * n) % 60:02d}00"
            buckets[key] = {"d": b["d"], "t": hhmm,
                            "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]}
            order.append(key)
        else:
            agg = buckets[key]
            agg["h"] = max(agg["h"], b["h"])
            agg["l"] = min(agg["l"], b["l"])
            agg["c"] = b["c"]
            agg["v"] += b["v"]  # close=최신 → 부분봉도 갱신
    return [buckets[k] for k in order]


# ── ⓑ 분봉 fetch 레이트 안전판 (≤2/s + EGW00201 백오프) ──────────────────────
#   프로브① 실측: KIS 모의 분봉 조회는 ~3/s 에서 EGW00201. 멀티콜 fetch 가 한도를
#   넘지 않도록 전역 직렬 페이싱 + 초당한도 초과(EGW00201) 시 지수 백오프 재시도.
_FETCH_MIN_INTERVAL = 0.6            # ≤~1.67/s — EGW00201 여유(풀 확장 전 안전판, 0.5→0.6)
_fetch_lock = asyncio.Lock()
_last_fetch_ts = [0.0]


async def _paced_inquire(client: Any, symbol: str, *, date: str, hour: str) -> dict:
    """inquire-time-dailychartprice 를 ≤2/s 페이싱 + EGW00201 백오프(최대 4회)로 호출."""
    for attempt in range(4):
        async with _fetch_lock:                        # 전역 직렬화(초당한도 보호)
            gap = _time.perf_counter() - _last_fetch_ts[0]
            if gap < _FETCH_MIN_INTERVAL:
                await asyncio.sleep(_FETCH_MIN_INTERVAL - gap)
            _last_fetch_ts[0] = _time.perf_counter()
        try:
            raw = await client.inquire_time_dailychartprice(symbol, date=date, hour=hour)
            return raw if isinstance(raw, dict) else {}
        except Exception as exc:  # noqa: BLE001
            if "EGW00201" in str(exc) and attempt < 3:
                await asyncio.sleep(1.0 * (attempt + 1))   # 1.0/2.0/3.0s 백오프(초당한도 재충돌 완화, 0.6→1.0)
                continue
            raise
    return {}


async def _fetch_full_day_minutes(client: Any, symbol: str, date: str) -> list[dict]:
    """하루 전체 분봉 — hour 를 과거로 옮기며 여러 콜로 덮음. ≤2/s 페이싱 + EGW00201 백오프."""
    seen: dict[str, dict] = {}
    hour = "153000"
    for _ in range(5):                                 # 09:00~15:30 커버(여유 5콜)
        raw = await _paced_inquire(client, symbol, date=date, hour=hour)
        bars = _parse_intraday_ohlcv(raw if isinstance(raw, dict) else {})
        if not bars:
            break
        for b in bars:
            seen[b["t"]] = b
        earliest = min(b["t"] for b in bars)
        if earliest <= "090100":
            break
        hour = f"{earliest[:4]}00"                      # 더 과거 창으로
    return sorted(seen.values(), key=lambda b: b["t"])


# ── 오늘자 분봉 TTL 캐시 (2026-06-29, dedup) ─────────────────────────────────
#   목적: 보유 union+회전 스캔이 매 틱 같은 종목의 오늘자 분봉을 재호출해 발생하던
#   부하(분봉 호출 = 전체 KIS 콜의 ~50%, ConnReset/ReadTimeout 급증의 주원인)를 절감.
#   ★캐시 대상은 *오늘자 분봉(진입 voter 입력)* 뿐. 30분봉은 30분마다만 확정되므로
#   180s TTL 동안 partial bar 의 종가만 살짝 stale — 진입 신호엔 무해.
#   ★★청산/손절 평가는 fetch_realtime_quote(inquire-price)의 *현재가* 만 사용하며
#   본 캐시를 *전혀 경유하지 않는다* → 손절 신선도 100% 보존(설계 dedup_design.md).
_TODAY_MIN_TTL_SEC = 180.0
_today_min_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_today_min_inflight: dict[tuple[str, str], asyncio.Task] = {}


# ── 증분 갱신 (2026-12-20, Phase 1) ─────────────────────────────────────────
#   실측(12-14~12-18 장중 로그): 분봉 호출이 전체 KIS 호출의 55~65%(분당 14~21건),
#   EGW00201(초당 한도 초과) 하루 ~250건. 원인 = TTL 만료마다 *하루 전체* 분봉을
#   최대 5콜로 다시 받음. 이제 캐시가 있으면 *최신 창 1콜*만 받아 병합한다.
#   1콜은 기준시각부터 과거로 최대 수십~120개 분봉을 돌려주므로, 캐시 최신봉이 그
#   창 안에 있으면 빈틈 없이 이어진다. 창의 가장 오래된 봉이 캐시 최신봉보다
#   늦으면(=빈틈) 하루 전체 재조회로 되돌아간다(정합성 우선).
#   ★청산/손절은 여전히 inquire-price 현재가만 사용 — 본 캐시와 무관.
def _now_kst_hhmmss() -> str:
    return to_kst(datetime.now(timezone.utc)).strftime("%H%M%S")


def _incremental_hour(now_hhmmss: str) -> str:
    """증분 조회 기준시각 — 정규장 범위(09:00~15:30)로 자른다."""
    return min(max(now_hhmmss, "090000"), "153000")


async def _refresh_today_minutes(
    client: Any, symbol: str, date: str, cached: list[dict],
) -> list[dict]:
    """캐시된 오늘 분봉에 최신 창 1콜을 병합. 빈틈이면 하루 전체 재조회."""
    if not cached:
        return await _fetch_full_day_minutes(client, symbol, date)
    if date != to_kst(datetime.now(timezone.utc)).strftime("%Y%m%d"):
        return cached                                  # 과거 일자 분봉은 불변 → 재조회 불필요
    raw = await _paced_inquire(client, symbol, date=date,
                               hour=_incremental_hour(_now_kst_hhmmss()))
    fresh = [b for b in _parse_intraday_ohlcv(raw if isinstance(raw, dict) else {})
             if not b["d"] or b["d"] == date]
    if not fresh:
        return cached                                  # 새 데이터 없음 → 기존 유지
    last_cached = max(b["t"] for b in cached)
    if min(b["t"] for b in fresh) > last_cached:
        return await _fetch_full_day_minutes(client, symbol, date)   # 빈틈 → 전체
    merged = {b["t"]: b for b in cached}
    for b in fresh:                                    # 같은 분(부분봉)은 최신값으로 덮어씀
        merged[b["t"]] = b
    return sorted(merged.values(), key=lambda b: b["t"])


async def _fetch_full_day_minutes_cached(client: Any, symbol: str, date: str) -> list[dict]:
    """TTL cache same-day bars and merge concurrent requests for one symbol/date.

    TTL 만료 시 캐시가 있으면 증분 1콜(_refresh_today_minutes), 없으면 전체 조회.
    """
    ck = (symbol, date)
    mono = _time.perf_counter()
    hit = _today_min_cache.get(ck)
    if hit is not None and (mono - hit[0]) < _TODAY_MIN_TTL_SEC:
        return hit[1]
    task = _today_min_inflight.get(ck)
    if task is None:
        prev = hit[1] if hit is not None else []

        async def _load() -> list[dict]:
            if prev:
                bars = await _refresh_today_minutes(client, symbol, date, prev)
            else:
                bars = await _fetch_full_day_minutes(client, symbol, date)
            if bars:
                _today_min_cache[ck] = (_time.perf_counter(), bars)
            return bars
        task = asyncio.create_task(_load())
        _today_min_inflight[ck] = task
        task.add_done_callback(
            lambda done, key=ck: _today_min_inflight.pop(key, None)
            if _today_min_inflight.get(key) is done else None
        )
    try:
        return await asyncio.shield(task)
    finally:
        if task.done() and _today_min_inflight.get(ck) is task:
            _today_min_inflight.pop(ck, None)


async def _load_prior_days_bars(
    client: Any, symbol: str, now: datetime, cache_key: tuple[str, str, int],
) -> list[dict]:
    from datetime import timedelta
    asof = to_kst(now)
    out: list[dict] = []
    collected = 0
    need_days = _prior_days()
    for back in range(1, _prior_max_cal() + 1):
        if collected >= need_days:
            break
        d = (asof - timedelta(days=back)).strftime("%Y%m%d")
        stored = minute_bar_store.load(symbol, d, BAR_INTERVAL_MINUTES)
        if stored is not None:                     # 끝난 날은 변하지 않는다 → 호출 0
            out.extend(stored)
            collected += 1
            continue
        try:
            mins = await _fetch_full_day_minutes_cached(client, symbol, d)
        except Exception as exc:  # noqa: BLE001
            _log.info("[kis-%dm] prior %s %s unavailable: %s", BAR_INTERVAL_MINUTES,
                      symbol, d, _redact(str(type(exc).__name__)))
            continue
        if not mins:
            continue
        bars = _resample_bars(mins)
        if minute_bar_store.is_complete_day(mins, d):
            minute_bar_store.save(symbol, d, BAR_INTERVAL_MINUTES, bars)
        out.extend(bars)
        collected += 1
    out.sort(key=lambda b: (b["d"], b["t"]))
    _prior_bars_cache[cache_key] = out
    return out


async def _prior_days_bars(client: Any, symbol: str, now: datetime) -> list[dict]:
    """Return cached historical bars or join the in-flight symbol/day fetch."""
    cache_key = (symbol, to_kst(now).strftime("%Y%m%d"), BAR_INTERVAL_MINUTES)
    cached = _prior_bars_cache.get(cache_key)
    if cached is not None:
        return cached
    task = _prior_bars_inflight.get(cache_key)
    if task is None:
        task = asyncio.create_task(_load_prior_days_bars(client, symbol, now, cache_key))
        _prior_bars_inflight[cache_key] = task
        task.add_done_callback(
            lambda done, key=cache_key: _prior_bars_inflight.pop(key, None)
            if _prior_bars_inflight.get(key) is done else None
        )
    try:
        return await asyncio.shield(task)
    finally:
        if task.done() and _prior_bars_inflight.get(cache_key) is task:
            _prior_bars_inflight.pop(cache_key, None)


# 하위호환 alias.
_prior_days_60m = _prior_days_bars

# 저장된 봉과 오늘의 전일종가(KIS 기준가)가 이만큼 어긋나면 액면분할·권리락으로 보고
# 저장본을 버린다. 종목당 하루 1회만(거래정지 종목이 매 틱 재조회되지 않게).
_STORE_MISMATCH = 0.03
_store_rechecked: set[tuple[str, str]] = set()


async def _recheck_stored_bars(client: Any, symbol: str, now: datetime,
                               prior: list[dict], prev_close: float | None) -> list[dict]:
    if not minute_bar_store.enabled() or not prior or not prev_close or prev_close <= 0:
        return prior
    if abs(prior[-1]["c"] / prev_close - 1.0) <= _STORE_MISMATCH:
        return prior
    day = to_kst(now).strftime("%Y%m%d")
    if (symbol, day) in _store_rechecked:
        return prior
    _store_rechecked.add((symbol, day))
    minute_bar_store.drop(symbol)
    _prior_bars_cache.pop((symbol, day, BAR_INTERVAL_MINUTES), None)
    return await _prior_days_bars(client, symbol, now)


async def warmup_bars_cache(
    symbols: list[str], *, client: Any, now: datetime | None = None,
    concurrency: int = 3, on_progress: Any = None,
) -> dict[str, int]:
    """Warm bars with bounded concurrency, per-symbol deadlines and progress."""
    now = now or datetime.now(timezone.utc)
    result: dict[str, int] = {}
    semaphore = asyncio.Semaphore(max(1, min(4, int(concurrency or 1))))
    completed = 0
    failed = 0

    async def _warm_one(sym: str) -> None:
        nonlocal completed, failed
        async with semaphore:
            try:
                bars = await asyncio.wait_for(_prior_days_bars(client, sym, now), timeout=60.0)
                result[sym] = len(bars)
                if not bars:
                    failed += 1
            except Exception as exc:  # noqa: BLE001
                _log.info("[kis-%dm] warmup %s failed: %s", BAR_INTERVAL_MINUTES,
                          sym, _redact(str(type(exc).__name__)))
                result[sym] = 0
                failed += 1
            completed += 1
            if on_progress is not None:
                try:
                    on_progress(completed, len(symbols), failed)
                except Exception:  # noqa: BLE001
                    pass

    await asyncio.gather(*(_warm_one(sym) for sym in symbols))
    return result


# 하위호환 alias.
warmup_60m_cache = warmup_bars_cache


async def build_kis_market_input(
    symbol: str,
    *,
    client: Any,
    now: datetime | None = None,
    market_is_open: bool = True,
    market_regime: str = "UNKNOWN",
    regime_decision: str = "ALLOW",
) -> tuple[Optional[StrategyMarketInput], KisRealtimeQuote]:
    """KIS 실시세로 `StrategyMarketInput` 구성. 실패 시 (None, quote) 반환.

    현재가는 inquire-price 스냅샷, 시리즈(recent_closes / opening range / vwap)
    는 분봉(inquire-time-dailychartprice)에서 구성한다. 분봉 미가용 시 스냅샷
    필드로 최소 구성(전일종가·시가·고저)하고 council 이 None 을 안전 처리.
    모두 read-only 시세 — 주문 호출 0건.
    """
    now = now or datetime.now(timezone.utc)
    quote = await fetch_realtime_quote(
        symbol, client=client, now=now, market_is_open=market_is_open,
    )
    if not quote.ok:
        return None, quote

    if _USE_INTRADAY_RESAMPLE:
        # ── ⓑ N분봉(BAR_INTERVAL_MINUTES) 멀티데이 경로 ──
        date = to_kst(now).strftime("%Y%m%d")
        try:
            today_min = await _fetch_full_day_minutes_cached(client, symbol, date)
            today_60m = _resample_bars(today_min)           # 부분봉 포함
            prior_60m = await _prior_days_bars(client, symbol, now)  # 캐시(하루 1회)
            prior_60m = await _recheck_stored_bars(client, symbol, now, prior_60m, quote.prev_close)
        except Exception as exc:  # noqa: BLE001 — N분봉 실패 = skip(임의 매수 금지).
            _log.info("[kis-%dm] bars unavailable for %s: %s",
                      BAR_INTERVAL_MINUTES, symbol, _redact(f"{type(exc).__name__}"))
            return None, quote
        bars60 = prior_60m + today_60m
        if len(bars60) < _RECENT_BARS:                      # 데이터 부족 → skip
            _log.info("[kis-%dm] %s %d분봉 %d개<%d — 신호 skip(진입 금지).",
                      BAR_INTERVAL_MINUTES, symbol, BAR_INTERVAL_MINUTES, len(bars60), _RECENT_BARS)
            return None, quote
        recent_closes = tuple(b["c"] for b in bars60[-_RECENT_BARS:])
        # ORB = 당일 09:00–09:30 1분봉 레인지(09:30부터 돌파). 없으면 첫 N분봉으로 근사.
        orb_min = [b for b in today_min if _ORB_START <= b["t"] < _ORB_END]
        if orb_min:
            orh: float | None = max(b["h"] for b in orb_min)
            orl: float | None = min(b["l"] for b in orb_min)
        elif today_60m:
            orh = today_60m[0]["h"]
            orl = today_60m[0]["l"]
        else:
            orh = quote.high
            orl = quote.low
        vwap = quote.vwap if quote.vwap else (sum(recent_closes) / len(recent_closes))
        avg_vol = quote.volume
    else:
        # ── legacy 1분봉 당일 경로(BAR_INTERVAL_MINUTES=0/1, 롤백·하위호환 보존) ──
        closes: list[float] = []
        try:
            date = to_kst(now).strftime("%Y%m%d")
            raw_bars = await client.inquire_time_dailychartprice(symbol, date=date)
            closes = _parse_intraday_closes(raw_bars if isinstance(raw_bars, dict) else {})
        except Exception as exc:  # noqa: BLE001 — 분봉 실패는 스냅샷 기반 최소 구성으로 진행.
            _log.info("[kis-realtime] intraday bars unavailable for %s: %s",
                      symbol, _redact(f"{type(exc).__name__}"))
            closes = []

        if len(closes) >= 5:
            recent_closes = tuple(closes[-30:])
            opening = closes[:6] if len(closes) >= 6 else closes
            orh = max(opening)
            orl = min(opening)
            vwap = quote.vwap if quote.vwap else (sum(recent_closes) / len(recent_closes))
            avg_vol = quote.volume
        else:
            # 분봉 부족 — 스냅샷 필드로 최소 구성. ORB 는 일중 고저로 근사(주석).
            base = quote.prev_close or quote.open_price or quote.price
            recent_closes = tuple(x for x in (base, quote.open_price, quote.price) if x)
            orh = quote.high
            orl = quote.low
            vwap = quote.vwap
            avg_vol = quote.volume

    mi = StrategyMarketInput(
        symbol=symbol,
        current_price=quote.price,
        prev_close=quote.prev_close,
        open_price=quote.open_price,
        vwap=vwap,
        opening_range_high=orh,
        opening_range_low=orl,
        recent_closes=recent_closes,
        current_volume=quote.volume,
        avg_volume=avg_vol,
        market_regime=market_regime,
        regime_decision=regime_decision,
    )
    return mi, quote


__all__ = [
    "KIS_PRICE_OK",
    "KIS_MARKET_DATA_UNAVAILABLE",
    "KIS_PRICE_STALE",
    "KIS_PRICE_INVALID",
    "KisRealtimeStatus",
    "KisRealtimeQuote",
    "status_message_ko",
    "fetch_realtime_quote",
    "build_kis_market_input",
]
