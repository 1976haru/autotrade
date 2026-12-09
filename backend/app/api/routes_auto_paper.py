"""AI Paper Auto Loop API + Desktop health.

EXE 의 시작/정지/긴급정지 3 버튼이 호출하는 endpoints + desktop launcher 가
polling 하는 health. PAPER/SIMULATION 한정 — live broker / OrderExecutor /
route_order import 0건.

응답은 Secret / API key / 계좌번호 0건. 안전 flag 라벨만 carry.

feat/step2-05-pre-market-gate: `POST /api/auto-paper/start` 는 optional
body `{ pre_market: { start_allowed, verdict, blocking_reasons, warnings } }`
를 받아 `start_allowed=False` 면 409 + blocking_reasons 로 차단. body 가
없으면 (legacy compat) 게이트 건너뜀 — frontend 는 항상 동봉.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.runtime_config import DAILY_BUY_LIMIT_MAX, TOTAL_PAPER_BUDGET_MAX
from app.db.session import get_db

from app.auto_paper.loop import (
    LoopAlreadyRunningError,
    LoopBlockedError,
    LoopNotRunningError,
    LoopPreMarketBlockedError,
    PreMarketSummary,
    get_auto_paper_loop,
)
from app.auto_paper.ledger import get_ledger
from app.auto_paper.paper_auto_mode import resolve_paper_auto_mode
from app.auto_paper.events import DecisionAction
from app.auto_paper.decisions import (
    AIRecommendationInput,
    process_ai_recommendation,
)
from app.auto_paper.capital_config import (
    ALLOWED_MAX_CONCURRENT_POSITIONS,
    ALLOWED_PAPER_INITIAL_CASH,
    ALLOWED_PER_SYMBOL_MAX_KRW,
    ALLOWED_PER_SYMBOL_MAX_PCT,
    InvalidMaxConcurrentPositionsError,
    InvalidPaperCapitalError,
    InvalidPerSymbolAllocationError,
    PerSymbolAllocationMode,
    get_paper_capital_config,
    set_max_concurrent_positions,
    set_paper_capital_config,
    set_per_symbol_allocation,
)
from app.auto_paper.concurrent_positions_guard import (
    check_concurrent_buy_allowed,
)
from app.auto_paper.affordability_check import (
    check_paper_affordability,
)
from app.auto_paper.min_lot_check import (
    compute_paper_affordable_lot,
    validate_paper_min_lot,
)
from app.auto_paper.affordability import (
    DEFAULT_HIGH_PRICE_POLICY,
    HighPricePolicy,
    evaluate_buy_price_safety,
    evaluate_high_price,
)
from app.market.freshness import (
    DEFAULT_MAX_AGE_SECONDS as PRICE_DEFAULT_MAX_AGE_SECONDS,
    DEFAULT_MAX_CHANGE_PCT as PRICE_DEFAULT_MAX_CHANGE_PCT,
    check_price_freshness,
)
from app.auto_paper.capital_state import (
    check_buy_cash_sufficient,
    check_duplicate_position_buy,
    get_capital_state,
)
from app.agents.risk_profile import (
    DEFAULT_RISK_PROFILE,
    RiskProfile,
    capital_allocation_for,
    list_capital_allocations,
)
from app.risk.loss_limits import (
    DEFAULT_DAILY_BUY_LIMIT_KRW,
    check_daily_buy_limit,
)
from app.risk.position_limits import (
    DEFAULT_MAX_SYMBOL_WEIGHT_PCT,
    check_symbol_weight_limit,
)
from app.auto_paper.capital_config import (
    DEFAULT_ALLOW_ADDITIONAL_BUY,
    DEFAULT_ALLOW_AVERAGING_DOWN,
    DEFAULT_ALLOW_PYRAMIDING,
    resolve_additional_buy_policy,
    resolve_daily_buy_limit,
    resolve_symbol_weight_limit_pct,
)
from app.auto_paper.additional_buy_policy import (
    resolve_capital_allocation_policy,
)
from app.auto_paper.position_sizer import (
    QuantityByPriceVerdict,
    compute_paper_quantity_by_price,
)
from app.core.config import get_settings


router = APIRouter(tags=["auto-paper"])


@router.get("/desktop/health")
def desktop_health() -> dict:
    """EXE launcher 가 connectivity 확인용으로 호출. Secret 0건."""
    settings = get_settings()
    loop = get_auto_paper_loop()
    return {
        "ok": True,
        "app": settings.app_name,
        "env": settings.app_env,
        "default_mode": settings.default_mode.value,
        "safety_flags": {
            "enable_live_trading":         settings.enable_live_trading,
            "enable_ai_execution":         settings.enable_ai_execution,
            "enable_futures_live_trading": settings.enable_futures_live_trading,
            "kis_is_paper":                settings.kis_is_paper,
        },
        "auto_paper": loop.status().to_dict(),
        "advisory_only": True,
    }


_AP = APIRouter(prefix="/auto-paper", tags=["auto-paper"])


# ─────────────────────────────────────────────────────────────────────
# Pre-market gate payload schema
# ─────────────────────────────────────────────────────────────────────


class _PreMarketBody(BaseModel):
    """Pre-market checklist 결과의 compact carry — frontend → start 호출.

    full `PreMarketCheckResult` 의 부분집합. `app.governance.pre_market_check`
    와 결합도 분리.
    """
    start_allowed:    bool       = Field(..., description="False 면 start() 차단")
    verdict:          str        = Field(
        default="",
        description="READY_TO_START / WARN_BUT_START_ALLOWED / DO_NOT_START",
    )
    blocking_reasons: list[str]  = Field(default_factory=list)
    warnings:         list[str]  = Field(default_factory=list)


class _PaperCapitalSettingsBody(BaseModel):
    """P-15: Paper 자금 설정 carry — *advisory*.

    frontend `usePaperCapitalSettings` 의 snake_case payload. backend 는 본
    값을 *수신* + audit / status 에 carry만 하며, 기존 in-memory
    `capital_config` (`P-01` / `P-02` / `P-03` 의 strict 옵션) 정책은 *변경
    하지 않는다*. 즉:
        - 입력 값을 *그대로 사용* 하지 않고
        - 정책 위반 여부는 별도 검증 endpoint (`/paper-capital-settings/validate`) 에서
        - loop 실 동작은 기존 capital_config 가 책임 — 본 PR 은 *carry / 검증* 만.

    모든 필드는 *Paper 정책 입력값* 일 뿐 실거래 한도가 아님.
    """

    total_paper_capital:    int   | None = Field(None, ge=1, le=TOTAL_PAPER_BUDGET_MAX)
    per_symbol_allocation:  int   | None = Field(None, ge=1, le=2_000_000)
    max_positions:          int   | None = Field(None, ge=1, le=10)
    max_daily_buy_amount:   int   | None = Field(None, ge=1, le=DAILY_BUY_LIMIT_MAX)
    max_symbol_weight_pct:  float | None = Field(None, gt=0, le=1)
    allow_additional_buy:   bool  | None = Field(None)
    # AI 운용 성향 — CONSERVATIVE/BALANCED/AGGRESSIVE. 소문자/한국어/별칭/None
    # 모두 backend RiskProfile 로 정규화(실패값 없이 항상 유효 enum, default
    # BALANCED). *실거래 권한과 무관* — AGGRESSIVE 도 is_live_authorization=False.
    risk_profile:           Optional[str]  = Field(None)


class _StartBody(BaseModel):
    """`POST /auto-paper/start` body. 모두 optional — body 없이도 호출 가능."""
    pre_market:        Optional[_PreMarketBody]              = None
    risk_profile:      Optional[str]                         = None
    # P-15: Paper 자금 설정 advisory carry. broker 호출 / 안전 flag 변경
    # 0건 — frontend → backend audit / status 전달용.
    capital_settings:  Optional[_PaperCapitalSettingsBody]   = None


class _PaperSessionApprovalBody(BaseModel):
    target_date: str
    explicit_ack: bool = False
    actor: str = Field(default="", min_length=1, max_length=128)
    confirmed_daily_buy_krw: int | None = None
    confirmed_total_budget_krw: int | None = None


def _one_click_risk_dependency():
    # Late import preserves the existing routes_auto_paper import topology.
    from app.api.deps import get_risk_manager
    return get_risk_manager()


@_AP.get("/paper-session-approval")
def get_paper_session_approval(db=Depends(get_db)) -> dict:
    from app.kis_paper.one_click_session import load_approval, public_status
    return public_status(load_approval(db))


@_AP.post("/paper-session-approval")
def post_paper_session_approval(
    body: _PaperSessionApprovalBody,
    db=Depends(get_db),
    risk=Depends(_one_click_risk_dependency),
    x_autotrade_desktop_auth: str | None = Header(default=None),
) -> dict:
    """Desktop-session authenticated, one-trading-day PAPER authorization.

    The browser cannot call this successfully: the bearer value exists only in
    the Tauri process and sidecar environment.  Cancellation is always false.
    """
    from app.kis_paper.one_click_session import (
        create_approval, desktop_token_valid, public_status,
    )
    if not desktop_token_valid(x_autotrade_desktop_auth):
        raise HTTPException(status_code=401, detail="DESKTOP_SESSION_AUTH_REQUIRED")
    try:
        record = create_approval(
            db=db, settings=get_settings(), risk=risk, target_date=body.target_date,
            actor=body.actor, explicit_ack=body.explicit_ack,
            confirmed_daily_buy_krw=body.confirmed_daily_buy_krw,
            confirmed_total_budget_krw=body.confirmed_total_budget_krw,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return public_status(record)


@_AP.get("/status")
def get_status() -> dict:
    return get_auto_paper_loop().status().to_dict()


@_AP.post("/start")
def post_start(body: _StartBody | None = None) -> dict:
    """자동 시작.

    feat/step2-05-pre-market-gate: `body.pre_market.start_allowed=False` 면
    `409 Conflict` + detail.blocking_reasons 로 차단. blocking_reasons 는
    Secret 0건 (pre_market_check 모듈이 라벨만 emit). frontend 가 표시.
    """
    loop = get_auto_paper_loop()
    pm: PreMarketSummary | None = None
    if body is not None and body.pre_market is not None:
        pm = PreMarketSummary(
            start_allowed=body.pre_market.start_allowed,
            verdict=body.pre_market.verdict,
            blocking_reasons=list(body.pre_market.blocking_reasons),
            warnings=list(body.pre_market.warnings),
        )
    # P2: 장 마감 후/휴장일 — 다음 거래일 승인이 있으면 그날까지 대기(arming).
    armed_for = None
    try:
        from app.kis_paper.one_click_session import armed_session_date
        armed_for = armed_session_date(get_settings())
    except Exception:  # noqa: BLE001 — 판단 실패 시 기존 phase 규칙 (대기 없음).
        armed_for = None
    try:
        snap = loop.start(pre_market=pm, armed_for=armed_for)
    except LoopPreMarketBlockedError as e:
        # Pre-market BLOCK — 차단 사유 구조화 응답.
        raise HTTPException(
            status_code=409,
            detail={
                "error":            "pre_market_blocked",
                "message":          str(e),
                "verdict":          e.verdict,
                "blocking_reasons": e.blocking_reasons,
            },
        )
    except LoopAlreadyRunningError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except LoopBlockedError as e:
        # EMERGENCY_STOP 상태에서 start() 차단 — 운영자가 reset() 호출 후
        # 재시도해야 함. 409 Conflict 로 표현 (이미 다른 상태에 잠겨 있음).
        raise HTTPException(status_code=409, detail=str(e))
    out = snap.to_dict()
    # INTRADAY-FLAT-BY-CLOSE-V1: 14:30 이후 Start — 루프는 시작(보유 청산 관리 계속)
    #   하되 신규 BUY 는 불가임을 서버 시계 기준으로 함께 알린다 (시간/달력 판단 —
    #   직전일 EOD 사고 차단 포함 상세는 GET /api/kis-paper/eod/status).
    try:
        from datetime import datetime as _dt, timezone as _tz
        from app.scheduler.intraday_session import IntradayPolicy, buy_reason_message_ko
        _ok, _code = IntradayPolicy.from_settings(get_settings()).buy_entry_decision(
            _dt.now(_tz.utc))
        out["intraday_buy_allowed"] = bool(_ok)
        out["intraday_buy_reason_code"] = _code
        out["intraday_buy_reason_message"] = buy_reason_message_ko(_code)
    except Exception:  # noqa: BLE001 — 표시용, 시작 자체엔 영향 없음.
        pass
    # P1-A: 실제로 KIS 모의주문이 나갈 수 있는 모드인지 + 차단 사유 (추가 필드).
    try:
        from app.kis_paper.one_click_session import (
            effective_session_settings, order_path_blockers,
        )
        _settings = get_settings()
        out["order_mode"] = resolve_paper_auto_mode(
            effective_session_settings(_settings)).mode
        out["order_blockers"] = order_path_blockers(_settings)
    except Exception:  # noqa: BLE001 — fail closed 표시.
        out["order_mode"] = "VIRTUAL_ONLY"
        out["order_blockers"] = ["ORDER_MODE_UNAVAILABLE"]
    return out


@_AP.get("/next-trading-day")
def get_next_trading_day() -> dict:
    """KRX 달력 기준 승인 대상 거래일 (오늘 장 마감 전이면 오늘). read-only."""
    from datetime import datetime as _dt, timezone as _tz
    from app.kis_paper.one_click_session import KST as _KST, _calendar_for
    from app.scheduler.intraday_session import next_trading_day
    now = _dt.now(_tz.utc)
    target = next_trading_day(now, calendar=_calendar_for(get_settings()))
    today = now.astimezone(_KST).date()
    return {
        "today": today.isoformat(),
        "target_date": target.isoformat(),
        "is_today": target == today,
        "weekday": target.weekday(),
    }


@_AP.post("/stop")
def post_stop() -> dict:
    loop = get_auto_paper_loop()
    try:
        snap = loop.stop()
    except LoopNotRunningError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return snap.to_dict()


_ap_log = logging.getLogger("autotrade.auto_paper.routes")


@_AP.post("/emergency-stop")
def post_emergency_stop(db=Depends(get_db)) -> dict:
    snap = get_auto_paper_loop().emergency_stop()
    out = snap.to_dict()
    # 대기/진행 중 승인 세션을 승인 파일 + 운영 DB 에 BLOCKED 로 영속 저장 —
    #   재시작 후에도 복원·주문 불가 (새 명시적 승인 필요). 이 프로세스는 즉시 fail-closed.
    from app.kis_paper.one_click_session import (
        EmergencyBlockPersistError, block_session_for_emergency,
    )
    try:
        result = block_session_for_emergency(db)
        out["session_block"] = result
        out["session_block_persisted"] = bool(result.get("file") or result.get("db"))
        if result.get("blocked") and not (result.get("file") and result.get("db")):
            _ap_log.error("[auto-paper] emergency session block partially persisted: %s",
                          result.get("errors"))
    except EmergencyBlockPersistError as exc:
        _ap_log.critical("[auto-paper] emergency session block NOT persisted (%s) - "
                         "this process stays blocked; restart may restore the session", exc)
        out["session_block"] = {"blocked": True, "file": False, "db": False,
                                "errors": str(exc).split(",")}
        out["session_block_persisted"] = False
    except Exception as exc:  # noqa: BLE001 — 프로세스 차단은 이미 적용됨.
        _ap_log.critical("[auto-paper] emergency session block failed: %s",
                         type(exc).__name__)
        out["session_block"] = {"blocked": True, "file": False, "db": False,
                                "errors": [type(exc).__name__]}
        out["session_block_persisted"] = False
    return out


@_AP.post("/reset")
def post_reset() -> dict:
    return get_auto_paper_loop().reset().to_dict()


# ─────────────────────────────────────────────────────────────────────────────
# #2-09: Paper Auto Loop ledger (read-only)
# ─────────────────────────────────────────────────────────────────────────────


def _serialize_ledger_response(
    *,
    limit:    int            = 50,
    state:    str | None     = None,
    strategy: str | None     = None,
    symbol:   str | None     = None,
    action:   str | None     = None,
) -> dict:
    """단일 직렬화 — `/ledger` 와 `/events` alias 가 공유."""
    ledger = get_ledger()
    # decision_action filter — enum 값 검증.
    action_enum: DecisionAction | None = None
    if action is not None:
        try:
            action_enum = DecisionAction(action.upper())
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"invalid decision_action: {action!r}",
            )
    if any(v is not None for v in (state, strategy, symbol, action_enum)):
        events = ledger.filter_by(
            loop_state=state, strategy=strategy, symbol=symbol,
            decision_action=action_enum,
        )
        events = events[-max(1, int(limit)):]
    else:
        events = ledger.recent(limit=max(1, int(limit)))
    return {
        "is_order_signal":        False,
        "auto_apply_allowed":     False,
        "is_live_authorization":  False,
        "advisory_disclaimer": (
            "Paper Auto Loop 의 advisory ledger — Paper 가상 체결 / AI 판단만 "
            "기록. 실 broker 호출 0건."
        ),
        "events":      [e.to_dict() for e in events],
        "event_count": len(events),
        "stats":       ledger.stats(),
        "filters": {
            "limit":    int(limit),
            "state":    state,
            "strategy": strategy,
            "symbol":   symbol,
            "action":   action,
        },
    }


@_AP.get("/ledger")
def get_ledger_endpoint(
    limit:    int            = 50,
    state:    str | None     = None,
    strategy: str | None     = None,
    symbol:   str | None     = None,
    action:   str | None     = None,
) -> dict:
    """Paper Auto Loop ledger — 최근 event read-only.

    응답 invariant: `is_order_signal=False` / `auto_apply_allowed=False` /
    `is_live_authorization=False` carry. Secret / API key / 계좌번호 필드 0건.
    """
    return _serialize_ledger_response(
        limit=limit, state=state, strategy=strategy, symbol=symbol, action=action,
    )


@_AP.get("/events")
def get_events_endpoint(
    limit:    int            = 50,
    state:    str | None     = None,
    strategy: str | None     = None,
    symbol:   str | None     = None,
    action:   str | None     = None,
) -> dict:
    """ledger alias — 운영자 친화 두 번째 경로 (`/events`)."""
    return _serialize_ledger_response(
        limit=limit, state=state, strategy=strategy, symbol=symbol, action=action,
    )


# ─────────────────────────────────────────────────────────────────────────────
# P-17: 매수 불가 사유 집계 (read-only, 표시 전용 — 실제 매수 로직 0건)
# ─────────────────────────────────────────────────────────────────────────────


def _today_utc_iso_date() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).date().isoformat()


@_AP.get("/blocked-reasons/today")
def get_blocked_reasons_today(
    limit: int = 10,
    all_events: bool = False,
) -> dict:
    """오늘 매수 불가 사유 집계 — 기존 ledger event 를 read-only 로 분석.

    "왜 안 샀는지" 를 사용자에게 설명하는 *표시 전용* endpoint. 실제 매수 로직을
    열지 않으며 broker / OrderExecutor 호출 0건, audit row 0건, DB write 0건.
    응답 invariant: `is_order_signal=False` / `auto_apply_allowed=False` /
    `is_live_authorization=False`. Secret / API key / 계좌번호 필드 0건.

    `all_events=true` 면 ledger 전체(capacity 내), 아니면 오늘(UTC) event 만.
    """
    from app.auto_paper.blocked_reasons import summarize_blocked_reasons

    events = [e.to_dict() for e in get_ledger().all_events()]
    if not all_events:
        today = _today_utc_iso_date()
        events = [
            e for e in events
            if str(e.get("timestamp") or "").startswith(today)
        ]
    summary = summarize_blocked_reasons(events, limit=max(1, int(limit)))
    return {
        **summary.to_dict(),
        "advisory_disclaimer": (
            "AI Paper / AutoPaperLoop 가 매수하지 *않은* 사유 요약 — 표시 전용. "
            "실제 매수 로직 / broker 호출 0건."
        ),
        "scope": "today" if not all_events else "all",
    }


@_AP.get("/no-trade-reasons/today")
def get_no_trade_reasons_today(
    limit: int = 10,
    all_events: bool = False,
) -> dict:
    """오늘 *거래 없음* 사유 집계 — 기존 ledger event 를 read-only 로 분석 (3-09).

    "왜 거래가 없었는지" 를 사용자에게 설명하는 *표시 전용* endpoint — 정상
    HOLD / 신호 없음 / 데이터 없음 / 장 시간 외 / 차단까지 모두 포함해
    "시스템이 멈춘 것인지, 조건이 없어서 쉰 것인지" 를 구분 가능하게 한다.
    실제 매수/매도 로직을 열지 않으며 broker / OrderExecutor 호출 0건,
    audit row 0건, DB write 0건. 응답 invariant: `is_order_signal=False` /
    `auto_apply_allowed=False` / `is_live_authorization=False` /
    `contains_secret=False`. Secret / API key / 계좌번호 필드 0건.

    `all_events=true` 면 ledger 전체(capacity 내), 아니면 오늘(UTC) event 만.
    """
    from app.auto_paper.no_trade_reasons import summarize_no_trade_reasons

    events = [e.to_dict() for e in get_ledger().all_events()]
    if not all_events:
        today = _today_utc_iso_date()
        events = [
            e for e in events
            if str(e.get("timestamp") or "").startswith(today)
        ]
    summary = summarize_no_trade_reasons(events, limit=max(1, int(limit)))
    return {
        **summary.to_dict(),
        "advisory_disclaimer": (
            "AutoPaperLoop 가 *거래하지 않은* cycle 의 사유 요약 — 표시 전용. "
            "거래 없음은 오류가 아닐 수 있습니다. broker 호출 0건, 실거래 아님."
        ),
        "scope": "today" if not all_events else "all",
    }


# ─────────────────────────────────────────────────────────────────────────────
# #2-10: AI Paper 자동매수/매도 skeleton — tick + decision/latest
# ─────────────────────────────────────────────────────────────────────────────


class _AIRecommendationBody(BaseModel):
    """단일 AI advisory recommendation 입력 (paper-only — broker 호출 0건)."""
    strategy:         str
    symbol:           str
    direction:        str                         # "BUY" / "SELL" / "EXIT" / "HOLD" / "NO_OP"
    reason:           str
    confidence:       Optional[float]             = None
    risk_flags:       Optional[list[str]]         = None
    params:           Optional[dict]              = None
    current_position: int                         = 0
    # 캘러가 metadata 에 secret 패턴 넣으면 ledger 가 거부 (SecretInLedgerError → 400).
    metadata:         Optional[dict]              = None


class _TickBody(BaseModel):
    """`POST /tick` 입력 — N 개 recommendation 일괄 처리."""
    recommendations:    list[_AIRecommendationBody]
    virtual_trade_size: int                         = 1
    auto_fill:          bool                        = True


@_AP.post("/tick")
def post_tick(body: _TickBody) -> dict:
    """AI advisory recommendation 일괄 처리 → Paper ledger 기록.

    *Paper 전용* — 실 broker 호출 0건. 본 endpoint 가 호출하는 모든 흐름:
    - `convert_to_paper_decision()` — dataclass 변환만
    - `record_paper_event()` — in-memory ledger append

    loop_state 는 항상 현재 loop 의 state 를 사용 (caller 가 별도 주입 불가) —
    `RUNNING` 이 아닐 때 BUY/SELL/EXIT 시도 시 ledger 가 거부 (`LedgerStateError`
    → 409).
    """
    loop = get_auto_paper_loop()
    state = loop.status().state

    decisions_out: list[dict] = []
    errors_out:    list[dict] = []
    for r in body.recommendations:
        try:
            rec = AIRecommendationInput(
                strategy=r.strategy,
                symbol=r.symbol,
                direction=r.direction,
                reason=r.reason,
                confidence=r.confidence,
                risk_flags=list(r.risk_flags or []),
                params=dict(r.params or {}),
                current_position=int(r.current_position),
                metadata=dict(r.metadata or {}),
            )
        except ValueError as e:
            errors_out.append({
                "strategy":   r.strategy,
                "symbol":     r.symbol,
                "direction":  r.direction,
                "error":      f"invalid_input: {e}",
            })
            continue
        try:
            decision, _event = process_ai_recommendation(
                rec,
                loop_state=state,
                virtual_trade_size=int(body.virtual_trade_size),
                auto_fill=bool(body.auto_fill),
                record=True,
            )
            decisions_out.append(decision.to_dict())
        except Exception as e:   # noqa: BLE001 — ledger guards (state / secret) 둘 다 포함.
            errors_out.append({
                "strategy":   r.strategy,
                "symbol":     r.symbol,
                "direction":  r.direction,
                "error":      f"{type(e).__name__}: {e}",
            })

    return {
        "is_order_signal":        False,
        "auto_apply_allowed":     False,
        "is_live_authorization":  False,
        "advisory_disclaimer": (
            "AI Paper 자동매수/매도 skeleton — Paper 가상 체결만, 실 broker 호출 0건."
        ),
        "loop_state":    state,
        "decision_count": len(decisions_out),
        "decisions":     decisions_out,
        "error_count":   len(errors_out),
        "errors":        errors_out,
    }


@_AP.get("/decision/latest")
def get_latest_decision() -> dict:
    """가장 최근 ledger event 단일 반환 — 운영자 카드용."""
    events = get_ledger().recent(limit=1)
    latest = events[-1].to_dict() if events else None
    return {
        "is_order_signal":        False,
        "auto_apply_allowed":     False,
        "is_live_authorization":  False,
        "advisory_disclaimer": (
            "최근 AI Paper 판단 — advisory, 실 broker 호출 0건."
        ),
        "has_decision": latest is not None,
        "decision":     latest,
    }


# ─────────────────────────────────────────────────────────────────────────────
# #PaperCandidateWire: 최종 Paper 후보 ↔ Auto Paper Loop 승인 endpoint.
# ─────────────────────────────────────────────────────────────────────────────


from app.auto_paper.candidate_registry import (   # noqa: E402
    ApprovalBlockedError,
    CandidateNotFoundError,
    get_candidate_registry,
)


class _ApprovalBody(BaseModel):
    approved_by:  str
    note:         Optional[str] = None


class _RejectBody(BaseModel):
    rejected_by:  str
    note:         Optional[str] = None


@_AP.get("/candidates")
def get_candidates() -> dict:
    """등록된 모든 Paper 후보 + readiness 상태 — *read-only*.

    `recommended_for_paper=True` 라도 `requires_operator_approval=True` 영구
    — 본 endpoint 가 반환하는 어떤 후보도 자동으로 사용되지 않는다.
    """
    return get_candidate_registry().to_dict()


@_AP.post("/candidates/{candidate_id}/approve-paper")
def approve_candidate(candidate_id: str, body: _ApprovalBody) -> dict:
    """후보를 *Paper* 용으로 승인 — 위험 라벨 carry 시 차단.

    승인된 후보는 active_candidate 로 사용 가능하지만 실거래로 이어지지 않는다
    — `is_live_authorization=False` 영구.
    """
    try:
        m = get_candidate_registry().approve(
            candidate_id, body.approved_by, body.note,
        )
    except CandidateNotFoundError as e:
        raise HTTPException(404, detail={
            "error": "candidate_not_found",
            "candidate_id": candidate_id,
            "message": str(e),
        })
    except ApprovalBlockedError as e:
        raise HTTPException(409, detail={
            "error": "approval_blocked_risk",
            "candidate_id": candidate_id,
            "message": str(e),
        })
    except RuntimeError as e:
        raise HTTPException(409, detail={
            "error": "approval_state_conflict",
            "candidate_id": candidate_id,
            "message": str(e),
        })
    return {
        "candidate":             m.to_dict(),
        "is_order_signal":       False,
        "auto_apply_allowed":    False,
        "is_live_authorization": False,
        "advisory_disclaimer": (
            "승인된 후보는 Paper Auto Loop input 으로 사용 가능 — 실거래 활성화는 "
            "별도 Live Manual Gate / Live Activation PR 후에만."
        ),
    }


@_AP.post("/candidates/{candidate_id}/reject")
def reject_candidate(candidate_id: str, body: _RejectBody) -> dict:
    try:
        m = get_candidate_registry().reject(
            candidate_id, body.rejected_by, body.note,
        )
    except CandidateNotFoundError as e:
        raise HTTPException(404, detail={
            "error": "candidate_not_found",
            "candidate_id": candidate_id,
            "message": str(e),
        })
    except RuntimeError as e:
        raise HTTPException(409, detail={
            "error": "reject_state_conflict",
            "candidate_id": candidate_id,
            "message": str(e),
        })
    return {
        "candidate":             m.to_dict(),
        "is_order_signal":       False,
        "auto_apply_allowed":    False,
        "is_live_authorization": False,
    }


@_AP.get("/active-candidate")
def get_active_candidate() -> dict:
    """현재 active_candidate — 없으면 has_active=False."""
    reg = get_candidate_registry()
    active = reg.active_candidate()
    return {
        "has_active":            active is not None,
        "readiness_state":       reg.readiness_state().value,
        "active":                active.to_dict() if active else None,
        "is_order_signal":       False,
        "auto_apply_allowed":    False,
        "is_live_authorization": False,
    }


# ============================================================================
# P-01: Paper 시드머니 설정 endpoints (in-memory; P-16 에서 영구화)
# ============================================================================


class _PaperCapitalBody(BaseModel):
    """`POST /auto-paper/capital-config` 입력 — 시드머니 변경.

    `fallback_to_default=False` (기본) — 허용되지 않은 값은 400 으로 거부.
    `True` — 허용되지 않은 값을 받으면 default 로 fallback 하고 응답에
    `fallback_used=True` carry (silent 가 아닌 *명시* 알림).
    """

    initial_cash:        int  = Field(..., le=10_000_000, description="PAPER 운용 예산 최대 10,000,000 KRW")
    fallback_to_default: bool = Field(False, description="True 면 비허용 값을 default 로 대체")


@_AP.get("/capital-config")
def get_capital_config_endpoint() -> dict:
    """현재 Paper 시드머니 설정 (read-only).

    P-01 시점 in-memory store — 프로세스 재시작 시 default (10,000,000) 로
    복귀. 영구 저장은 P-16 에서 별도 PR.
    """
    cfg = get_paper_capital_config()
    # U4 + R1: 화면 SSOT — 실행이 *실제로 강제*하는 실효값(런타임 오버라이드 > env).
    #   히어로 '설정 종목 수'/'종목당 투자금' 과 런타임 설정 카드가 *동일 소스*를
    #   보도록 runtime_config 의 effective getter 를 사용(같은 화면 두 숫자 불일치 방지).
    from app.core.runtime_config import (
        effective_daily_buy_limit,
        effective_max_concurrent_positions,
        effective_per_stock_budget,
        effective_total_paper_budget,
    )
    effective_positions = int(effective_max_concurrent_positions())
    effective_symbol_budget = int(effective_per_stock_budget())
    effective_total_budget = int(effective_total_paper_budget())
    return {
        **cfg.to_dict(),
        "initial_cash": effective_total_budget,
        # The V2.4 internal PAPER exposure budget is capped at 10M. Do not
        # offer larger simulator seed presets that the execution policy will
        # never permit and the save endpoint cannot accept.
        "allowed_initial_cash_options": [10_000_000],
        "effective_total_budget_krw": effective_total_budget,
        "daily_buy_limit_krw": int(effective_daily_buy_limit()),
        "per_symbol_mode": "FIXED_KRW",
        "per_symbol_max_krw": effective_symbol_budget,
        "effective_per_symbol_cap_krw": effective_symbol_budget,
        "allowed_per_symbol_max_krw_options": list(ALLOWED_PER_SYMBOL_MAX_KRW),
        "max_concurrent_positions": effective_positions,
        "effective_max_concurrent_positions": effective_positions,
        "effective_per_symbol_notional_krw": effective_symbol_budget,
        # P-20: Paper capital ↔ Live capital 분리 안전 flag (read-only).
        "is_paper_capital":             True,
        "is_live_capital":              False,
        "is_live_authorization":        False,
        "is_order_signal":              False,
        "paper_capital_not_live_capital": True,
        "warning_message":              "Paper 자금 설정은 실전 주문 한도가 아닙니다.",
        # 사용자 안내 — UI 가 그대로 표시 가능.
        "notice": (
            "Paper 시드머니는 *모의매매 전용* 이며 실전 계좌와 무관합니다. "
            "어떤 broker / 실거래 API 와도 결합되지 않습니다. 실전 주문에는 "
            "별도 Live 자금 검토가 필요합니다."
        ),
    }


@_AP.post("/capital-config")
def set_capital_config_endpoint(body: _PaperCapitalBody) -> dict:
    """Paper 시드머니 설정 변경.

    허용 옵션 (`ALLOWED_PAPER_INITIAL_CASH`) 외 값은 기본 400 으로 거부.
    `fallback_to_default=True` 면 default 로 대체 후 `fallback_used=True`
    carry. broker / OrderExecutor / route_order 호출 0건 — in-memory 갱신만.
    """
    try:
        cfg, fallback_used = set_paper_capital_config(
            body.initial_cash,
            fallback_to_default=body.fallback_to_default,
        )
    except InvalidPaperCapitalError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error":   "invalid_paper_initial_cash",
                "message": str(exc),
                "allowed_initial_cash_options": list(ALLOWED_PAPER_INITIAL_CASH),
            },
        )
    from app.core.runtime_config import set_runtime_overrides
    set_runtime_overrides(total_paper_budget_krw=min(10_000_000, int(cfg.initial_cash)))
    return {
        **cfg.to_dict(),
        "allowed_initial_cash_options": [10_000_000],
        "fallback_used": fallback_used,
        "notice": (
            "Paper 시드머니는 *모의매매 전용* 이며 실전 계좌와 무관합니다."
        ),
    }


# ============================================================================
# P-02: 종목당 한도 설정 endpoints (in-memory; P-16 에서 영구화)
# ============================================================================


class _PerSymbolAllocationBody(BaseModel):
    """`POST /auto-paper/per-symbol-allocation` 입력.

    세 필드 모두 *옵션* — None 이면 현재 값 유지. caller 는 mode 만 바꾸거나
    값 한쪽만 바꿔도 됨. 허용되지 않은 값은 기본 400 으로 거부 —
    `fallback_to_default=True` 면 default 로 대체.
    """

    mode:                str   | None = Field(
        None, description="'FIXED_KRW' or 'PCT_OF_EQUITY'",
    )
    per_symbol_max_krw:  int   | None = Field(
        None, description="허용 KRW 옵션 중 하나 (예: 1000000, 2000000)",
    )
    per_symbol_max_pct:  float | None = Field(
        None, description="허용 비율 옵션 중 하나 (예: 0.10)",
    )
    fallback_to_default: bool         = Field(
        False, description="True 면 허용 외 값을 default 로 대체",
    )


@_AP.post("/per-symbol-allocation")
def set_per_symbol_allocation_endpoint(body: _PerSymbolAllocationBody) -> dict:
    """P-02: 종목당 최대 투자금 설정 변경.

    *Paper 전용* — 실전 주문 한도와 결합 0건. broker / OrderExecutor /
    route_order 호출 0건 — in-memory 갱신만. partial update 지원.
    """
    try:
        cfg, fallback_used = set_per_symbol_allocation(
            mode=body.mode,
            per_symbol_max_krw=body.per_symbol_max_krw,
            per_symbol_max_pct=body.per_symbol_max_pct,
            fallback_to_default=body.fallback_to_default,
        )
    except InvalidPerSymbolAllocationError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error":   "invalid_per_symbol_allocation",
                "message": str(exc),
                "allowed_modes":                      [m.value for m in PerSymbolAllocationMode],
                "allowed_per_symbol_max_krw_options": list(ALLOWED_PER_SYMBOL_MAX_KRW),
                "allowed_per_symbol_max_pct_options": list(ALLOWED_PER_SYMBOL_MAX_PCT),
            },
        )
    from app.core.runtime_config import set_runtime_overrides
    set_runtime_overrides(per_stock_budget=min(2_000_000, int(cfg.effective_per_symbol_cap_krw)))
    return {
        **cfg.to_dict(),
        "fallback_used": fallback_used,
        "notice": (
            "종목당 최대 투자금은 Paper 모의매매 전용이며 실전 주문금액이 "
            "아닙니다."
        ),
    }


# ============================================================================
# P-03: 최대 동시 보유 종목 수 설정 endpoints (in-memory)
# ============================================================================


class _MaxConcurrentPositionsBody(BaseModel):
    """`POST /auto-paper/max-concurrent-positions` 입력."""

    max_concurrent_positions: int  = Field(..., description="허용 옵션 중 하나 (3 / 5 / 10)")
    fallback_to_default:      bool = Field(False, description="True 면 허용 외 값을 default 로 대체")


@_AP.post("/max-concurrent-positions")
def set_max_concurrent_positions_endpoint(body: _MaxConcurrentPositionsBody) -> dict:
    """P-03: 최대 동시 보유 종목 수 변경.

    *Paper 전용* — 실전 주문 한도와 결합 0건. broker / OrderExecutor /
    route_order 호출 0건 — in-memory 갱신만.
    """
    try:
        cfg, fallback_used = set_max_concurrent_positions(
            body.max_concurrent_positions,
            fallback_to_default=body.fallback_to_default,
        )
    except InvalidMaxConcurrentPositionsError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error":   "invalid_max_concurrent_positions",
                "message": str(exc),
                "allowed_max_concurrent_positions_options": list(
                    ALLOWED_MAX_CONCURRENT_POSITIONS
                ),
            },
        )
    from app.core.runtime_config import set_runtime_overrides
    set_runtime_overrides(max_concurrent_positions=min(5, int(cfg.max_concurrent_positions)))
    return {
        **cfg.to_dict(),
        "fallback_used": fallback_used,
        "notice": (
            "최대 동시 보유 종목 수는 Paper 모의매매 전용이며 실전 주문 한도가 "
            "아닙니다."
        ),
    }


class _ConcurrentBuyPreviewBody(BaseModel):
    """advisory preview — caller 가 BUY 시도 *전* 한도 도달 여부 사전 시뮬."""

    action:               str            = Field("BUY", description="caller 의 매매 의도 — 'BUY' 만 한도 체크")
    symbol:               str | None     = Field(None, description="신규 진입 후보 종목 코드")
    current_held_symbols: list[str]      = Field(
        default_factory=list,
        description="현재 보유 중인 고유 종목 코드 목록 — 중복 제외 권장",
    )


@_AP.post("/max-concurrent-positions/preview")
def preview_concurrent_buy_endpoint(body: _ConcurrentBuyPreviewBody) -> dict:
    """advisory preview — 신규 BUY 가 한도에 걸리는지 사전 체크.

    Returns:
        ConcurrentBuyCheckResult.to_dict() — verdict / reason / 보유 카운트 carry.

    broker / route_order 호출 0건. 본 응답은 *advisory* — 실 주문은 별도 흐름.
    """
    cfg = get_paper_capital_config()
    result = check_concurrent_buy_allowed(
        action=body.action,
        symbol=body.symbol,
        current_held_symbols=body.current_held_symbols,
        max_concurrent_positions=cfg.max_concurrent_positions,
    )
    return {
        **result.to_dict(),
        "notice": (
            "본 결과는 advisory — 실 주문은 별도 흐름 (RiskManager / route_order). "
            "Paper 전용이며 실전 주문 한도가 아닙니다."
        ),
    }


# ============================================================================
# P-04: Paper 매수 가능성 (affordability) preview endpoint
# ============================================================================


class _AffordabilityPreviewBody(BaseModel):
    """advisory preview — caller 가 BUY 후보 *전* affordability 사전 시뮬.

    `effective_per_symbol_cap_krw` / `max_concurrent_positions` 가 입력에
    없으면 *현재 PaperCapitalConfig 값* 을 자동 사용. 명시 override 는 더
    엄격한 가정만 허용하며 PAPER 정책 상한을 넘지 않는다.
    """

    action:                       str             = Field("BUY", description="caller 의 매매 의도 — BUY 만 검사")
    symbol:                       str | None      = Field(None, description="후보 종목 코드")
    price:                        float | None    = Field(None, description="1주 가격 (KRW)")
    available_cash_krw:           int             = Field(0, description="남은 Paper 현금")
    current_held_symbols:         list[str]       = Field(default_factory=list)
    # 옵션 — 미주입 시 현재 PaperCapitalConfig 자동 적용.
    effective_per_symbol_cap_krw: int | None      = Field(None)
    max_concurrent_positions:     int | None      = Field(None)


@_AP.post("/affordability/preview")
def preview_paper_affordability_endpoint(body: _AffordabilityPreviewBody) -> dict:
    """Paper BUY 후보 affordability 사전 advisory check.

    Returns:
        AffordabilityResult.to_dict() — verdict / reason_ko / affordable_quantity
        / 사용된 cap + cash + held + max_positions carry.

    broker / route_order 호출 0건. 응답은 advisory — 실 주문은 별도 흐름.
    """
    cfg = get_paper_capital_config()
    requested_cap = (
        int(body.effective_per_symbol_cap_krw)
        if body.effective_per_symbol_cap_krw is not None
        else int(cfg.effective_per_symbol_cap_krw)
    )
    max_supported_cap = max(ALLOWED_PER_SYMBOL_MAX_KRW)
    cap = min(max(requested_cap, 0), max_supported_cap)
    requested_max_pos = (
        int(body.max_concurrent_positions)
        if body.max_concurrent_positions is not None
        else int(cfg.max_concurrent_positions)
    )
    max_pos = min(max(requested_max_pos, 0), max(ALLOWED_MAX_CONCURRENT_POSITIONS))
    result = check_paper_affordability(
        action=body.action,
        symbol=body.symbol,
        price=body.price,
        available_cash_krw=int(body.available_cash_krw),
        effective_per_symbol_cap_krw=cap,
        current_held_symbols=body.current_held_symbols,
        max_concurrent_positions=max_pos,
    )
    return {
        **result.to_dict(),
        "notice": (
            "본 결과는 advisory — Paper 전용이며 실전 주문 결정과 결합되지 "
            "않습니다. 실 주문은 별도 흐름 (RiskManager / route_order)."
        ),
    }


# ============================================================================
# P-05: Paper 최소 1주 매수 가드 endpoints
# ============================================================================


class _MinLotValidateBody(BaseModel):
    """advisory — 운영자/caller 가 결정한 quantity 가 유효한 정수 ≥ 1 인지."""

    action:   str            = Field("BUY", description="caller 매매 의도")
    symbol:   str | None     = Field(None)
    quantity: float | None   = Field(None, description="검증 대상 수량 (정수 ≥ 1 만 ALLOWED)")


@_AP.post("/min-lot/validate")
def validate_paper_min_lot_endpoint(body: _MinLotValidateBody) -> dict:
    """Paper BUY 수량의 *정수 ≥ 1* 가드 advisory.

    소수점 / 음수 / 0 / 비-숫자 입력은 모두 BLOCKED_*. SELL/EXIT/HOLD →
    SKIP_NON_BUY. broker / route_order 호출 0건.
    """
    result = validate_paper_min_lot(
        action=body.action,
        quantity=body.quantity,
        symbol=body.symbol,
    )
    return {
        **result.to_dict(),
        "notice": (
            "Paper 모의매매 전용 advisory — 정수 1주 이상만 매수 후보. 소수점 "
            "주식 불가. broker / OrderExecutor 호출 0건."
        ),
    }


@_AP.get("/min-lot/preview")
def preview_min_lot_endpoint() -> dict:
    """현재 PaperCapitalConfig 기준 *예시 1주 가격* 별 매수 가능 수량.

    UI 가 "현재 cap 기준 예상 가능 수량 예시" 를 노출할 때 사용. broker / DB
    호출 0건. 예시 가격: 5만 / 10만 / 50만 / 100만 / 200만 / 500만 KRW.
    """
    cfg = get_paper_capital_config()
    sample_prices = [50_000, 100_000, 500_000, 1_000_000, 2_000_000, 5_000_000]
    examples = []
    for p in sample_prices:
        qty = compute_paper_affordable_lot(
            effective_per_symbol_cap_krw=cfg.effective_per_symbol_cap_krw,
            available_cash_krw=cfg.initial_cash,  # *시드머니 기준* — 미사용 가정
            price=p,
        )
        examples.append({
            "price":                p,
            "affordable_quantity":  qty,
            "is_affordable":        qty >= 1,
        })
    return {
        "effective_per_symbol_cap_krw":  int(cfg.effective_per_symbol_cap_krw),
        "initial_cash":                  int(cfg.initial_cash),
        "examples":                      examples,
        "min_lot_quantity":              1,
        "fractional_share_supported":    False,
        "rounding_policy":               "floor",
        "is_paper_only":                 True,
        "is_live_authorization":         False,
        "notice": (
            "예시 표는 현재 시드머니 전체가 가용하다는 가정. 실제 매수 가능 "
            "수량은 P-04 affordability_check 에서 cash 잔액까지 함께 본다. "
            "Paper 전용 advisory."
        ),
    }


# ============================================================================
# P-06: 고가주 처리 정책 preview endpoint (EXCLUDE / HOLD / INCREASE_BUDGET_HINT)
# ============================================================================


class _HighPricePreviewBody(BaseModel):
    """advisory preview — caller 가 BUY 후보 *전* 고가주 정책 사전 시뮬.

    `effective_per_symbol_cap_krw` 가 입력에 없으면 *현재 PaperCapitalConfig
    값* 을 자동 사용. policy 미지정 시 default EXCLUDE.
    """

    action:                       str            = Field("BUY", description="caller 의 매매 의도 — BUY 만 검사")
    symbol:                       str | None     = Field(None, description="후보 종목 코드")
    price:                        float | None   = Field(None, description="1주 가격 (KRW)")
    policy:                       str | None     = Field(
        None,
        description="고가주 정책 — 'EXCLUDE' / 'HOLD' / 'INCREASE_BUDGET_HINT'. None → default EXCLUDE",
    )
    effective_per_symbol_cap_krw: int | None     = Field(None)


@_AP.post("/high-price/preview")
def preview_high_price_endpoint(body: _HighPricePreviewBody) -> dict:
    """고가주 처리 정책 사전 advisory check (P-06).

    Returns:
        HighPriceCheckResult.to_dict() — verdict / reason_ko / policy /
        suggested_min_cap_krw carry.

    broker / route_order 호출 0건. 응답은 advisory — 실 주문은 별도 흐름.
    """
    cfg = get_paper_capital_config()
    cap = (
        int(body.effective_per_symbol_cap_krw)
        if body.effective_per_symbol_cap_krw is not None
        else int(cfg.effective_per_symbol_cap_krw)
    )
    try:
        result = evaluate_high_price(
            action=body.action,
            symbol=body.symbol,
            price=body.price,
            effective_per_symbol_cap_krw=cap,
            policy=body.policy,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error":   "invalid_high_price_policy",
                "message": str(exc),
                "allowed_policies": [p.value for p in HighPricePolicy],
            },
        )
    return {
        **result.to_dict(),
        "default_policy": DEFAULT_HIGH_PRICE_POLICY.value,
        "allowed_policies": [p.value for p in HighPricePolicy],
        "notice": (
            "본 결과는 advisory — Paper 전용이며 실전 주문 결정과 결합되지 "
            "않습니다. 고가주 정책은 운영자가 선택 가능 (default EXCLUDE)."
        ),
    }


# ============================================================================
# P-07: Paper 현금 잔고 (CapitalState) endpoints
# ============================================================================


class _CashCheckPreviewBody(BaseModel):
    """advisory preview — BUY 후보의 (price × quantity) 가 현재 *남은 Paper
    현금* 으로 살 수 있는지 사전 시뮬.

    `available_cash_krw` 미주입 시 *현재 CapitalState singleton* 의 잔고를
    자동 사용. 명시 override 도 허용 (테스트 / what-if 시뮬용).
    """

    action:             str           = Field("BUY", description="caller 매매 의도 — BUY 만 검사")
    symbol:             str | None    = Field(None, description="후보 종목 코드")
    price:              float | None  = Field(None, description="1주 가격 (KRW)")
    quantity:           int           = Field(0, description="요청 수량 (정수 ≥ 1)")
    available_cash_krw: int | None    = Field(
        None,
        description="남은 Paper 현금. None 이면 현재 CapitalState singleton 자동 사용.",
    )


@_AP.post("/cash-check/preview")
def preview_paper_cash_check_endpoint(body: _CashCheckPreviewBody) -> dict:
    """Paper BUY 후보의 *현금 잔고 충분성* 사전 advisory check (P-07).

    Returns:
        CashCheckResult.to_dict() — verdict / reason_ko / required_krw /
        available_cash_krw / shortfall_krw carry.

    종목당 한도와는 *별개* — 한도가 충분해도 누적 BUY 로 현금이 부족하면
    INSUFFICIENT_PAPER_CASH 반환. SELL/HOLD 는 SKIP_NON_BUY.

    broker / route_order 호출 0건. *상태 변경 0건* — 본 endpoint 는
    `CapitalState.precheck_buy` 만 호출 (reservation / commit 없음).
    """
    state = get_capital_state()
    if body.available_cash_krw is not None:
        result = check_buy_cash_sufficient(
            action=body.action,
            symbol=body.symbol,
            price=body.price,
            quantity=body.quantity,
            available_cash_krw=int(body.available_cash_krw),
        )
    else:
        result = state.precheck_buy(
            action=body.action,
            symbol=body.symbol,
            price=body.price,
            quantity=body.quantity,
        )
    return {
        **result.to_dict(),
        "notice": (
            "본 결과는 advisory — Paper 전용이며 실거래 주문 결정과 결합되지 "
            "않습니다. 차단된 BUY 는 Paper 현금을 차감하지 않습니다."
        ),
    }


@_AP.get("/cash-state")
def get_paper_cash_state_endpoint(db=Depends(get_db)) -> dict:
    """현재 Paper 현금 잔고 (CapitalState) snapshot — read-only.

    `available_cash_krw` 가 BUY 가능성의 *실제 기준*. broker / 실 계좌와
    *결합 0건* — `is_paper_only=True` carry.

    D4/D6 (2026-06-05): 표시용 `realized_pnl_krw` 는 *실체결(order_audit_log)*
    기준으로 교정한다. 가상 ledger(CapitalState)는 KIS 실체결과 미동기라 체결이
    있어도 0 으로 남아 화면에 "거래 시작 전" 이 잘못 떴다. 실현손익은 오늘(KST)
    FIFO 매칭으로 산출 — best-effort, 실패 시 기존 ledger 값 유지.
    """
    snap = get_capital_state().snapshot()
    out = {
        **snap.to_dict(),
        "notice": (
            "Paper 모의매매 전용 현금 잔고. 실거래 계좌와 무관합니다. "
            "broker / OrderExecutor 호출 0건."
        ),
        "realized_pnl_source": "capital_state",
    }
    try:
        from app.risk.daily_pnl import compute_today_realized_pnl
        out["realized_pnl_krw"] = int(compute_today_realized_pnl(db))
        out["realized_pnl_source"] = "order_audit_log"
    except Exception:  # noqa: BLE001 — 교정 실패는 표시를 막지 않음(ledger 값 유지).
        pass
    return out


@_AP.post("/cash-state/reset")
def reset_paper_cash_state_endpoint() -> dict:
    """현재 PaperCapitalConfig.initial_cash 로 CapitalState 초기화.

    운영자가 *Paper 시드머니* 를 변경한 뒤 누적 BUY/SELL 이력을 리셋할 때
    사용. broker 호출 0건, 실거래 영향 0건.
    """
    cfg = get_paper_capital_config()
    state = get_capital_state()
    snap = state.reset(initial_cash_krw=int(cfg.initial_cash))
    return {
        **snap.to_dict(),
        "notice": (
            "Paper 현금 잔고 리셋 완료 — 누적 BUY/SELL 카운트와 invested 초기화."
        ),
    }


# ============================================================================
# P-08: Paper position sizing by price (preview)
# ============================================================================


class _SizingPreviewBody(BaseModel):
    """advisory preview — `quantity = floor(max_amount / price)`.

    `max_amount_krw` 미주입 시 *현재 PaperCapitalConfig*  의
    `effective_per_symbol_cap_krw` 자동 사용.
    """

    action:          str            = Field("BUY", description="caller 의 매매 의도 — BUY 만 sizing")
    symbol:          str | None     = Field(None, description="후보 종목 코드")
    price:           float | None   = Field(None, description="1주 가격 (KRW)")
    max_amount_krw:  int | None     = Field(
        None,
        description="종목당 투자금 한도 (KRW). None 이면 현재 PaperCapitalConfig 자동 사용.",
    )


@_AP.post("/sizing/preview")
def preview_paper_sizing_endpoint(body: _SizingPreviewBody) -> dict:
    """P-08: Paper BUY 후보의 *수량 계산* 사전 advisory.

    Returns:
        QuantityByPriceResult.to_dict() — verdict / quantity / notional_krw /
        remainder_krw / reason_code / reason_ko carry.

    호출 순서 (사용자 요청서 §11):
      현재가 확인 → 종목당 투자금 기준 quantity 계산 (본 endpoint) →
      quantity ≥ 1 확인 → Paper 현금 잔고 확인 (P-07) → RiskManager →
      PermissionGate → VirtualOrder / PaperOrder 후보 생성.

    broker / route_order 호출 0건. *상태 변경 0건* — 단순 계산만.
    """
    cfg = get_paper_capital_config()
    cap = (
        int(body.max_amount_krw)
        if body.max_amount_krw is not None
        else int(cfg.effective_per_symbol_cap_krw)
    )
    result = compute_paper_quantity_by_price(
        action=body.action,
        symbol=body.symbol,
        price=body.price,
        max_amount_krw=cap,
    )
    return {
        **result.to_dict(),
        "allowed_reason_codes": [v.value for v in QuantityByPriceVerdict],
        "notice": (
            "본 결과는 advisory — Paper 전용이며 실거래 주문 결정과 결합되지 "
            "않습니다. 다음 단계는 P-07 현금 잔고 검사 → RiskManager → "
            "PermissionGate."
        ),
    }


# ============================================================================
# P-09: Risk-profile-based capital allocation (preview + catalog)
# ============================================================================


class _RiskProfileAllocationBody(BaseModel):
    """advisory preview — profile + total → per_symbol / max_positions / daily.

    `total_paper_capital_krw` 미주입 시 *현재 PaperCapitalConfig.initial_cash*
    자동 사용. `manual_per_symbol_krw` 가 있으면 *수동값 우선*.
    """

    profile:                  str | None = Field(
        None,
        description="CONSERVATIVE / BALANCED / AGGRESSIVE. None → BALANCED 기본값.",
    )
    total_paper_capital_krw:  int | None = Field(
        None,
        description="총 Paper 자금. None 이면 현재 PaperCapitalConfig.initial_cash 자동 사용.",
    )
    manual_per_symbol_krw:    int | None = Field(
        None,
        description="사용자가 직접 입력한 종목당 한도. None 이면 profile 자동값 사용.",
    )


@_AP.post("/risk-profile/allocation/preview")
def preview_risk_profile_allocation_endpoint(
    body: _RiskProfileAllocationBody,
) -> dict:
    """P-09: profile + 총 자금 → 종목당 / max_positions / 일일 매수 한도.

    Returns:
        CapitalAllocationResult.to_dict() — profile / display_name /
        per_symbol_allocation / max_positions / max_daily_buy_amount /
        is_manual_override / reason_message carry.

    broker / route_order 호출 0건. *상태 변경 0건* — 단순 계산만.
    """
    cfg = get_paper_capital_config()
    total = (
        int(body.total_paper_capital_krw)
        if body.total_paper_capital_krw is not None
        else int(cfg.initial_cash)
    )
    result = capital_allocation_for(
        body.profile,
        total_paper_capital_krw=total,
        manual_per_symbol_krw=body.manual_per_symbol_krw,
    )
    return {
        **result.to_dict(),
        "default_profile":   DEFAULT_RISK_PROFILE.value,
        "allowed_profiles":  [p.value for p in RiskProfile],
        "notice": (
            "본 결과는 advisory — Paper 전용이며 실거래 결정과 결합되지 "
            "않습니다. 다음 단계 P-07 현금 잔고 검사 → P-08 수량 계산 → "
            "RiskManager → PermissionGate."
        ),
    }


@_AP.get("/risk-profile/catalog")
def get_risk_profile_catalog_endpoint() -> dict:
    """3 risk profile 카탈로그 — UI / 운영자 read-only."""
    return {
        "profiles":         list_capital_allocations(),
        "default_profile":  DEFAULT_RISK_PROFILE.value,
        "allowed_profiles": [p.value for p in RiskProfile],
        "is_paper_only":    True,
        "is_live_authorization": False,
        "notice": (
            "운용 성향은 Paper 전용이며 실거래 권한 부여가 아닙니다. "
            "AGGRESSIVE 도 Paper 한정."
        ),
    }


# ============================================================================
# P-10: 일일 최대 신규 매수금액 한도 (Daily Buy Limit) — preview + resolve
# ============================================================================


class _DailyBuyLimitPreviewBody(BaseModel):
    """advisory preview — 일일 매수 한도 사전 시뮬.

    `max_daily_buy_amount_krw` 미주입 시 *resolve* 흐름 (manual → P-09 →
    system default) 적용. `today_buy_used_amount_krw` 미주입 시 0 으로 시작
    (테스트 / what-if 시뮬 권장).
    """

    side:                       str            = Field("BUY", description="매매 의도 — BUY 만 평가")
    symbol:                     str | None     = Field(None)
    price:                      float | None   = Field(None)
    quantity:                   int            = Field(0, description="수량 (정수 ≥ 1)")
    today_buy_used_amount_krw:  int            = Field(
        0,
        description="오늘 누적된 신규 BUY 사용금액 (KRW). caller 가 ledger 에서 집계 후 전달.",
    )
    max_daily_buy_amount_krw:   int | None     = Field(
        None,
        description="None → resolve_daily_buy_limit 자동 적용",
    )
    # resolve 입력 — max 미주입 시만 사용.
    manual_daily_buy_limit_krw: int | None     = Field(None)
    risk_profile:               str | None     = Field(
        None, description="CONSERVATIVE/BALANCED/AGGRESSIVE",
    )
    total_paper_capital_krw:    int | None     = Field(None)


@_AP.post("/daily-buy-limit/preview")
def preview_daily_buy_limit_endpoint(body: _DailyBuyLimitPreviewBody) -> dict:
    """P-10: 일일 매수 한도 사전 advisory check.

    Returns:
        DailyBuyLimitResult.to_dict() — allowed / reason_code /
        reason_message / max / today_used / new_notional /
        projected / remaining carry. 추가로 `resolved_source` 안내.

    호출 순서 (사용자 요청서 §4):
      현재가 → P-08 sizing → P-06 → P-07 cash → *P-10 (본 endpoint)* →
      RiskManager → PermissionGate → VirtualOrder.

    broker / route_order 호출 0건. *상태 변경 0건* — 단순 계산만.
    """
    cfg = get_paper_capital_config()
    if body.max_daily_buy_amount_krw is not None:
        max_amount = int(body.max_daily_buy_amount_krw)
        source = "explicit"
    else:
        total = (
            int(body.total_paper_capital_krw)
            if body.total_paper_capital_krw is not None
            else int(cfg.initial_cash)
        )
        max_amount, source = resolve_daily_buy_limit(
            manual_daily_buy_limit_krw=body.manual_daily_buy_limit_krw,
            risk_profile=body.risk_profile,
            total_paper_capital_krw=total,
        )

    result = check_daily_buy_limit(
        side=body.side,
        symbol=body.symbol,
        price=body.price,
        quantity=body.quantity,
        today_buy_used_amount=int(body.today_buy_used_amount_krw),
        max_daily_buy_amount=max_amount,
    )
    return {
        **result.to_dict(),
        "resolved_source":        source,
        "default_max_krw":        DEFAULT_DAILY_BUY_LIMIT_KRW,
        "notice": (
            "본 결과는 advisory — Paper 전용이며 실거래 결정과 결합되지 "
            "않습니다. 다음 단계는 RiskManager → PermissionGate."
        ),
    }


class _ResolveDailyBuyLimitBody(BaseModel):
    """일일 매수 한도 resolve — 어느 source 가 사용되는지 advisory 표시."""

    manual_daily_buy_limit_krw: int | None     = Field(None)
    risk_profile:               str | None     = Field(None)
    total_paper_capital_krw:    int | None     = Field(None)


@_AP.post("/daily-buy-limit/resolve")
def resolve_daily_buy_limit_endpoint(body: _ResolveDailyBuyLimitBody) -> dict:
    """우선순위 (사용자 요청서 §2): manual → P-09 → system default."""
    cfg = get_paper_capital_config()
    total = (
        int(body.total_paper_capital_krw)
        if body.total_paper_capital_krw is not None
        else int(cfg.initial_cash)
    )
    amount, source = resolve_daily_buy_limit(
        manual_daily_buy_limit_krw=body.manual_daily_buy_limit_krw,
        risk_profile=body.risk_profile,
        total_paper_capital_krw=total,
    )
    return {
        "max_daily_buy_amount_krw":   int(amount),
        "source":                     source,
        "default_max_krw":            DEFAULT_DAILY_BUY_LIMIT_KRW,
        "total_paper_capital_krw":    total,
        "is_paper_only":              True,
        "is_live_authorization":      False,
        "is_order_signal":            False,
        "notice": (
            "Paper 전용 advisory — 실거래 한도와 결합되지 않습니다."
        ),
    }


# ============================================================================
# P-11: 종목별 최대 비중 제한 — preview + resolve
# ============================================================================


class _SymbolWeightLimitPreviewBody(BaseModel):
    """advisory preview — 종목별 비중 한도 사전 시뮬.

    `max_symbol_weight_pct` 미주입 시 resolve 흐름 (manual → P-09 → system
    default) 자동 적용. `total_paper_equity_krw` 미주입 시 현재
    `PaperCapitalConfig.initial_cash` 자동 사용.
    """

    side:                            str           = Field("BUY", description="매매 의도 — BUY 만 평가")
    symbol:                          str           = Field(..., description="종목 코드")
    price:                           float | None  = Field(None)
    quantity:                        int           = Field(0)
    current_symbol_exposure_amount:  int           = Field(
        0,
        description="현재 해당 종목 Paper 보유 평가금액 (KRW). caller 가 ledger / VirtualPosition 에서 집계 후 전달.",
    )
    total_paper_equity_krw:          int | None    = Field(
        None,
        description="총 Paper 자산 (KRW). None 이면 PaperCapitalConfig.initial_cash 자동 사용.",
    )
    max_symbol_weight_pct:           float | None  = Field(
        None,
        description="None → resolve_symbol_weight_limit_pct 자동 적용",
    )
    manual_max_symbol_weight_pct:    float | None  = Field(None)
    risk_profile:                    str | None    = Field(None)


@_AP.post("/symbol-weight-limit/preview")
def preview_symbol_weight_limit_endpoint(
    body: _SymbolWeightLimitPreviewBody,
) -> dict:
    """P-11: 종목별 비중 한도 사전 advisory check.

    Returns:
        SymbolWeightLimitResult.to_dict() — allowed / reason_code /
        reason_message / total_paper_equity / max_symbol_weight_pct /
        max_symbol_exposure_amount / current / new_buy_notional /
        projected / remaining_symbol_buy_capacity carry. 추가로
        `resolved_source` 안내.

    호출 순서 (사용자 요청서 §4):
      현재가 → P-08 sizing → P-06 → P-07 cash → P-10 daily → *P-11 (본)* →
      RiskManager → PermissionGate → VirtualOrder.

    broker / route_order 호출 0건. *상태 변경 0건* — 단순 계산만.
    """
    cfg = get_paper_capital_config()
    total = (
        int(body.total_paper_equity_krw)
        if body.total_paper_equity_krw is not None
        else int(cfg.initial_cash)
    )
    if body.max_symbol_weight_pct is not None:
        pct = float(body.max_symbol_weight_pct)
        source = "explicit"
    else:
        pct, source = resolve_symbol_weight_limit_pct(
            manual_max_symbol_weight_pct=body.manual_max_symbol_weight_pct,
            risk_profile=body.risk_profile,
        )

    result = check_symbol_weight_limit(
        side=body.side,
        symbol=body.symbol,
        price=body.price,
        quantity=body.quantity,
        total_paper_equity=total,
        current_symbol_exposure_amount=int(body.current_symbol_exposure_amount),
        max_symbol_weight_pct=pct,
    )
    return {
        **result.to_dict(),
        "resolved_source":  source,
        "default_pct":      DEFAULT_MAX_SYMBOL_WEIGHT_PCT,
        "notice": (
            "본 결과는 advisory — Paper 전용이며 실거래 결정과 결합되지 "
            "않습니다. 다음 단계는 RiskManager → PermissionGate."
        ),
    }


class _ResolveSymbolWeightBody(BaseModel):
    """종목별 비중 한도 resolve — 어느 source 가 사용되는지 확인."""

    manual_max_symbol_weight_pct: float | None = Field(None)
    risk_profile:                 str | None   = Field(None)


@_AP.post("/symbol-weight-limit/resolve")
def resolve_symbol_weight_limit_endpoint(body: _ResolveSymbolWeightBody) -> dict:
    """우선순위 (사용자 요청서 §2): manual → P-09 → system default."""
    pct, source = resolve_symbol_weight_limit_pct(
        manual_max_symbol_weight_pct=body.manual_max_symbol_weight_pct,
        risk_profile=body.risk_profile,
    )
    return {
        "max_symbol_weight_pct":  float(pct),
        "source":                 source,
        "default_pct":            DEFAULT_MAX_SYMBOL_WEIGHT_PCT,
        "is_paper_only":          True,
        "is_live_authorization":  False,
        "is_order_signal":        False,
        "notice": (
            "Paper 전용 advisory — 실거래 한도와 결합되지 않습니다."
        ),
    }


# ============================================================================
# P-12: 중복 보유 방지 — preview + resolve
# ============================================================================


class _DuplicatePositionPreviewBody(BaseModel):
    """advisory preview — 중복 보유 차단 사전 시뮬.

    caller 가 VirtualPosition / OrderAuditLog 에서 *현재 보유 수량* 을 집계 후
    `current_position_quantity` 로 전달. `allow_additional_buy` 미주입 시
    resolve 흐름 (manual → system default) 자동 적용.
    """

    side:                        str           = Field("BUY")
    symbol:                      str           = Field(..., description="종목 코드")
    current_position_quantity:   int           = Field(0)
    allow_additional_buy:        bool | None   = Field(
        None,
        description="None → resolve_additional_buy_policy 자동 적용 (default False).",
    )
    manual_allow_additional_buy: bool | None   = Field(None)


@_AP.post("/duplicate-position/preview")
def preview_duplicate_position_endpoint(
    body: _DuplicatePositionPreviewBody,
) -> dict:
    """P-12: 동일 종목 추가 BUY 사전 advisory check.

    Returns:
        DuplicatePositionResult.to_dict() — allowed / reason_code /
        reason_message / symbol / current_position_quantity /
        allow_additional_buy carry. 추가로 `resolved_source` 안내.

    호출 순서 (사용자 요청서 §5):
      현재가 → P-08 sizing → P-06 → *P-12 (본 endpoint)* → P-07 cash →
      P-10 daily → P-11 weight → RiskManager → PermissionGate.

    broker / route_order 호출 0건, *상태 변경 0건*.
    """
    if body.allow_additional_buy is not None:
        allow = bool(body.allow_additional_buy)
        source = "explicit"
    else:
        allow, source = resolve_additional_buy_policy(
            manual_allow_additional_buy=body.manual_allow_additional_buy,
        )
    result = check_duplicate_position_buy(
        side=body.side,
        symbol=body.symbol,
        current_position_quantity=int(body.current_position_quantity),
        allow_additional_buy=allow,
    )
    return {
        **result.to_dict(),
        "resolved_source":   source,
        "default_allow":     DEFAULT_ALLOW_ADDITIONAL_BUY,
        "notice": (
            "본 결과는 advisory — Paper 전용이며 실거래 결정과 결합되지 않습니다. "
            "allow_additional_buy=true 도 실거래 권한 부여가 아니며 P-07 cash / "
            "P-10 daily / P-11 weight / RiskManager / PermissionGate 는 별도 적용됩니다."
        ),
    }


class _ResolveAdditionalBuyBody(BaseModel):
    """추가 BUY 허용 resolve — manual → system default."""

    manual_allow_additional_buy: bool | None = Field(None)


@_AP.post("/duplicate-position/resolve")
def resolve_additional_buy_policy_endpoint(
    body: _ResolveAdditionalBuyBody,
) -> dict:
    """우선순위: manual → system default (False)."""
    allow, source = resolve_additional_buy_policy(
        manual_allow_additional_buy=body.manual_allow_additional_buy,
    )
    return {
        "allow_additional_buy":     bool(allow),
        "source":                   source,
        "default_allow":            DEFAULT_ALLOW_ADDITIONAL_BUY,
        "is_paper_only":            True,
        "is_live_authorization":    False,
        "is_order_signal":          False,
        "notice": (
            "Paper 전용 advisory — 실거래 권한 부여가 아닙니다. 공격형 risk "
            "profile 도 자동 허용 사용 안 함 (별도 명시 옵트인 필요)."
        ),
    }


# ============================================================================
# P-13: 추가매수 / 물타기 / 피라미딩 통합 정책 — read-only + override preview
# ============================================================================


class _CapitalAllocationPolicyBody(BaseModel):
    """추가매수 / 물타기 / 피라미딩 통합 정책 응답.

    사용자가 명시 옵트인 (manual_*) 을 carry 하지 않으면 *모두 기본 False*
    응답. risk_profile 은 라벨만 carry — 공격형 도 자동 허용 사용 안 함
    (사용자 요청서 §4).
    """

    risk_profile:                 str | None  = Field(None)
    manual_allow_additional_buy:  bool | None = Field(None)
    manual_allow_averaging_down:  bool | None = Field(None)
    manual_allow_pyramiding:      bool | None = Field(None)


@_AP.post("/capital-allocation-policy")
def get_capital_allocation_policy_endpoint(
    body: _CapitalAllocationPolicyBody,
) -> dict:
    """P-13: 추가매수 / 물타기 / 피라미딩 통합 정책 응답.

    Returns:
        CapitalAllocationPolicyResult.to_dict() — allow_additional_buy /
        allow_averaging_down / allow_pyramiding + policy_message 3종 +
        reason_code 3종 carry.

    *advisory only* — broker / route_order / DB write 0건.
    """
    result = resolve_capital_allocation_policy(
        risk_profile=body.risk_profile,
        manual_allow_additional_buy=body.manual_allow_additional_buy,
        manual_allow_averaging_down=body.manual_allow_averaging_down,
        manual_allow_pyramiding=body.manual_allow_pyramiding,
    )
    return {
        **result.to_dict(),
        "defaults": {
            "allow_additional_buy":  DEFAULT_ALLOW_ADDITIONAL_BUY,
            "allow_averaging_down":  DEFAULT_ALLOW_AVERAGING_DOWN,
            "allow_pyramiding":      DEFAULT_ALLOW_PYRAMIDING,
        },
        "notice": (
            "본 결과는 advisory — Paper 전용이며 실거래 권한 부여가 아닙니다. "
            "공격형 risk profile 도 자동 허용 사용 안 함 (별도 명시 옵트인 필요). "
            "허용 시에도 P-07 cash / P-10 daily / P-11 weight / RiskManager / "
            "PermissionGate 는 별도 적용됩니다."
        ),
    }


@_AP.get("/capital-allocation-policy")
def get_capital_allocation_policy_default_endpoint() -> dict:
    """GET — 기본 정책 (모두 False) read-only."""
    result = resolve_capital_allocation_policy()
    return {
        **result.to_dict(),
        "defaults": {
            "allow_additional_buy":  DEFAULT_ALLOW_ADDITIONAL_BUY,
            "allow_averaging_down":  DEFAULT_ALLOW_AVERAGING_DOWN,
            "allow_pyramiding":      DEFAULT_ALLOW_PYRAMIDING,
        },
        "notice": (
            "Paper 전용 advisory — 실거래 권한 부여 아님. 기본값은 영구 False."
        ),
    }


# ============================================================================
# P-14: 가격 freshness / 비정상 / 급등락 BUY 차단 advisory endpoint
# ============================================================================


class _PriceFreshnessBody(BaseModel):
    """가격 freshness + 비정상 / 급등락 BUY 차단 advisory.

    `price_timestamp` / `now` 는 ISO 8601 (Z 또는 +00:00). 둘 다 미지정 시
    `now=현재 UTC`, `price_timestamp` 미지정 시 PRICE_STALE 분류 (안전 측).
    `reference_price` 미지정 시 급등락 검사 skip.
    """

    action:           str | None         = Field(None)
    symbol:           str | None         = Field(None)
    price:            float | None       = Field(None)
    price_timestamp:  str | None         = Field(None)
    now:              str | None         = Field(None)
    max_age_seconds:  int                = Field(PRICE_DEFAULT_MAX_AGE_SECONDS)
    reference_price:  float | None       = Field(None)
    max_change_pct:   float              = Field(PRICE_DEFAULT_MAX_CHANGE_PCT)
    effective_per_symbol_cap_krw: int | None = Field(None)


@_AP.post("/price-freshness/preview")
def preview_price_freshness_endpoint(body: _PriceFreshnessBody) -> dict:
    """P-14: 가격 freshness + 비정상 / 급등락 BUY 차단 advisory.

    BUY 가 아니면 PRICE_CHECK_NOT_APPLICABLE. BUY 인데 stale / invalid /
    abnormal 이면 차단 (수량 계산 보류). `effective_per_symbol_cap_krw` 가
    주어지면 P-06 wrapping (`evaluate_buy_price_safety`) 결과까지 carry.

    *advisory only* — broker / route_order / DB write 0건. 안전 flag 변경
    0건.
    """
    if body.effective_per_symbol_cap_krw is not None:
        result = evaluate_buy_price_safety(
            action=body.action,
            symbol=body.symbol,
            price=body.price,
            effective_per_symbol_cap_krw=int(body.effective_per_symbol_cap_krw),
            price_timestamp=body.price_timestamp,
            now=body.now,
            max_age_seconds=int(body.max_age_seconds),
            reference_price=body.reference_price,
            max_change_pct=float(body.max_change_pct),
        )
        return {
            **result.to_dict(),
            "diagnostics": _build_price_diagnostics(result.freshness),
            "defaults": {
                "max_age_seconds":  PRICE_DEFAULT_MAX_AGE_SECONDS,
                "max_change_pct":   PRICE_DEFAULT_MAX_CHANGE_PCT,
            },
            "notice": _PRICE_NOTICE,
        }

    freshness = check_price_freshness(
        symbol=body.symbol,
        price=body.price,
        price_timestamp=body.price_timestamp,
        now=body.now,
        max_age_seconds=int(body.max_age_seconds),
        reference_price=body.reference_price,
        max_change_pct=float(body.max_change_pct),
        action=body.action,
    )
    return {
        **freshness.to_dict(),
        "diagnostics": _build_price_diagnostics(freshness),
        "defaults": {
            "max_age_seconds":  PRICE_DEFAULT_MAX_AGE_SECONDS,
            "max_change_pct":   PRICE_DEFAULT_MAX_CHANGE_PCT,
        },
        "notice": _PRICE_NOTICE,
    }


@_AP.get("/price-freshness/defaults")
def get_price_freshness_defaults_endpoint() -> dict:
    """P-14 기본값 read-only."""
    return {
        "max_age_seconds": PRICE_DEFAULT_MAX_AGE_SECONDS,
        "max_change_pct":  PRICE_DEFAULT_MAX_CHANGE_PCT,
        "notice":          _PRICE_NOTICE,
    }


_PRICE_NOTICE = (
    "P-14: 현재가가 stale / 비정상 / 급등락 상태일 때 Paper BUY 를 "
    "차단합니다. SELL / HOLD / NO_ACTION 은 적용하지 않습니다 — 향후 PR 에서 "
    "SELL stale 경고 추가 예정. 본 결과는 advisory — 실거래 권한 부여가 "
    "아닙니다."
)


# ============================================================================
# P-15: Paper 자금 설정 검증 advisory endpoint (mutation 0건)
# ============================================================================


@_AP.post("/paper-capital-settings/validate")
def validate_paper_capital_settings_endpoint(
    body: _PaperCapitalSettingsBody,
) -> dict:
    """P-15: Paper 자금 설정 입력값 검증 — *pure*, mutation 0건.

    사용자가 frontend Settings 카드에서 입력한 자금 기준을 backend 가 검증
    + echo 한다. 본 endpoint 는:
      - 기존 `capital_config` (P-01/P-02/P-03 의 strict 옵션) 을 *변경하지
        않는다* (`set_*` 호출 0건)
      - broker / OrderExecutor / route_order 호출 0건
      - 입력값을 그대로 echo + `is_live_authorization=False` /
        `is_order_signal=False` invariant carry
      - 잘못된 값은 Pydantic 단에서 422 로 차단 (정수 범위 / 비율 0~1)
    """
    # risk_profile 정규화 — 소문자/한국어/별칭/None → 표준 RiskProfile (실패값
    # 없이 항상 유효 enum, default BALANCED). AGGRESSIVE 도 실거래 권한 아님.
    from app.agents.risk_profile import policy_for as _policy_for
    if body.per_symbol_allocation is not None and body.total_paper_capital is not None \
            and body.per_symbol_allocation > body.total_paper_capital:
        raise HTTPException(status_code=422, detail="per_symbol_allocation_exceeds_total_budget")
    risk_profile_value = _policy_for(body.risk_profile).profile.value
    from app.kis_paper.order_limits import budget_position_warning
    budget_warning = None
    if (body.total_paper_capital is not None and body.per_symbol_allocation is not None
            and body.max_positions is not None):
        budget_warning = budget_position_warning(
            total_budget_krw=body.total_paper_capital,
            per_symbol_krw=body.per_symbol_allocation,
            max_positions=body.max_positions,
        )
    return {
        "budget_warning":        budget_warning,
        "limits_apply_note":     "변경은 다음 승인부터 적용돼요.",
        "total_paper_capital":   body.total_paper_capital,
        "per_symbol_allocation": body.per_symbol_allocation,
        "max_positions":         body.max_positions,
        "max_daily_buy_amount":  body.max_daily_buy_amount,
        "max_symbol_weight_pct": body.max_symbol_weight_pct,
        "allow_additional_buy":  (
            False if body.allow_additional_buy is None
            else bool(body.allow_additional_buy)
        ),
        "risk_profile":          risk_profile_value,
        "is_paper_only":         True,
        "is_order_signal":       False,
        "is_live_authorization": False,
        "reason_message":        "Paper 자금 설정이 검증되었습니다. (advisory)",
        "notice": (
            "본 endpoint 는 입력 검증 / echo 만 수행합니다 — 실거래 권한 "
            "부여가 아니며 기존 capital_config 정책도 변경하지 않습니다. "
            "RiskManager / PermissionGate 는 계속 적용됩니다."
        ),
    }


# ============================================================================
# P-16: Paper 자금 설정 영구 저장 (EXE 재실행 후 유지) — 사용자 설정 폴더
# ============================================================================


from fastapi import Body   # noqa: E402

from app.settings.persistent_settings import (   # noqa: E402
    SecretInSettingsError,
    load_paper_capital_settings,
    reset_paper_capital_settings,
    save_paper_capital_settings,
    scan_for_secrets,
    validate_paper_capital_settings,
)

_P16_NOTICE = (
    "Paper 자금 설정은 사용자 설정 폴더에 저장되며 EXE 재실행 후에도 "
    "유지됩니다. API key / Secret / 계좌번호가 저장되는 .env 파일과 분리되며, "
    "민감정보는 저장되지 않습니다 (저장 전 secret scan)."
)


@_AP.get("/paper-capital-settings")
def get_persistent_paper_capital_settings() -> dict:
    """저장된 Paper 자금 설정 로드 (PERSISTED) 또는 기본값 (DEFAULT).

    broker / OrderExecutor 호출 0건. secret 0건. is_live_authorization=False.
    """
    return _paper_capital_settings_response(load_paper_capital_settings())


def _paper_capital_settings_response(res) -> dict:
    """Present effective persisted order limits from runtime's SSOT."""
    from app.core.runtime_config import (
        effective_daily_buy_limit, effective_max_concurrent_positions,
        effective_per_stock_budget, effective_total_paper_budget,
    )
    payload = res.to_dict()
    values = dict(payload.get("settings") or {})
    values.update({
        "max_positions": int(effective_max_concurrent_positions()),
        "per_symbol_allocation": int(effective_per_stock_budget()),
        "max_daily_buy_amount": int(effective_daily_buy_limit()),
        "total_paper_capital": int(effective_total_paper_budget()),
    })
    payload["settings"] = values
    from app.kis_paper.order_limits import budget_position_warning
    payload["budget_warning"] = budget_position_warning(
        total_budget_krw=values["total_paper_capital"],
        per_symbol_krw=values["per_symbol_allocation"],
        max_positions=values["max_positions"],
    )
    payload["effective_order_policy"] = {
        "total_paper_capital": values["total_paper_capital"],
        "per_symbol_allocation": values["per_symbol_allocation"],
        "max_positions": values["max_positions"],
        "max_daily_buy_amount": values["max_daily_buy_amount"],
        "source": "runtime_overrides_with_paper_hard_caps",
    }
    return {**payload, "ok": True, "notice": _P16_NOTICE}


@_AP.post("/paper-capital-settings")
def save_persistent_paper_capital_settings(
    body: dict = Body(default_factory=dict),
) -> dict:
    """Paper 자금 설정 저장 — 사용자 설정 폴더에 atomic write.

    raw body 를 secret scan — secret-like key/value 발견 시 400. 검증 오류가
    있어도 유효 필드만 저장하고 errors carry. broker / 실거래 변경 0건.
    """
    try:
        scan_for_secrets(dict(body or {}))
        from app.core.runtime_config import (
            effective_daily_buy_limit, effective_max_concurrent_positions,
            effective_per_stock_budget, effective_total_paper_budget,
            set_runtime_overrides,
        )
        from app.settings.persistent_settings import load_paper_capital_settings
        current = _paper_capital_settings_response(load_paper_capital_settings())["settings"]
        merged = {**current, **dict(body or {})}
        normalized, validation_errors = validate_paper_capital_settings(merged)
        if validation_errors:
            raise ValueError("; ".join(validation_errors))
        # This UI controls execution limits; persist those first through the
        # runtime override SSOT and roll them back if the settings write fails.
        previous = (effective_max_concurrent_positions(), effective_per_stock_budget(),
                    effective_daily_buy_limit(), effective_total_paper_budget())
        set_runtime_overrides(
            max_concurrent_positions=normalized["max_positions"],
            per_stock_budget=normalized["per_symbol_allocation"],
            daily_buy_limit_krw=normalized["max_daily_buy_amount"],
            total_paper_budget_krw=normalized["total_paper_capital"],
        )
        try:
            res = save_paper_capital_settings(normalized)
        except Exception:
            set_runtime_overrides(
                max_concurrent_positions=previous[0], per_stock_budget=previous[1],
                daily_buy_limit_krw=previous[2],
                total_paper_budget_krw=previous[3],
            )
            raise
    except SecretInSettingsError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "secret_in_settings_blocked",
                "message": str(exc),
                "is_live_authorization": False,
                "contains_secret": False,   # 거부했으므로 저장된 secret 0건.
                "notice": (
                    "민감정보(API key / Secret / 계좌번호 등)는 Paper 자금 설정에 "
                    "저장할 수 없습니다. 자금 기준 값만 입력하세요."
                ),
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={
            "error": "invalid_paper_operating_limits",
            "message": str(exc),
        }) from exc
    return _paper_capital_settings_response(res)


@_AP.post("/paper-capital-settings/reset")
def reset_persistent_paper_capital_settings() -> dict:
    """저장 파일 삭제 + 기본값 반환."""
    res = reset_paper_capital_settings()
    from app.core.runtime_config import set_runtime_overrides
    set_runtime_overrides(
        max_concurrent_positions=int(res.settings["max_positions"]),
        per_stock_budget=int(res.settings["per_symbol_allocation"]),
        daily_buy_limit_krw=int(res.settings["max_daily_buy_amount"]),
        total_paper_budget_krw=int(res.settings["total_paper_capital"]),
    )
    return _paper_capital_settings_response(res)


def _build_price_diagnostics(freshness) -> dict:
    """OperatorDiagnosticsCard / PaperDiagnosticsCard 가 표시할 진단 payload.

    사용자 요청서 §6 항목 그대로:
      - last_price_check_at / stale_price / price_age_seconds /
        max_age_seconds / abnormal_price_move / price_change_pct /
        max_change_pct / price_reason_code / price_reason_message
    """
    return {
        "last_price_check_at":  (
            freshness.now.isoformat() if freshness.now else None
        ),
        "stale_price":          (
            freshness.reason_code == "PRICE_STALE"
        ),
        "price_age_seconds":    freshness.age_seconds,
        "max_age_seconds":      int(freshness.max_age_seconds),
        "abnormal_price_move":  (
            freshness.reason_code == "ABNORMAL_PRICE_MOVE"
        ),
        "price_change_pct":     freshness.price_change_pct,
        "max_change_pct":       float(freshness.max_change_pct),
        "price_reason_code":    freshness.reason_code,
        "price_reason_message": freshness.reason_message,
    }


# ============================================================================
# 자동매매 실행 점검: run-readiness + 강제 진단 run-once
# (사용자 요청서 §5/§8 — "버튼 눌렀는데 아무 일도 안 일어나는 상태" 제거)
# ============================================================================


from datetime import datetime, timezone   # noqa: E402

from app.scheduler.market_clock import (   # noqa: E402
    current_market_phase,
    to_kst,
)
from app.universe.default_universe import get_default_universe   # noqa: E402
from app.auto_paper.run_once import (   # noqa: E402
    RunOnceResultCode,
    run_paper_pipeline_once,
)
from app.auto_paper.background_driver import (   # noqa: E402
    get_background_tick_driver,
)


def _loop_health_label(state: str, cycle_count: int) -> tuple[str, str]:
    """loop 상태 + cycle 로 운영자 친화 health 라벨 산출.

    - RUNNING + cycle>0  → RUNNING_OK ("정상 실행 중")
    - RUNNING + cycle==0 → RUNNING_NO_TICKS ("실행 중이나 아직 tick 없음 —
      run-once 진단으로 파이프라인을 검증하세요")
    - WAITING_MARKET     → WAITING_MARKET ("장 시작 대기")
    - MARKET_CLOSED      → MARKET_CLOSED ("장 종료 / 휴장")
    - 그 외 (PAUSED/STOPPED/EMERGENCY_STOP) → NOT_RUNNING
    """
    if state == "RUNNING":
        if cycle_count > 0:
            return "RUNNING_OK", "자동 루프가 정상 실행 중입니다."
        return (
            "RUNNING_NO_TICKS",
            "루프는 RUNNING 이지만 아직 tick 기록이 없습니다 — 진단 run-once 로 "
            "파이프라인 연결을 검증하세요.",
        )
    if state == "WAITING_MARKET":
        return "WAITING_MARKET", "장 시작(09:00 KST) 대기 중입니다."
    if state == "MARKET_CLOSED":
        return "MARKET_CLOSED", "한국장 종료 / 휴장 상태입니다."
    if state == "EMERGENCY_STOP":
        return "NOT_RUNNING", "긴급정지 상태 — reset 후 재시작이 필요합니다."
    return "NOT_RUNNING", "자동 루프가 실행 중이 아닙니다 — 시작 버튼을 누르세요."


def _order_blockers_safe(settings) -> list[str]:
    try:
        from app.kis_paper.one_click_session import order_path_blockers
        return order_path_blockers(settings)
    except Exception:  # noqa: BLE001
        return ["ORDER_MODE_UNAVAILABLE"]


@_AP.get("/run-readiness")
def get_run_readiness() -> dict:
    """자동매매 실행 *준비 상태* 한눈에 — read-only.

    universe / 시장 세션 / market data provider / loop 상태 / 권한 / 현금 을
    단일 payload 로 모아 운영자가 "지금 누르면 작동할 조건인가" 를 판단.
    broker / route_order / OrderExecutor 호출 0건, DB write 0건.
    """
    settings = get_settings()
    from app.kis_paper.one_click_session import effective_session_settings
    effective_settings = effective_session_settings(settings)
    loop = get_auto_paper_loop()
    snap = loop.status()
    now = datetime.now(timezone.utc)
    phase = current_market_phase(now)
    kst = to_kst(now)

    uni = get_default_universe(user_symbols=None)
    from app.core.runtime_config import effective_universe_mode, effective_universe_size
    if effective_universe_mode() == "watchlist":
        from app.watchlist.active import get_active_watchlist_symbols
        effective_universe_count = len(get_active_watchlist_symbols()) or len(uni.symbols)
    else:
        effective_universe_count = int(effective_universe_size())
    cfg = get_paper_capital_config()
    cash_snap = get_capital_state().snapshot()

    health_code, health_msg = _loop_health_label(snap.state, snap.cycle_count)
    from app.kis_paper.order_limits import resolve_kis_paper_order_limits
    limits = resolve_kis_paper_order_limits(settings)

    return {
        "loop": {
            "state":          snap.state,
            "cycle_count":    snap.cycle_count,
            "last_tick_at":   snap.last_tick_at,
            "last_error":     snap.last_error,
            "health_code":    health_code,
            "health_message": health_msg,
            "armed_for":      snap.armed_for,
        },
        "market_session": {
            "phase":       phase.value,
            "kst_time":    kst.strftime("%Y-%m-%d %H:%M:%S"),
            "kst_weekday": kst.weekday(),       # Mon=0 .. Sun=6
            "is_open":     phase.value == "OPEN",
        },
        "universe": {
            "source":        (
                "ACTIVE_WATCHLIST" if effective_universe_mode() == "watchlist"
                else f"FALLBACK_MARKET_CAP_TOP{effective_universe_count}"
            ),
            "count":         effective_universe_count,
            "configured_size": effective_universe_count,
            "fallback_used": uni.fallback_used,
            "warning_ko":    uni.warning_ko,
        },
        "market_data": {
            "provider": str(settings.market_data_provider),
            "is_mock":  str(settings.market_data_provider).strip().lower() == "mock",
            "is_kis_realtime": str(settings.market_data_provider).strip().lower() == "kis",
        },
        # V2: 4-모드 분류 (VIRTUAL_ONLY / KIS_REALTIME_DRYRUN /
        # KIS_REALTIME_PAPER_AUTO / KIS_REALTIME_SMOKE_TEST) + 정상/스모크 한도.
        "paper_auto_mode": resolve_paper_auto_mode(effective_settings).to_dict(),
        # P1-A: 승인해도 KIS 모의주문이 나갈 수 없는 사유 ([] = 준비됨).
        "order_blockers": _order_blockers_safe(settings),
        "paper_auto_limits": {
            "smoke_mode":               bool(getattr(settings, "kis_paper_smoke_mode", False)),
            "smoke_symbol":             str(getattr(settings, "kis_paper_smoke_symbol", "005930")),
            "smoke_qty":                int(getattr(settings, "kis_paper_smoke_qty", 1)),
            "policy_version":           limits.policy_version,
            "total_budget_krw":         limits.total_budget_krw,
            "max_concurrent_positions": limits.max_positions,
            "per_symbol_notional_krw":  limits.per_symbol_krw,
            "daily_buy_limit_krw":      limits.daily_buy_krw,
            "max_order_krw":            limits.max_order_krw,
            "max_buys_per_day":         limits.daily_buy_count,
            "cost_reserve_bps":         limits.cost_reserve_bps,
            "max_new_positions_per_tick": int(getattr(settings, "kis_paper_max_new_positions_per_tick", 1)),
            "max_orders_per_day":       limits.daily_buy_count,
            "scan_max_symbols":         int(getattr(settings, "kis_paper_scan_max_symbols", 10)),
        },
        "permission": {
            "paper_virtual_execution_allowed": True,
            "live_execution_blocked":          True,
        },
        "paper_capital": {
            "effective_per_symbol_cap_krw": int(cfg.effective_per_symbol_cap_krw),
            "available_cash_krw":           int(cash_snap.available_cash_krw),
            "initial_cash_krw":             int(cash_snap.initial_cash_krw),
        },
        "safety_flags": {
            "enable_live_trading":         settings.enable_live_trading,
            "enable_ai_execution":         settings.enable_ai_execution,
            "enable_futures_live_trading": settings.enable_futures_live_trading,
            "kis_is_paper":                settings.kis_is_paper,
            "default_mode":                settings.default_mode.value,
        },
        "background_tick": get_background_tick_driver().status(),
        "can_run_once_diagnostic": True,
        "is_order_signal":         False,
        "is_live_authorization":   False,
        "auto_apply_allowed":      False,
        "advisory_disclaimer": (
            "본 응답은 PAPER 자동매매 실행 준비 상태 점검 — broker / route_order "
            "/ OrderExecutor 호출 0건. 진단 run-once 로 파이프라인 전체를 검증할 "
            "수 있습니다 (실거래 아님)."
        ),
    }


class _RunOnceDiagnosticBody(BaseModel):
    """`POST /auto-paper/run-once-diagnostic` 입력 — 모두 optional.

    실거래 절대 불가 — 본 endpoint 는 PAPER 가상 후보까지만 생성한다.
    """

    symbol: Optional[str] = Field(
        None, description="진단 대상 종목 (없으면 fallback universe 첫 종목)",
    )
    price:                  Optional[float] = Field(None, description="현재가 (없고 force_mock=True 면 mock 생성)")
    quantity:               Optional[int]   = Field(None, description="수량 (없으면 종목당 한도 기준 자동 계산)")
    force_mock_market_data: bool            = Field(True, description="현재가 없을 때 진단용 mock 생성 허용")
    dry_run:                bool            = Field(True, description="True 면 ledger 에 체결처럼 반영하지 않음")
    per_symbol_cap_krw:     Optional[int]   = Field(None, description="종목당 한도 override (없으면 현재 설정)")
    available_cash_krw:     Optional[int]   = Field(None, description="남은 Paper 현금 override (없으면 현재 상태)")
    reference_price:        Optional[float] = Field(None, description="급등락 검사 기준가")
    # 전략 단계 시뮬레이션 — 운영자/테스트가 명시 제어.
    strategy_engine_connected: bool         = Field(True)
    signal_present:         bool            = Field(True)
    paper_virtual_execution_enabled: bool   = Field(True)


@_AP.post("/run-once-diagnostic")
def post_run_once_diagnostic(body: _RunOnceDiagnosticBody | None = None) -> dict:
    """강제 진단 run-once — 파이프라인 전체를 1회 실행하고 reason_code 반환.

    실거래 / broker / OrderExecutor / route_order 호출 0건. dry_run=True 면
    가상 후보를 *생성하지 않고* 통과 여부만 검증, dry_run=False 면 Paper 가상
    주문 *후보* 까지 생성 (실거래 아님). 어느 단계에서 멈추든 정확한 사유를
    ledger 에 기록한다 — "버튼 눌렀는데 아무 일도 안 일어나는 상태" 제거.
    """
    body = body or _RunOnceDiagnosticBody()
    settings = get_settings()
    try:
        result = run_paper_pipeline_once(
            symbol=body.symbol,
            price=body.price,
            quantity=body.quantity,
            force_mock_market_data=bool(body.force_mock_market_data),
            dry_run=bool(body.dry_run),
            per_symbol_cap_krw=body.per_symbol_cap_krw,
            available_cash_krw=body.available_cash_krw,
            reference_price=body.reference_price,
            market_data_provider=str(settings.market_data_provider),
            strategy_engine_connected=bool(body.strategy_engine_connected),
            signal_present=bool(body.signal_present),
            paper_virtual_execution_enabled=bool(body.paper_virtual_execution_enabled),
            record=True,
        )
    except Exception as exc:   # noqa: BLE001 — 진단은 절대 500 으로 죽지 않게.
        return {
            "result_code":     RunOnceResultCode.UNKNOWN_ERROR.value,
            "ok":              False,
            "reason_message":  f"{type(exc).__name__}: {exc}",
            "stages":          [],
            "is_order_signal":       False,
            "is_live_authorization": False,
            "auto_apply_allowed":    False,
            "broker_order_sent":     False,
        }
    return result.to_dict()


# ============================================================================
# AI Paper 모의매매 전체 흐름 — run-once → VirtualOrder 생성 + 체결 + 현금 반영
# (사용자 요청서: 단순 진단을 실제 Paper 체결까지 연결. 실거래 아님.)
# ============================================================================


from fastapi import Depends   # noqa: E402
from sqlalchemy.orm import Session   # noqa: E402

from app.api.deps import get_risk_manager   # noqa: E402
from app.db.session import get_db   # noqa: E402
from app.auto_paper.paper_trade_flow import execute_paper_trade_flow   # noqa: E402
from app.auto_paper.paper_risk_check import build_paper_risk_check   # noqa: E402
from app.auto_paper.portfolio_state import build_portfolio_state   # noqa: E402


def _parse_last_prices(raw: str | None) -> dict[str, int]:
    """'005930:75000,000660:200000' → {symbol: price}. 잘못된 토큰 skip."""
    out: dict[str, int] = {}
    if not raw:
        return out
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok or ":" not in tok:
            continue
        sym, price = tok.split(":", 1)
        sym = sym.strip()
        try:
            out[sym] = int(price.strip())
        except ValueError:
            continue
    return out


@_AP.get("/portfolio")
def get_portfolio_state(
    last_prices: str | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """P-18: 가상 포트폴리오 상태 — 현금 / 보유 / 평가 / 한도 사용현황 요약.

    Paper / 가상 포트폴리오이며 *실제 계좌 잔고가 아니다*. broker /
    OrderExecutor / route_order 호출 0건, DB SELECT only. 응답 invariant:
    `is_live_authorization=False` / `is_order_signal=False` /
    `contains_secret=False`. API key / secret / 계좌번호 필드 0건.

    `last_prices` (선택): 'symbol:price' 콤마 목록. 미지정 시 평균단가를 mark 로
    사용 (unrealized=0). position_engine 규약과 동일.
    """
    prices = _parse_last_prices(last_prices)
    snap = build_portfolio_state(db, last_prices=prices or None)
    return {
        **snap.to_dict(),
        "ok": True,
        "advisory_disclaimer": (
            "본 화면은 Paper / 가상 포트폴리오이며 실제 계좌 잔고가 아닙니다. "
            "broker 호출 0건 · 실거래 권한 아님."
        ),
    }


class _RunOnceTradeBody(BaseModel):
    """`POST /auto-paper/run-once-trade` 입력 — 모두 optional.

    실거래 절대 불가 — VirtualOrder + Paper 체결 시뮬레이션까지만. dry_run /
    allow_simulated_fills 미지정 시 *현재 .env 설정* 을 사용 (안전 기본값).
    """

    symbol:                Optional[str]   = Field(None)
    price:                 Optional[float] = Field(None)
    quantity:              Optional[int]   = Field(None)
    force_mock_market_data: bool           = Field(True)
    dry_run:               Optional[bool]  = Field(None, description="None 이면 .env AI_PAPER_TICK_DRY_RUN")
    allow_simulated_fills: Optional[bool]  = Field(None, description="None 이면 .env AI_PAPER_ALLOW_SIMULATED_FILLS")
    per_symbol_cap_krw:    Optional[int]   = Field(None)
    available_cash_krw:    Optional[int]   = Field(None)
    reference_price:       Optional[float] = Field(None)
    signal_present:        bool            = Field(True)
    strategy_engine_connected: bool        = Field(True)


@_AP.post("/run-once-trade")
def post_run_once_trade(
    body: _RunOnceTradeBody | None = None,
    db: Session = Depends(get_db),
    risk = Depends(get_risk_manager),
) -> dict:
    """run-once 판단을 받아 Paper VirtualOrder 생성 + 체결 + 현금 반영까지.

    broker / OrderExecutor / route_order 호출 0건 — Paper 가상 체결만. dry_run
    또는 allow_simulated_fills 가 꺼져 있으면 주문을 생성하지 않고 판단만 기록.
    RiskManager 는 *주입* 되어 read-only 로 평가(우회 0건).
    """
    body = body or _RunOnceTradeBody()
    settings = get_settings()
    dry_run = (
        bool(body.dry_run) if body.dry_run is not None
        else bool(settings.ai_paper_tick_dry_run)
    )
    allow_fills = (
        bool(body.allow_simulated_fills) if body.allow_simulated_fills is not None
        else bool(settings.ai_paper_allow_simulated_fills)
    )
    avail = (
        int(body.available_cash_krw) if body.available_cash_krw is not None
        else int(get_capital_state().snapshot().available_cash_krw)
    )
    risk_check = build_paper_risk_check(risk, db, avail)
    try:
        result = execute_paper_trade_flow(
            db,
            symbol=body.symbol, price=body.price, quantity=body.quantity,
            force_mock_market_data=bool(body.force_mock_market_data),
            dry_run=dry_run, allow_simulated_fills=allow_fills,
            per_symbol_cap_krw=body.per_symbol_cap_krw,
            available_cash_krw=body.available_cash_krw,
            reference_price=body.reference_price,
            market_data_provider=str(settings.market_data_provider),
            signal_present=bool(body.signal_present),
            strategy_engine_connected=bool(body.strategy_engine_connected),
            slippage_bps=float(settings.ai_paper_fill_slippage_bps),
            risk_check=risk_check,
        )
        db.commit()
    except Exception as exc:   # noqa: BLE001 — 흐름은 절대 500 으로 죽지 않게.
        db.rollback()
        return {
            "reason_code":     RunOnceResultCode.UNKNOWN_ERROR.value,
            "order_created":   False,
            "filled":          False,
            "reason_message":  f"{type(exc).__name__}: {exc}",
            "is_order_signal":       False,
            "is_live_authorization": False,
            "broker_order_sent":     False,
        }
    return result.to_dict()


# ── #54 / 7-02 기본 Universe 50개 상태 (read-only) ──────────────────────────
# 사용자 관심종목이 없으면 기본 Universe 50개 fallback. universe_source /
# count / symbols_preview / fallback_used / reason_code 를 표시한다. broker /
# OrderExecutor / route_order / KIS endpoint 호출 0건, DB SELECT only,
# Secret/계좌 0건. 매수/매도/실전 기능 아님.


def _user_watchlist_symbols(db: Session) -> list[str]:
    """사용자 관심종목 코드 — active watchlist 우선, 없으면 전체 union. 실패 시 []."""
    try:
        from app.watchlist.service import list_items, list_watchlists
        wls = list_watchlists(db)
        if not wls:
            return []
        active = [w for w in wls if getattr(w, "is_active", False)] or wls
        out: list[str] = []
        seen: set[str] = set()
        for w in active:
            for it in list_items(db, w.id):
                code = str(getattr(it, "symbol", "") or "").strip().upper()
                if code and code not in seen:
                    seen.add(code)
                    out.append(code)
        return out
    except Exception:  # noqa: BLE001
        return []


@_AP.get("/universe-status")
def get_universe_status(db: Session = Depends(get_db)) -> dict:
    """기본 Universe 50개 상태 — read-only. 후보군이 비지 않도록 fallback + 사유 표시."""
    from app.universe.universe_status import build_universe_status
    user_symbols = _user_watchlist_symbols(db)
    status = build_universe_status(user_symbols=user_symbols)
    return {
        **status.to_dict(),
        "is_live_authorization": False,
        "advisory_note": "기본 Universe 는 자동매매 후보군 확보용이며 투자 추천이 아닙니다.",
    }


# ── #55 / 7-03 Paper / KIS Paper 포트폴리오 source 통일 (read-only) ──────────
# 현금 / 총자산 / 포지션 값을 *어떤 source* 에서 왔는지 + 조회 상태와 함께 표시.
# API 실패 시 0원 fallback 금지 — cash/total_asset=None → UI "확인 불가".
# Paper 모의 포트폴리오와 KIS 모의 계좌를 *섞지 않고* 별도 snapshot 으로 반환.
# broker / OrderExecutor / route_order / KIS live endpoint 호출 0건. secret 0건.


@_AP.get("/portfolio-source")
async def get_portfolio_source(
    last_prices: str | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """Paper + KIS Paper 포트폴리오 source 통일 상태 — read-only.

    - 한 카드의 현금/총자산/포지션은 같은 source 에서만 표시.
    - 조회 실패 시 0원으로 채우지 않고 source=UNAVAILABLE + cash=None.
    - **KIS-PAPER-FULL-LIFECYCLE-V1**: KIS 모의 계좌 자격이 있으면 broker.get_balance /
      get_positions 를 **read-only** 로 1회 조회해 fetcher 에 주입 → NOT_CONFIGURED 가
      OK 로 전환. is_paper=False (live) broker 는 호출 0건(safety guard). 실패 시
      fetcher=None 으로 폴백 → snapshot 이 API_UNAVAILABLE / NOT_CONFIGURED 로 표시
      (0원 fallback 0건). secret 원문 carry 0건 — 숫자/심볼/수량만 노출.
    """
    from app.portfolio.portfolio_snapshot import build_portfolio_source_report

    prices = _parse_last_prices(last_prices)

    # KIS 모의 계좌 자격 *존재 여부* 만 readiness 로 판정 — secret 원문 carry 0건.
    kis_credentials_present = False
    try:
        from app.kis_paper.readiness import evaluate_readiness
        readiness = evaluate_readiness(get_settings())
        kis_credentials_present = bool(getattr(readiness, "credentials_present", False))
    except Exception:  # noqa: BLE001 — readiness 실패해도 portfolio 표시는 계속.
        kis_credentials_present = False

    # KIS-PAPER-FULL-LIFECYCLE-V1: 자격이 있을 때만, *모의* broker 한정 1회 read-only
    # 조회 → cash / total_asset / positions 캡쳐. 실패는 흡수(NOT_CONFIGURED/UNAVAILABLE
    # 로 자연스럽게 처리되어 0원 fallback 0건).
    kis_balance_data: dict | None = None
    if kis_credentials_present:
        try:
            from datetime import datetime as _dt, timezone as _tz

            from app.api.deps import get_broker
            _b = get_broker()
            if bool(getattr(_b, "is_paper", False)) and type(_b).__name__ == "KisBrokerAdapter":
                bal = await _b.get_balance()
                pos = await _b.get_positions()
                kis_balance_data = {
                    "cash":         int(bal.cash),
                    "total_asset":  int(bal.equity),
                    "positions": [
                        {
                            "symbol":       p.symbol,
                            "quantity":     int(p.quantity),
                            "avg_price":    int(p.avg_price),
                            "market_price": int(p.market_price),
                        }
                        for p in pos
                    ],
                    "position_count": len(pos),
                    "last_updated":   _dt.now(_tz.utc).isoformat(),
                }
        except Exception:  # noqa: BLE001 — KIS 호출 실패는 흡수(0원 fallback 금지).
            kis_balance_data = None

    _captured = kis_balance_data
    kis_fetcher = (lambda: dict(_captured)) if _captured is not None else None

    report = build_portfolio_source_report(
        db,
        kis_credentials_present=kis_credentials_present,
        kis_balance_fetcher=kis_fetcher,
        last_prices=prices or None,
    )
    return {
        **report.to_dict(),
        "ok": True,
    }


router.include_router(_AP)
