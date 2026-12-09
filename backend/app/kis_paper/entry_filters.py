"""관찰 후 진입(OBSERVE_THEN_ENTER) 신규 BUY 필터 — 순수 함수.

기사(2026-12 전자신문 단타 인터뷰) 규칙을 *나쁜 진입을 걸러내는 최소 필터* 와
*좋은 후보를 먼저 사는 우선순위* 로만 옮긴다. 순위 컷(상위 N위 제한)은 없다.

  G0 관찰 구간      09:50 전 신규 BUY 금지                         (gate)
  G1 거래 활발도    거래대금 ≥ 10억 *또는* 평소 대비 속도 ≥ 1.0배   (gate | score | off)
  G2 수급           기관/프로그램 중 한쪽 순매수 → 가산점           (score | gate | off)
  G3 갭상승 관찰    갭 ≥2% 는 개장 60분 후 + 갭 유지 확인           (gate | off)
  G4 추격 금지      VWAP +3% 초과 / 전일 대비 +15% / 상한가 근접    (gate | off)
  G5 테마           주도 테마 + 대장주 동반 상승 → 가산점           (score | gate | off)
  G6 레버리지 제외  레버리지·인버스 ETF/ETN                        (gate | off)

입력 = 시세 스냅샷 + 설정, 출력 = EntryVerdict. broker 호출 0건, I/O 0건.
**신규 BUY 후보에만 적용** — 매도·손절·EOD 청산은 이 모듈을 거치지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable, Mapping

from app.kis_paper.entry_config import EntryConfig

# ── reason codes ─────────────────────────────────────────────────────────────
ENTRY_OK = "ENTRY_OK"
ENTRY_OBSERVING = "ENTRY_OBSERVING"
ENTRY_LOW_TRADING_VALUE = "ENTRY_LOW_TRADING_VALUE"
ENTRY_VALUE_STALE = "ENTRY_VALUE_STALE"
ENTRY_FLOW_SELLING = "ENTRY_FLOW_SELLING"
ENTRY_NO_FLOW_CONFIRM = "ENTRY_NO_FLOW_CONFIRM"
ENTRY_FLOW_DATA_UNAVAILABLE = "ENTRY_FLOW_DATA_UNAVAILABLE"
ENTRY_GAP_OBSERVING = "ENTRY_GAP_OBSERVING"
ENTRY_GAP_NOT_HELD = "ENTRY_GAP_NOT_HELD"
ENTRY_CHASE_BLOCKED = "ENTRY_CHASE_BLOCKED"
ENTRY_THEME_NOT_LEADING = "ENTRY_THEME_NOT_LEADING"
ENTRY_LEVERAGED_EXCLUDED = "ENTRY_LEVERAGED_EXCLUDED"

ENTRY_REASON_MESSAGES_KO: dict[str, str] = {
    ENTRY_OK: "진입 조건 통과",
    ENTRY_OBSERVING: "관찰 중 — 진입 시작 시각 전이라 매수하지 않음",
    ENTRY_LOW_TRADING_VALUE: "거래 부진 — 거래대금·평소 대비 속도가 기준 미만이라 매수하지 않음",
    ENTRY_VALUE_STALE: "거래대금 시세가 오래돼 이번 틱 판정 보류",
    ENTRY_FLOW_SELLING: "기관·프로그램 동반 순매도라 매수하지 않음",
    ENTRY_NO_FLOW_CONFIRM: "기관·프로그램 매수세가 확인되지 않아 매수하지 않음(엄격 모드)",
    ENTRY_FLOW_DATA_UNAVAILABLE: "수급 데이터 없음 — 수급 가산점 없이 판단",
    ENTRY_GAP_OBSERVING: "갭상승 종목 관찰 중 — 개장 후 관찰 시간이 지나야 매수",
    ENTRY_GAP_NOT_HELD: "갭상승 수준을 유지하지 못해 매수하지 않음",
    ENTRY_CHASE_BLOCKED: "추격 매수 금지 — 급등·VWAP 이격·상한가 근접",
    ENTRY_THEME_NOT_LEADING: "주도 테마가 아니라 매수하지 않음(엄격 모드)",
    ENTRY_LEVERAGED_EXCLUDED: "레버리지·인버스 상품은 신규 매수하지 않음",
}

# 짧은 라벨 — 홈 "탈락 사유 상위 3개" 표시용.
ENTRY_REASON_SHORT_KO: dict[str, str] = {
    ENTRY_OBSERVING: "관찰 중",
    ENTRY_LOW_TRADING_VALUE: "거래 부진",
    ENTRY_VALUE_STALE: "시세 오래됨",
    ENTRY_FLOW_SELLING: "수급 매도",
    ENTRY_NO_FLOW_CONFIRM: "수급 미확인",
    ENTRY_FLOW_DATA_UNAVAILABLE: "수급 데이터 없음",
    ENTRY_GAP_OBSERVING: "갭 관찰 중",
    ENTRY_GAP_NOT_HELD: "갭 미유지",
    ENTRY_CHASE_BLOCKED: "추격 금지",
    ENTRY_THEME_NOT_LEADING: "주도 테마 아님",
    ENTRY_LEVERAGED_EXCLUDED: "레버리지 제외",
}

ENTRY_BLOCK_CODES = frozenset(set(ENTRY_REASON_MESSAGES_KO) - {ENTRY_OK, ENTRY_FLOW_DATA_UNAVAILABLE})

# ── 순위 점수 가중치 (테스트로 고정) ─────────────────────────────────────────
RANK_WEIGHTS: dict[str, float] = {"value": 0.40, "pace": 0.20, "flow": 0.25, "theme": 0.15}
PACE_FULL_SCORE_AT = 3.0
FLOW_FULL_SCORE_AT = 0.10
INSTITUTION_MIN_RATIO = 0.01
FLOW_SELLING_RATIO = 0.02
ELAPSED_RATIO_FLOOR = 0.15
LIMIT_UP_RATE = 0.30
LIMIT_UP_MIN_ROOM = 0.05
LEVERAGED_KEYWORDS = ("레버리지", "인버스", "2X", "곱버스", "LEVERAGE", "INVERSE", "BEAR", "울트라")


def _parse_hhmm(s: str) -> time:
    hh, mm = str(s).split(":")
    return time(int(hh), int(mm))


def _shift(t: time, minutes: float) -> time:
    return (datetime.combine(date(2000, 1, 3), t) + timedelta(minutes=minutes)).time()


def effective_entry_open(cfg: EntryConfig, *, entry_start: time | None,
                         session_open: time | None) -> time | None:
    """유효 진입 시작 = max(자동매매 창 시작(지연개장 반영), entry_open_time + 지연개장분)."""
    if entry_start is None or session_open is None:
        return None
    delay = (datetime.combine(date(2000, 1, 3), session_open)
             - datetime.combine(date(2000, 1, 3), time(9, 0))).total_seconds() / 60.0
    configured = _shift(_parse_hhmm(cfg.entry_open_time), delay)
    return max(entry_start, configured)


@dataclass(frozen=True)
class EntryCandidate:
    symbol: str
    price: float
    name: str = ""
    primary_theme: str = ""
    open_price: float | None = None
    prev_close: float | None = None
    low: float | None = None
    vwap: float | None = None
    trading_value: float | None = None
    program_net_buy_qty: float | None = None
    foreign_net_buy_qty: float | None = None
    day_change_rate: float | None = None      # % (KIS prdy_ctrt). None → 가격으로 계산
    snapshot_age_sec: float = 0.0
    avg_daily_value_20d: float | None = None
    institution_net_buy_qty: float | None = None   # 10:00 이후 추정치만 (그 전 None)


@dataclass(frozen=True)
class EntryContext:
    now_kst: datetime
    session_open: time
    session_close: time
    entry_open: time
    value_percentile: Mapping[str, float] = field(default_factory=dict)
    leading_themes: frozenset[str] = frozenset()
    theme_leader_up: Mapping[str, bool] = field(default_factory=dict)
    program_available: str = "UNKNOWN"      # AVAILABLE / UNAVAILABLE / UNKNOWN
    flow_status: str = "UNKNOWN"

    @property
    def minutes_since_open(self) -> float:
        d = self.now_kst.date()
        o = datetime.combine(d, self.session_open, tzinfo=self.now_kst.tzinfo)
        return (self.now_kst - o).total_seconds() / 60.0

    @property
    def elapsed_ratio(self) -> float:
        d = date(2000, 1, 3)
        total = (datetime.combine(d, self.session_close)
                 - datetime.combine(d, self.session_open)).total_seconds() / 60.0
        if total <= 0:
            return 1.0
        return min(1.0, max(ELAPSED_RATIO_FLOOR, self.minutes_since_open / total))


@dataclass(frozen=True)
class EntryVerdict:
    symbol: str
    passed: bool
    reason_code: str
    detail: dict[str, Any]
    rank_score: float
    gates: dict[str, dict[str, Any]]
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "passed": self.passed, "reason_code": self.reason_code,
            "reason_message_ko": ENTRY_REASON_MESSAGES_KO.get(self.reason_code, self.reason_code),
            "detail": dict(self.detail), "rank_score": round(self.rank_score, 4),
            "gates": {k: dict(v) for k, v in self.gates.items()}, "notes": list(self.notes),
            "is_order_signal": False, "is_live_authorization": False,
        }


def is_leveraged_name(name: str) -> bool:
    n = str(name or "").upper().replace(" ", "")
    return any(k.upper() in n for k in LEVERAGED_KEYWORDS)


# ── 컨텍스트 (유니버스 전체 통계) ────────────────────────────────────────────

def value_percentiles(values: Mapping[str, float | None]) -> dict[str, float]:
    """거래대금 내림차순 백분위 — 1위=1.0, 꼴찌=0.0. 값 없는 종목 제외."""
    ranked = sorted(((s, float(v)) for s, v in values.items() if v and v > 0),
                    key=lambda kv: (-kv[1], kv[0]))
    n = len(ranked)
    if n == 0:
        return {}
    if n == 1:
        return {ranked[0][0]: 1.0}
    # 동률은 같은 백분위(자기보다 큰 값의 개수 기준) — 종목코드 순서가 점수를 가르지 않게.
    out: dict[str, float] = {}
    greater = 0
    for i, (s, v) in enumerate(ranked):
        if i > 0 and v < ranked[i - 1][1]:
            greater = i
        out[s] = 1.0 - greater / (n - 1)
    return out


def leading_themes(
    *, values: Mapping[str, float | None], primary_theme: Mapping[str, str],
    order_index: Mapping[str, int], day_change: Mapping[str, float | None], top_k: int,
) -> tuple[frozenset[str], dict[str, bool]]:
    """테마별 누적 거래대금 상위 k = 주도 테마. 대장주(TOP402 순서 최상위) 등락 ≥0 여부."""
    totals: dict[str, float] = {}
    leader: dict[str, str] = {}
    for sym, v in values.items():
        theme = primary_theme.get(sym)
        if not theme:
            continue
        if v and v > 0:
            totals[theme] = totals.get(theme, 0.0) + float(v)
        cur = leader.get(theme)
        if cur is None or order_index.get(sym, 10**9) < order_index.get(cur, 10**9):
            leader[theme] = sym
    top = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))[: max(0, int(top_k))]
    up: dict[str, bool] = {}
    for theme, sym in leader.items():
        dc = day_change.get(sym)
        up[theme] = dc is not None and dc >= 0
    return frozenset(t for t, _ in top), up


def day_change_of(c: EntryCandidate) -> float | None:
    """전일 대비 (비율). KIS prdy_ctrt(%) 우선, 없으면 가격으로."""
    if c.day_change_rate is not None:
        return float(c.day_change_rate) / 100.0
    if c.prev_close and c.prev_close > 0:
        return (c.price - c.prev_close) / c.prev_close
    return None


# ── 게이트 ──────────────────────────────────────────────────────────────────

def _g(status: str, code: str = "", **detail: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"status": status}
    if code:
        out["reason_code"] = code
        out["message_ko"] = ENTRY_REASON_MESSAGES_KO.get(code, code)
    if detail:
        out["detail"] = detail
    return out


def _g0(c: EntryCandidate, ctx: EntryContext, cfg: EntryConfig) -> dict[str, Any]:
    if ctx.now_kst.time() < ctx.entry_open:
        return _g("fail", ENTRY_OBSERVING, entry_open=ctx.entry_open.strftime("%H:%M"))
    return _g("pass", entry_open=ctx.entry_open.strftime("%H:%M"))


def _pace(c: EntryCandidate, ctx: EntryContext) -> float | None:
    if not c.trading_value or not c.avg_daily_value_20d or c.avg_daily_value_20d <= 0:
        return None
    return float(c.trading_value) / (float(c.avg_daily_value_20d) * ctx.elapsed_ratio)


def _g1(c: EntryCandidate, ctx: EntryContext, cfg: EntryConfig) -> dict[str, Any]:
    if cfg.entry_value_mode == "off":
        return _g("off")
    pace = _pace(c, ctx)
    detail = {"trading_value": c.trading_value, "pace": (round(pace, 3) if pace is not None else None),
              "min_trading_value": cfg.entry_min_trading_value_krw,
              "min_pace": cfg.entry_min_value_pace,
              "age_sec": round(c.snapshot_age_sec, 1)}
    if cfg.entry_value_mode == "score":
        return _g("score", **detail)
    if c.snapshot_age_sec > cfg.entry_rank_max_age_sec or c.trading_value is None:
        return _g("fail", ENTRY_VALUE_STALE, **detail)
    if float(c.trading_value) >= cfg.entry_min_trading_value_krw:
        return _g("pass", basis="absolute", **detail)
    if pace is not None and pace >= cfg.entry_min_value_pace:
        return _g("pass", basis="pace", **detail)
    return _g("fail", ENTRY_LOW_TRADING_VALUE, **detail)


def _flow(c: EntryCandidate, ctx: EntryContext, cfg: EntryConfig) -> dict[str, Any]:
    tv = float(c.trading_value) if c.trading_value and c.trading_value > 0 else None
    prog_ratio = inst_ratio = None
    if tv and c.program_net_buy_qty is not None and ctx.program_available != "UNAVAILABLE":
        prog_ratio = float(c.program_net_buy_qty) * c.price / tv
    if tv and c.institution_net_buy_qty is not None:
        inst_ratio = float(c.institution_net_buy_qty) * c.price / tv
    prog_ok = prog_ratio is not None and c.program_net_buy_qty > 0 and prog_ratio >= cfg.entry_flow_min_ratio
    inst_ok = inst_ratio is not None and c.institution_net_buy_qty > 0 and inst_ratio >= INSTITUTION_MIN_RATIO
    confirmed = bool(prog_ok or inst_ok)
    selling = (prog_ratio is not None and inst_ratio is not None
               and prog_ratio <= -FLOW_SELLING_RATIO and inst_ratio <= -FLOW_SELLING_RATIO)
    strength = 0.0
    if confirmed:
        best = max(r for r, ok in ((prog_ratio, prog_ok), (inst_ratio, inst_ok)) if ok)
        strength = max(0.0, min(1.0, best / FLOW_FULL_SCORE_AT))
    return {
        "program_ratio": (round(prog_ratio, 4) if prog_ratio is not None else None),
        "institution_ratio": (round(inst_ratio, 4) if inst_ratio is not None else None),
        "foreign_net_buy_qty": c.foreign_net_buy_qty,   # 로그 전용 (판단 미사용)
        "has_data": prog_ratio is not None or inst_ratio is not None,
        "confirmed": confirmed, "selling": selling, "strength": strength,
    }


def _g2(c: EntryCandidate, ctx: EntryContext, cfg: EntryConfig, fl: dict[str, Any]) -> dict[str, Any]:
    mode = cfg.entry_flow_mode
    if mode == "off":
        return _g("off", **fl)
    if not fl["has_data"]:
        if cfg.entry_flow_require_data:
            return _g("fail", ENTRY_FLOW_DATA_UNAVAILABLE, **fl)
        return _g("skip", ENTRY_FLOW_DATA_UNAVAILABLE, **fl)
    if mode == "score":
        if fl["selling"]:
            return _g("fail", ENTRY_FLOW_SELLING, **fl)
        return _g("score", **fl)
    # gate
    if not fl["confirmed"]:
        return _g("fail", ENTRY_NO_FLOW_CONFIRM, **fl)
    return _g("pass", **fl)


def _g3(c: EntryCandidate, ctx: EntryContext, cfg: EntryConfig) -> dict[str, Any]:
    if cfg.entry_gap_mode == "off":
        return _g("off")
    if not c.prev_close or not c.open_price or c.prev_close <= 0:
        return _g("skip", gap=None)
    gap = (float(c.open_price) - float(c.prev_close)) / float(c.prev_close)
    if gap < cfg.entry_gap_threshold:
        return _g("pass", gap=round(gap, 4), gapped=False)
    d = {"gap": round(gap, 4), "gapped": True,
         "minutes_since_open": round(ctx.minutes_since_open, 1),
         "observe_min": cfg.entry_gap_observe_min}
    if ctx.minutes_since_open < cfg.entry_gap_observe_min:
        return _g("fail", ENTRY_GAP_OBSERVING, **d)
    floor = float(c.prev_close) * (1.0 + gap * cfg.entry_gap_max_fill)
    failed: list[str] = []
    if c.low is None or float(c.low) < floor:
        failed.append("gap_filled")
    if c.price < float(c.open_price):
        failed.append("below_open")
    if c.vwap is not None and c.vwap > 0 and c.price < float(c.vwap):
        failed.append("below_vwap")
    d.update({"low_floor": round(floor, 2), "low": c.low, "vwap": c.vwap})
    if failed:
        return _g("fail", ENTRY_GAP_NOT_HELD, failed=failed, **d)
    return _g("pass", **d)


def _g4(c: EntryCandidate, ctx: EntryContext, cfg: EntryConfig) -> dict[str, Any]:
    if cfg.entry_chase_mode == "off":
        return _g("off")
    hits: list[str] = []
    ext = None
    if c.vwap and c.vwap > 0:
        ext = (c.price - float(c.vwap)) / float(c.vwap)
        if ext > cfg.entry_max_vwap_extension:
            hits.append("vwap_extension")
    dc = day_change_of(c)
    if dc is not None and dc >= cfg.entry_max_day_change:
        hits.append("day_change")
    room = None
    if c.prev_close and c.prev_close > 0:
        limit_up = float(c.prev_close) * (1.0 + LIMIT_UP_RATE)
        room = (limit_up - c.price) / float(c.prev_close)
        if room < LIMIT_UP_MIN_ROOM:
            hits.append("near_limit_up")
    d = {"vwap_extension": (round(ext, 4) if ext is not None else None),
         "day_change": (round(dc, 4) if dc is not None else None),
         "limit_up_room": (round(room, 4) if room is not None else None)}
    if hits:
        return _g("fail", ENTRY_CHASE_BLOCKED, conditions=hits, **d)
    return _g("pass", **d)


def _theme_ok(c: EntryCandidate, ctx: EntryContext) -> bool:
    return bool(c.primary_theme) and c.primary_theme in ctx.leading_themes \
        and bool(ctx.theme_leader_up.get(c.primary_theme))


def _g5(c: EntryCandidate, ctx: EntryContext, cfg: EntryConfig) -> dict[str, Any]:
    mode = cfg.entry_theme_mode
    if mode == "off":
        return _g("off")
    ok = _theme_ok(c, ctx)
    d = {"theme": c.primary_theme, "leading": c.primary_theme in ctx.leading_themes,
         "leader_up": bool(ctx.theme_leader_up.get(c.primary_theme)), "bonus": ok}
    if mode == "gate" and not ok:
        return _g("fail", ENTRY_THEME_NOT_LEADING, **d)
    return _g("pass" if mode == "gate" else "score", **d)


def _g6(c: EntryCandidate, ctx: EntryContext, cfg: EntryConfig) -> dict[str, Any]:
    if cfg.entry_leveraged_mode == "off":
        return _g("off")
    if is_leveraged_name(c.name):
        return _g("fail", ENTRY_LEVERAGED_EXCLUDED, name=c.name)
    return _g("pass")


def rank_score(c: EntryCandidate, ctx: EntryContext, cfg: EntryConfig,
               flow: dict[str, Any] | None = None) -> tuple[float, dict[str, float]]:
    """누구를 먼저 살지만 정한다 — 탈락 기준이 아니다."""
    fl = flow if flow is not None else _flow(c, ctx, cfg)
    pace = _pace(c, ctx)
    parts = {
        "value": float(ctx.value_percentile.get(c.symbol, 0.0)),
        "pace": (min(pace / PACE_FULL_SCORE_AT, 1.0) if pace is not None else 0.0),
        "flow": (fl["strength"] if cfg.entry_flow_mode != "off" else 0.0),
        "theme": (1.0 if (cfg.entry_theme_mode != "off" and _theme_ok(c, ctx)) else 0.0),
    }
    weights = dict(RANK_WEIGHTS)
    if not fl["has_data"] or cfg.entry_flow_mode == "off":
        # 수급 데이터가 없으면 그 가중치를 나머지에 비례 배분.
        w = weights.pop("flow")
        rest = sum(weights.values())
        weights = {k: v + w * v / rest for k, v in weights.items()}
        parts.pop("flow")
    score = sum(weights[k] * parts[k] for k in weights)
    return score, {k: round(v, 4) for k, v in parts.items()}


_ORDER = ("G0", "G6", "G1", "G3", "G4", "G2", "G5")


def evaluate_entry(c: EntryCandidate, ctx: EntryContext, cfg: EntryConfig) -> EntryVerdict:
    """모든 게이트를 평가(화면 표시용)하고 첫 실패 게이트를 reason_code 로."""
    fl = _flow(c, ctx, cfg)
    gates = {
        "G0": _g0(c, ctx, cfg), "G1": _g1(c, ctx, cfg), "G2": _g2(c, ctx, cfg, fl),
        "G3": _g3(c, ctx, cfg), "G4": _g4(c, ctx, cfg), "G5": _g5(c, ctx, cfg),
        "G6": _g6(c, ctx, cfg),
    }
    score, parts = rank_score(c, ctx, cfg, fl)
    first_fail = next((k for k in _ORDER if gates[k]["status"] == "fail"), None)
    notes: list[str] = []
    if not fl["has_data"] and cfg.entry_flow_mode != "off":
        notes.append(ENTRY_FLOW_DATA_UNAVAILABLE)
    detail = {"rank_parts": parts, "flow_status": ctx.flow_status,
              "minutes_since_open": round(ctx.minutes_since_open, 1)}
    if first_fail is not None:
        code = gates[first_fail]["reason_code"]
        detail["gate"] = first_fail
        detail.update(gates[first_fail].get("detail") or {})
        return EntryVerdict(c.symbol, False, code, detail, score, gates, tuple(notes))
    return EntryVerdict(c.symbol, True, ENTRY_OK, detail, score, gates, tuple(notes))


def order_passed(verdicts: Iterable[EntryVerdict]) -> list[EntryVerdict]:
    """통과 후보를 rank_score 내림차순(동점은 종목코드)으로 — 낮은 점수도 버리지 않는다."""
    return sorted((v for v in verdicts if v.passed), key=lambda v: (-v.rank_score, v.symbol))


__all__ = [
    "EntryCandidate", "EntryContext", "EntryVerdict",
    "evaluate_entry", "rank_score", "order_passed", "value_percentiles",
    "leading_themes", "effective_entry_open", "is_leveraged_name", "day_change_of",
    "RANK_WEIGHTS", "ENTRY_REASON_MESSAGES_KO", "ENTRY_REASON_SHORT_KO", "ENTRY_BLOCK_CODES",
    "ENTRY_OK", "ENTRY_OBSERVING", "ENTRY_LOW_TRADING_VALUE", "ENTRY_VALUE_STALE",
    "ENTRY_FLOW_SELLING", "ENTRY_NO_FLOW_CONFIRM", "ENTRY_FLOW_DATA_UNAVAILABLE",
    "ENTRY_GAP_OBSERVING", "ENTRY_GAP_NOT_HELD", "ENTRY_CHASE_BLOCKED",
    "ENTRY_THEME_NOT_LEADING", "ENTRY_LEVERAGED_EXCLUDED",
]
