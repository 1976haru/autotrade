import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes_agents import router as agents_router
from app.api.routes_notifications import router as notifications_router
from app.api.routes_rebound import router as rebound_router
from app.api.rebound_mail import router as rebound_mail_router
from app.api.routes_auto_trader import router as auto_trader_router
from app.api.routes_auto_paper import router as auto_paper_router
from app.api.routes_runtime_config import router as runtime_config_router
from app.api.routes_entry_mode import router as entry_mode_router
from app.api.routes_theme_filter import router as theme_filter_router
from app.api.routes_performance import router as performance_router
from app.api.routes_positions import router as positions_router
from app.api.routes_agent_dashboard import router as agent_dashboard_router
from app.api.routes_briefing import router as briefing_router
from app.api.routes_preflight import router as preflight_router
from app.api.routes_ai import router as ai_router
from app.api.routes_ai_assist import router as ai_assist_router
from app.api.routes_ai_execution import router as ai_execution_router
from app.api.routes_execution_recommender import router as execution_recommender_router
from app.api.routes_paper_start_explanation import router as paper_start_explanation_router
from app.api.routes_paper_decision_bridge import router as paper_decision_bridge_router
from app.api.routes_paper_decision_log import router as paper_decision_log_router
from app.api.routes_agent_memory import router as agent_memory_router
from app.api.routes_approvals import router as approvals_router
from app.api.routes_audit import router as audit_router
from app.api.routes_backtest import router as backtest_router
from app.api.routes_broker import router as broker_router
from app.api.routes_explainability import router as explainability_router
from app.api.routes_live_engine import router as live_engine_router
from app.api.routes_market import router as market_router
from app.api.routes_market_state import router as market_state_router
from app.api.routes_analytics import router as analytics_router
from app.api.routes_monitoring import router as monitoring_router
from app.api.routes_paper import router as paper_router
from app.api.routes_system import router as system_router
from app.api.routes_reconciliation import router as reconciliation_router
from app.api.routes_reporting import router as reporting_router
from app.api.routes_risk import router as risk_router
from app.api.routes_futures import router as futures_router
from app.api.routes_shadow import router as shadow_router
from app.api.routes_status import router as status_router
from app.api.routes_governance import router as governance_router
from app.api.routes_themes import router as themes_router
from app.api.routes_virtual import router as virtual_router
from app.api.routes_watchlists import router as watchlists_router
from app.api.routes_kis_paper import router as kis_paper_router  # #89
from app.api.routes_manual_order import router as manual_order_router
from app.api.routes_manual_portfolio import router as manual_portfolio_router
from app.api.health import router as health_router
from app.api.routes_lowfreq import router as lowfreq_router
from app.core.config import get_settings
from app.db.migration_runner import (
    MigrationState,
    db_is_ready,
    get_migration_status,
    run_migration_blocking,
    start_migration_in_background,
)
from app.db.session import apply_migrations
from app.execution.fill_poller import FillPoller
from app.monitoring.middleware import ApiMetricsMiddleware

settings = get_settings()


# fix/desktop-backend-startup-readiness: 데스크톱 launcher 가 backend startup
# 진행 단계를 desktop-backend.log 에서 명확히 확인할 수 있도록 명시 로그 marker
# 를 alembic migration 시작 / 종료 / FastAPI 준비완료 시점에 emit 한다. uvicorn
# 의 자체 로그 ("Started server process", "Waiting for application startup",
# "Application startup complete") 는 launcher 가 `log_config=None` 으로 root
# logger 에 propagate 시켜 동일 파일에 기록되므로 사용자 / 운영자는 첫 실행시
# migration 지연 여부 / 실패 원인을 한눈에 본다.
_startup_logger = logging.getLogger("autotrade.startup")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """FastAPI lifespan.

    Two startup modes (config flag `migration_nonblocking`):

    *Blocking (default — preserves existing tests / CI / scripts)*
      lifespan 진입 시 alembic migration 을 *동기적으로* 실행하고 yield. 모든
      기존 TestClient 흐름이 변경 없이 동작 (route handler 가 DB 를 만들어진
      상태로 신뢰).

    *Non-blocking (opt-in — 데스크톱 EXE 운영자 흐름)*
      `MIGRATION_NONBLOCKING=true` 일 때 migration 을 *background daemon thread*
      에서 실행하고 즉시 yield. `/health` 와 `/api/status` 가 첫 응답부터 200
      → frontend launcher 가 "초기 DB 준비 중" UI 를 그릴 수 있음. fill_poller
      는 별도 asyncio task 가 migration 완료 후 start.
    """
    cfg = get_settings()
    _startup_logger.info(
        "[startup] lifespan begin — migration_nonblocking=%s",
        cfg.migration_nonblocking,
    )
    # P0-SAFETY-HARDENING P0-1: 소스 실행(런처를 거치지 않는 `uvicorn app.main:app` 포함)이 설치 앱의
    #   운영 KIS 인증정보를 쓰면 DB·브로커·스케줄러를 만지기 전에 시작 거부(fail-closed).
    from app.system.source_run_guard import source_run_block_reason
    _src_block = source_run_block_reason(cfg)
    if _src_block is not None:
        _startup_logger.error("[startup] start refused (FAIL_CLOSED): %s", _src_block)
        raise RuntimeError(_src_block)
    _startup_logger.info("[startup] source-run safety guard passed")

    # PART1-3: capital_state 영속화 활성화를 env 로 동기화. capital_state 는
    # get_settings 를 import 하지 않는다는 원칙(안전 flag 결합 0건)을 지키기
    # 위해, pydantic 이 .env 에서 읽은 값을 os.environ 에 명시 반영한다.
    if cfg.paper_capital_persist:
        os.environ["PAPER_CAPITAL_PERSIST"] = "true"
        _startup_logger.info("[startup] paper capital persistence ENABLED")

    # #11: 킬스위치 상태 복원(재기동 시 휘발 방지). 마지막 EmergencyStopEvent 가
    #   enabled 면 그 level 로 시작 — 기존 차단 로직 무변경, 복원만. 실패는 OFF 폴백.
    try:
        from app.api.deps import get_risk_manager
        from app.db.session import SessionLocal
        from app.risk.emergency_stop import restore_kill_switch_from_db
        with SessionLocal() as _ks_db:
            _ks_lvl = restore_kill_switch_from_db(get_risk_manager(), _ks_db)
        _startup_logger.info("[startup] kill-switch 복원: %s", _ks_lvl)
    except Exception as _ks_exc:  # noqa: BLE001 — 복원 실패는 봇 startup 막지 않음(OFF 시작).
        _startup_logger.warning("[startup] kill-switch 복원 실패(OFF 시작): %s",
                                type(_ks_exc).__name__)

    poller: FillPoller | None = None
    poller_starter_task: asyncio.Task | None = None

    def _build_and_start_poller() -> FillPoller:
        from app.api.deps import get_broker
        from app.db.session import SessionLocal
        _startup_logger.info("[startup] fill_poller initializing")
        p = FillPoller(
            broker_factory=get_broker,
            session_factory=SessionLocal,
            interval=cfg.fill_polling_interval_seconds,
        )
        try:
            p.start()
        except Exception as exc:
            _startup_logger.error(
                "[startup] fill_poller failed (error_type=%s)", type(exc).__name__,
            )
            raise
        return p

    if cfg.migration_nonblocking:
        # ──────────────────────────────────────────────────────────────
        # 데스크톱 EXE 흐름: migration 을 background thread 로 → 즉시 yield.
        # /health 와 /api/status 는 migration 진행 중에도 200 응답.
        # ──────────────────────────────────────────────────────────────
        start_migration_in_background(apply_migrations)
        if cfg.enable_fill_polling:
            async def _start_poller_when_db_ready() -> None:
                nonlocal poller
                # migration 종료 (COMPLETED or FAILED) 까지 polling.
                while True:
                    mig = get_migration_status()
                    if mig.state == MigrationState.COMPLETED:
                        poller = _build_and_start_poller()
                        _startup_logger.info(
                            "[startup] fill_poller started after migration complete"
                        )
                        return
                    if mig.state in (MigrationState.FAILED, MigrationState.SKIPPED):
                        _startup_logger.warning(
                            "[startup] fill_poller NOT started (migration state=%s)",
                            mig.state.value,
                        )
                        return
                    await asyncio.sleep(1.0)
            poller_starter_task = asyncio.create_task(_start_poller_when_db_ready())
        else:
            _startup_logger.info("[startup] fill_poller skipped (enable_fill_polling=false)")

        _startup_logger.info(
            "[startup] backend ready (non-blocking) — /health and /api/status "
            "respond immediately; DB migration running in background"
        )
    else:
        # ──────────────────────────────────────────────────────────────
        # 기존 동기 흐름: migration 완료까지 blocking, 그 후 yield.
        # 모든 기존 TestClient / CI / script 가 변경 없이 동작.
        # ──────────────────────────────────────────────────────────────
        _startup_logger.info(
            "[startup] alembic migration starting "
            "(첫 실행 시 DB 초기화로 1~2분 걸릴 수 있습니다)"
        )
        run_migration_blocking(apply_migrations)
        mig = get_migration_status()
        if mig.state == MigrationState.FAILED:
            # run_migration_blocking 은 traceback 을 log 에 남기고 *return*.
            # 기존 동기 흐름은 lifespan startup 실패를 raise 로 표현해야 하므로
            # 여기서 RuntimeError 로 escalate — 단, 메시지에 secret 0건.
            raise RuntimeError(
                f"alembic migration failed: {mig.error_type or 'Unknown'}"
            )
        _startup_logger.info("[startup] alembic migration complete")
        if cfg.enable_fill_polling:
            poller = _build_and_start_poller()
            _startup_logger.info("[startup] fill_poller started")
        else:
            _startup_logger.info("[startup] fill_poller skipped (enable_fill_polling=false)")
        _startup_logger.info(
            "[startup] backend ready — uvicorn accepting requests on /health, "
            "/api/status, /api/kis-paper/readiness"
        )

    # Restore an explicitly approved, account-scoped PAPER session after a
    # desktop restart. This never creates approval: it only reuses today's
    # persisted Windows-desktop approval, keeps LIVE blocked, and respects the
    # restored emergency stop. start() chooses RUNNING or WAITING_MARKET.
    try:
        from app.api.deps import get_risk_manager
        from app.auto_paper.loop import get_auto_paper_loop
        from app.kis_paper.one_click_session import evaluate_restart_restore
        # Fail-closed: auto-restore only with the one-shot permit written by a
        # *clean* shutdown that matches the current approval and a verified DB.
        # Otherwise the session becomes EXIT_ONLY (new BUY needs re-approval;
        # EOD/exit SELL continues) and this process blocks new BUY.
        decision = evaluate_restart_restore(
            cfg, risk_emergency=bool(getattr(get_risk_manager(), "emergency_stop", False)),
        )
        if decision.get("restore"):
            # next-trading-day approval → WAITING_MARKET armed for that date.
            restored = get_auto_paper_loop().start(armed_for=decision.get("armed_for"))
            _startup_logger.info(
                "[startup] approved PAPER session restored: state=%s",
                getattr(restored.state, "value", restored.state),
            )
        elif decision.get("reason") not in (None, "NO_ACTIVE_SESSION"):
            _startup_logger.warning(
                "[startup] PAPER session NOT auto-restored (reason=%s) - "
                "new BUY requires explicit re-approval; exits/EOD continue",
                decision.get("reason"),
            )
    except Exception as exc:  # fail closed; readiness exposes the reason
        _startup_logger.warning(
            "[startup] approved PAPER session restore skipped (error_type=%s)",
            type(exc).__name__,
        )

    # Emit operator-facing event — backend ready.
    try:
        from app.system.event_log import log_event
        log_event(
            level="INFO", category="SYSTEM", code="BACKEND_READY",
            message="Backend lifespan started — accepting requests.",
            details={"migration_nonblocking": cfg.migration_nonblocking},
        )
    except Exception:  # noqa: BLE001 — event log 실패가 startup 을 막지 않음.
        pass

    # AI Paper background tick driver — *opt-in*, 기본 OFF. flag 가 켜져 있고
    # enable_live_trading=false 일 때만 asyncio task 시작. Paper 전용 — broker /
    # OrderExecutor / route_order 호출 0건. 실패해도 startup 을 막지 않는다.
    bg_driver = None
    try:
        from app.auto_paper.background_driver import get_background_tick_driver
        bg_driver = get_background_tick_driver()
        if bg_driver.start():
            _startup_logger.info(
                "[startup] AI Paper background tick driver started "
                "(opt-in, PAPER only — no broker orders)"
            )
        else:
            _startup_logger.info(
                "[startup] AI Paper background tick driver skipped "
                "(disabled or not eligible; no broker orders)"
            )
    except Exception as exc:  # noqa: BLE001
        _startup_logger.warning(
            "[startup] background tick driver failed (error_type=%s)", type(exc).__name__,
        )

    # Phase 1(2026-12-20): KIS WebSocket 실시간 체결가 — 기본 OFF(KIS_REALTIME_WS_ENABLED).
    #   보유 종목 손절/익절선 돌파 시 엔진 틱만 앞당긴다. 주문 생성 0, LIVE 모드 거부.
    realtime_feed = None
    # 끝난 날의 분봉 디스크 저장 — KIS 시세 모드에서만. 시세 자료만, 실패해도 무해.
    try:
        if str(cfg.market_data_provider or "").strip().lower() == "kis":
            from app.core.runtime_config import _data_dir
            from app.market_data import minute_bar_store
            minute_bar_store.enable(_data_dir() / "minute_bars")
    except Exception as exc:  # noqa: BLE001
        _startup_logger.warning("[startup] minute bar store off (%s)", type(exc).__name__)
    try:
        from app.market.kis_ws import build_feed_from_settings

        def _wake(symbol: str, kind: str, price: float) -> None:
            if bg_driver is not None:
                bg_driver.request_wake(f"{kind}:{symbol}")

        realtime_feed = build_feed_from_settings(cfg, _wake)
        if realtime_feed is not None:
            realtime_feed.start()
            _startup_logger.info("[startup] KIS realtime feed started (H0STCNT0, read-only)")
    except Exception as exc:  # noqa: BLE001
        _startup_logger.warning("[startup] KIS realtime feed failed (error_type=%s)",
                                type(exc).__name__)

    # P0-SAFETY-FIX-V1: EOD guardian — driver 가 꺼져 있어도(EXE 기본·재실행) 프로그램 보유의
    #   장마감 청산 관리를 계속한다. 신규 BUY/스캔 0, 승인(KIS 모의 자동매매 ON) 시에만 시작.
    eod_guardian = None
    try:
        from app.auto_paper.background_driver import get_eod_guardian
        eod_guardian = get_eod_guardian()
        if eod_guardian.start():
            _startup_logger.info("[startup] EOD guardian started (independent of tick driver)")
        else:
            _startup_logger.info("[startup] EOD guardian skipped (disabled or not eligible)")
    except Exception as exc:  # noqa: BLE001
        _startup_logger.warning("[startup] EOD guardian failed (error_type=%s)", type(exc).__name__)

    # MULTI-TF-SHADOW-V1 — *opt-in*, 기본 OFF. results/multi_timeframe 후속 —
    # 5m entry + 60m confirm(Council) 콤보를 read-only 관측(신호빈도 + 슬리피지).
    # broker.place_order / route_order / OrderExecutor 호출 0건.
    mtf_shadow = None
    try:
        if cfg.enable_multi_tf_shadow:
            from app.api.deps import get_broker
            from app.db.session import SessionLocal
            from app.shadow.multi_tf_shadow import MultiTfShadowRunner
            mtf_shadow = MultiTfShadowRunner(
                broker_factory=get_broker,
                session_factory=SessionLocal,
                symbols=cfg.multi_tf_shadow_symbol_list(),
                interval=cfg.multi_tf_shadow_interval_seconds,
            )
            if mtf_shadow.start():
                _startup_logger.info(
                    "[startup] multi-tf shadow started (opt-in, read-only — no broker orders)"
                )
    except Exception as exc:  # noqa: BLE001
        _startup_logger.warning(
            "[startup] multi-tf shadow failed (error_type=%s)", type(exc).__name__,
        )

    mig = get_migration_status()
    _startup_logger.info(
        "[startup] application startup complete; migration=%s db_ready=%s "
        "fill_polling=%s auto_paper_tick=%s live_trading=%s",
        mig.state.value,
        db_is_ready(),
        cfg.enable_fill_polling,
        cfg.enable_ai_paper_background_tick,
        cfg.enable_live_trading,
    )
    try:
        yield
    finally:
        _startup_logger.info("[shutdown] lifespan exit")
        # One-shot restore permit — written ONLY here (clean shutdown). A crash,
        # forced kill or failed write leaves no permit -> next start re-approval.
        try:
            from app.auto_paper.loop import get_auto_paper_loop as _gal
            from app.kis_paper.one_click_session import write_restore_permit
            _permit = write_restore_permit(cfg, loop_state=_gal().status().state)
            _startup_logger.info("[shutdown] restore permit: %s", _permit)
        except Exception as exc:  # noqa: BLE001 — no permit = fail-closed restart.
            _startup_logger.warning("[shutdown] restore permit skipped (%s)",
                                    type(exc).__name__)
        try:
            from app.system.event_log import log_event
            log_event(
                level="INFO", category="SYSTEM", code="BACKEND_SHUTDOWN",
                message="Backend lifespan exiting.",
            )
        except Exception:  # noqa: BLE001
            pass
        if realtime_feed is not None:
            try:
                await realtime_feed.stop()
            except Exception:  # noqa: BLE001 — shutdown 정리는 best-effort.
                pass
        if eod_guardian is not None:
            try:
                await eod_guardian.stop()
            except Exception:  # noqa: BLE001 — shutdown 정리는 best-effort.
                pass
        if bg_driver is not None:
            try:
                await bg_driver.stop()
            except Exception:  # noqa: BLE001 — shutdown 정리는 best-effort.
                pass
        if mtf_shadow is not None:
            try:
                await mtf_shadow.stop()
            except Exception:  # noqa: BLE001 — shutdown 정리는 best-effort.
                pass
        if poller_starter_task is not None and not poller_starter_task.done():
            poller_starter_task.cancel()
            try:
                await poller_starter_task
            except (asyncio.CancelledError, Exception):
                pass
        if poller is not None:
            await poller.stop()
        # P0-SAFETY-FIX-V1: 실행기가 멈춘 뒤 이 프로세스의 EOD lease 해제 — 재시작한 새
        #   프로세스가 lease 만료를 기다리지 않고 바로 EOD 를 이어받는다.
        try:
            from app.system.graceful_shutdown import release_process_eod_leases
            release_process_eod_leases()
        except Exception:  # noqa: BLE001 — shutdown 정리는 best-effort.
            pass


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)

# fix/step1-backend-autoconnect-final: Tauri 데스크톱 webview 는 *cross-origin*
# 으로 backend 에 fetch 한다 (webview origin = `tauri://localhost` /
# `https://tauri.localhost` / `http://tauri.localhost`). 기존 cors_origins 는
# dev 서버 (localhost:5173, 127.0.0.1:5173) 만 포함해 EXE 모드에서 *모든
# fetch 가 CORS 차단* 으로 실패 → frontend 가 backend 를 "offline" 으로 오인.
#
# 본 정규식은 *backend 가 127.0.0.1 loopback 에만 listen 하는 EXE 운영* 가정
# 하에 안전: Tauri webview 의 모든 변형 origin 을 허용 (cross-PC 접근은
# 127.0.0.1 listen 으로 차단). cors_origin_list (env 명시) 는 그대로 유지 —
# dev 서버 / staging 추가 origin 도 동작.
_TAURI_ORIGIN_REGEX = (
    r"^(tauri://localhost"
    r"|https?://tauri\.localhost"
    r"|tauri://[^/]+"
    r"|https?://localhost(:\d+)?"
    r"|https?://127\.0\.0\.1(:\d+)?)$"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_origin_regex=_TAURI_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 체크리스트 #70: 모든 요청을 ApiMetricsRegistry에 ring-buffer 기록.
# 핸들러 응답을 변형하지 않으며 실패는 fail-open (모니터링이 운영을 막지 않음).
app.add_middleware(ApiMetricsMiddleware)


@app.middleware("http")
async def _tag_kis_calls_from_http(request, call_next):
    """관측 전용(Phase 1): 화면/HTTP 요청 처리 중 나간 KIS 호출을 'ui' 로 집계.

    응답·동작은 바꾸지 않는다. 엔진(background driver)·사전조회는 각 task 에서 따로 표시.
    """
    from app.core.rate_limiter import kis_call_source
    with kis_call_source("ui"):
        return await call_next(request)

app.include_router(status_router, prefix="/api")
app.include_router(risk_router, prefix="/api")
app.include_router(broker_router, prefix="/api")
app.include_router(ai_router, prefix="/api")
app.include_router(backtest_router, prefix="/api")
app.include_router(market_router, prefix="/api")
app.include_router(market_state_router, prefix="/api")
app.include_router(approvals_router, prefix="/api")
app.include_router(audit_router, prefix="/api")
app.include_router(live_engine_router, prefix="/api")
app.include_router(virtual_router, prefix="/api")
app.include_router(futures_router, prefix="/api")
app.include_router(reconciliation_router, prefix="/api")
app.include_router(agents_router, prefix="/api")
app.include_router(watchlists_router, prefix="/api")
app.include_router(themes_router, prefix="/api")
app.include_router(governance_router, prefix="/api")
app.include_router(explainability_router, prefix="/api")
app.include_router(paper_router, prefix="/api")
app.include_router(system_router, prefix="/api")
app.include_router(shadow_router, prefix="/api")
app.include_router(ai_assist_router, prefix="/api")
app.include_router(ai_execution_router, prefix="/api")
app.include_router(execution_recommender_router, prefix="/api")
app.include_router(paper_start_explanation_router, prefix="/api")
app.include_router(paper_decision_bridge_router, prefix="/api")
app.include_router(paper_decision_log_router, prefix="/api")
app.include_router(agent_memory_router, prefix="/api")
app.include_router(auto_trader_router, prefix="/api")
app.include_router(auto_paper_router, prefix="/api")
app.include_router(runtime_config_router, prefix="/api")
app.include_router(entry_mode_router, prefix="/api")
app.include_router(theme_filter_router, prefix="/api")
app.include_router(performance_router, prefix="/api")
app.include_router(positions_router, prefix="/api")
app.include_router(agent_dashboard_router, prefix="/api")
app.include_router(briefing_router, prefix="/api")
app.include_router(preflight_router, prefix="/api")
app.include_router(notifications_router, prefix="/api")
app.include_router(rebound_router, prefix="/api")
app.include_router(rebound_mail_router, prefix="/api")
app.include_router(monitoring_router, prefix="/api")
app.include_router(analytics_router, prefix="/api")
app.include_router(reporting_router, prefix="/api")
app.include_router(kis_paper_router, prefix="/api")  # #89
app.include_router(manual_order_router, prefix="/api")
app.include_router(manual_portfolio_router, prefix="/api")
app.include_router(health_router, prefix="/api")
app.include_router(lowfreq_router, prefix="/api")


@app.get("/")
def root() -> dict:
    return {"name": settings.app_name, "status": "ok", "docs": "/docs"}


# fix/desktop-sidecar-runtime-diagnostics: 데스크톱 launcher 가
# /api/status 실패 시 fallback 으로 호출하는 *최소* liveness probe.
# 어떤 DB / monitoring 서비스 의존성 없이 즉시 200 — sidecar 가 살아있다는
# 사실만 확인. Secret / API key / 계좌번호 포함 0건.
#
# fix/desktop-nonblocking-migration-health: `db_ready` / `migration_status`
# 를 추가 — DB 호출 없이 module-level singleton 만 read 하므로 응답 속도는
# 영향 없음. migration 진행 중에도 본 endpoint 는 200 응답.
#
# WINDOWS-ONECLICK-EXE-V1: 신원 필드 — 데스크톱 launcher / frontend 가 8000~8002 에서
# *다른 프로그램* 이나 *이전 버전/다른 실행본* 백엔드를 정상 서비스로 오인하지 않도록
# app_id(고정) · instance_id(프로세스별, launcher 가 주입) · build_commit 를 노출한다.
# Secret 0건 (commit hash / uuid / bool 만).
BACKEND_APP_ID = "agent-trader-backend"
_INSTANCE_ID = os.environ.get("AUTOTRADE_INSTANCE_ID") or __import__("uuid").uuid4().hex


@app.get("/health")
def health() -> dict:
    mig = get_migration_status()
    try:
        from app.system.build_info import get_build_info
        commit = get_build_info().get("commit")
    except Exception:  # noqa: BLE001
        commit = None
    return {
        "ok":               True,
        "status":           "ok",
        "app":              settings.app_name,
        "app_id":           BACKEND_APP_ID,
        "instance_id":      _INSTANCE_ID,
        "build_commit":     commit,
        "pid":              os.getpid(),
        "kis_is_paper":     bool(settings.kis_is_paper),
        "live_trading_enabled": bool(settings.enable_live_trading),
        "db_ready":         db_is_ready(),
        "migration_status": mig.state.value,
    }
