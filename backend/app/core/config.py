from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.modes import OperationMode


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "local"
    app_name: str = "auto-trader-backend"
    default_mode: OperationMode = OperationMode.SIMULATION
    enable_live_trading: bool = False
    enable_ai_execution: bool = False
    enable_futures_live_trading: bool = False
    # 작업 10 — 위험 기능 다중 잠금용 추가 flag. 본 settings 는 값을 carry만
    # 하며 활성 가능 여부 판단은 app.core.feature_flags 에서 다중 조건으로
    # 평가한다. 기본값은 반드시 False — 단일 flag 만으로 활성화 불가.
    enable_crypto_futures_live: bool = False  # 코인 선물 실거래 (stock futures와 *별개*)
    enable_kimp_strategy: bool = False        # 김프(Korean Premium) 전략 모듈 활성
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    database_url: str = "sqlite:///./data/auto_trader.db"
    # market data provider — "mock" (합성), "yfinance" (지연 시세), "kis" (실시간
    # KIS 시세, read-only quote API). **provider="kis" 일 때만** KIS 실시세 기반
    # Paper Auto 가 KIS 모의주문을 전송할 수 있다. mock / yfinance 에서는 KIS
    # 모의주문 전송이 차단된다 (mock 시세로 KIS 주문 전송 금지 — auto_permission
    # 의 KIS_REALTIME_PRICE_REQUIRED 가드).
    market_data_provider: Literal["mock", "yfinance", "kis"] = "mock"

    enable_fill_polling:           bool = False
    fill_polling_interval_seconds: int  = 5

    # PART1-3: Paper 현금/원금/실현손익을 재시작 간 디스크에 영속할지 여부.
    # 안전 flag 5종과 무관 — 모의 잔고 보존용. lifespan 이 이 값을 os.environ
    # 으로 동기화해 capital_state(_persistence_enabled) 가 읽는다 (capital_state
    # 는 get_settings 를 import 하지 않는다는 원칙 유지를 위해 env 경유).
    paper_capital_persist: bool = False

    # fix/desktop-nonblocking-migration-health: 데스크톱 EXE 운영자가 첫 실행 시
    # alembic migration 으로 1~2분 멈춰 보이는 문제 해결을 위한 *opt-in* flag.
    # True 이면 lifespan 이 migration 을 background thread 로 띄우고 즉시 yield
    # → `/health` + `/api/status` 가 첫 응답부터 200 응답. False (default) 이면
    # 기존 동기 동작 유지 — 모든 기존 test / CI / script 가 무회귀.
    # 본 flag 는 *주문 / 안전 flag 와 무관* — 단지 startup 흐름 분기.
    migration_nonblocking: bool = False

    # RiskPolicy thresholds — operator-tunable without code changes.
    # Defaults match RiskPolicy() defaults, so unset env vars preserve behavior.
    risk_max_order_notional:   int = 1_000_000
    risk_max_daily_loss:       int = 200_000
    risk_max_positions:        int = 5
    risk_max_symbol_exposure:  int = 1_500_000
    # 143: 시세 응답이 N초보다 오래된 경우 RiskManager가 REJECTED. broker가 죽었거나
    # 데이터 피드가 멈춘 상태에서의 주문을 차단한다. 너무 짧으면 정상 운영을 방해하고
    # 너무 길면 stale 의미가 흐려진다 — 60초 기본은 KIS 분봉 운영을 가정.
    stale_price_max_age_seconds: int = 60

    # 158: AI 제안의 최소 confidence 임계 (0-100). requested_by_ai=True 주문이
    # signal_confidence < 임계이면 거부. 0이면 검사 비활성 (기본). 운영자가
    # 의도적으로 켜야만 가드가 작동.
    min_ai_confidence: int = 0

    # 159: AI 제안의 explainability invariant. True (기본)이면 requested_by_ai=
    # True 주문이 ai_decision_meta.reasons를 갖지 않으면 RiskManager가 REJECTED.
    # 운영자가 backwards-compat 위해 끌 수 있지만 LIVE 단계에서는 절대 false 금지.
    enforce_ai_reasoning: bool = True

    # 161: AI 제안 rate limit. (strategy, symbol)별 N초 안의 제안 카운트가
    # max_count 이상이면 추가 제안 차단. max_count=0이면 비활성 (기본).
    ai_rate_limit_window_seconds: int = 60
    ai_rate_limit_max_count:      int = 0

    # 174: equity 대비 단일 주문 명목 비율 한도 (%). 0이면 비활성. max_order_notional
    # 이 절대값 한도라면 본 항목은 자본 대비 자동 스케일.
    max_position_size_pct: float = 0.0

    # 175: symbol whitelist. 콤마 구분 문자열로 env 입력 (예: "005930,000660").
    # 빈 문자열이면 비활성 (기본). 비어있지 않으면 미등록 symbol 주문 거부.
    symbol_whitelist: str = ""

    # 176: 한국 시장 시간(09:00–15:30 KST 평일) 외 주문 거부. False면 비활성 (기본).
    enforce_market_hours: bool = False

    # 177: 시스템 전체 주문 rate limit (strategy / AI / manual 통합). 0이면 비활성.
    global_rate_limit_window_seconds: int = 60
    global_rate_limit_max_count:      int = 0

    # 178: AI 주문 kill-switch. emergency_stop과 별개로 AI만 차단. 기본 False.
    disable_ai_orders: bool = False

    # 179: 총 노출 한도 (모든 보유 포지션 합). max_symbol_exposure가 종목별 한도라면
    # 본 항목은 전체 합. 절대값(원) + 자본 대비 비율(%) 별도 옵션. 0이면 비활성.
    max_total_exposure:     int   = 0
    max_total_exposure_pct: float = 0.0

    # 181: 종목별 노출의 자본 대비 % 한도 (max_symbol_exposure 절대값에 보완).
    max_symbol_exposure_pct: float = 0.0

    # 182: N건 연속 REJECTED 발생 시 자동 emergency_stop. 0이면 비활성. 권장 5~10.
    auto_stop_consecutive_rejections: int = 0

    # 183: 일일(KST date) 최대 주문 횟수 한도. 0이면 비활성.
    max_orders_per_day: int = 0

    # Consecutive-loss circuit breaker. Defaults enable observation/blocking only
    # in non-live execution surfaces first: SIMULATION, PAPER, and LIVE_SHADOW.
    # Cooldown is *time*-based (elapsed minutes since the losing streak's last
    # closed trade), not attempt-count-based — with a 300-symbol/30s-tick scan,
    # an attempt-count cooldown exhausts within a single tick (measured median
    # ~10min at 35-symbol backtest scale, ~1min projected at 300-symbol scale),
    # defeating the "rest for a while" intent. 60min default is backtest-chosen
    # (results/circuit_breaker/time_cooldown_revalidation.md) — captures ~97%
    # of the max achievable cumulative-return improvement across 15~180min
    # while keeping skipped-candidate win-rate clearly below baseline (16.6%
    # vs 39.9%), i.e. still discriminating bad candidates rather than
    # over-blocking recoveries.
    risk_consecutive_loss_limit: int = 5
    risk_consecutive_loss_cooldown_minutes: int = 60
    risk_consecutive_loss_modes: str = "SIMULATION,PAPER,LIVE_SHADOW"

    def risk_consecutive_loss_mode_set(self) -> set[str]:
        if not self.risk_consecutive_loss_modes:
            return set()
        return {
            m.strip().upper()
            for m in self.risk_consecutive_loss_modes.split(",")
            if m.strip()
        }

    # AI Paper background tick driver — *opt-in*, 기본 OFF. RUNNING + 장중 +
    # PAPER/SIM 모드일 때만 N초마다 run-once diagnostic 파이프라인을 자동 반복
    # 실행한다. **실거래 주문 권한이 아니다** — broker / OrderExecutor /
    # route_order 를 호출하지 않으며, Paper 가상 후보 / dry-run 까지만. LIVE 와
    # 무관하고 `enable_live_trading=true` 면 driver 는 *절대 실행되지 않는다*.
    enable_ai_paper_background_tick: bool = False
    ai_paper_tick_interval_seconds:  int  = 30
    # 일일(KST date) 최대 자동 tick 횟수. 0이면 무제한 (장중 내내).
    ai_paper_tick_max_per_day:       int  = 0
    # True (기본) 이면 ledger 에 체결처럼 반영하지 않고 판단/사유만 기록.
    ai_paper_tick_dry_run:           bool = True
    # Paper 모의 *체결 시뮬레이션* 허용 — 기본 OFF. True + dry_run=false 일 때만
    # VirtualOrder 생성 + Paper fill simulator 까지 진행 (실거래 아님, broker
    # 호출 0건). False 면 가상 후보 생성/체결 없이 판단/사유만 기록.
    ai_paper_allow_simulated_fills:  bool  = False
    # Paper 체결 시뮬 슬리피지 (bps). 0 (기본) 이면 현재가 그대로 체결.
    ai_paper_fill_slippage_bps:      float = 0.0

    # KIS Paper Auto Trading — 한투 *모의투자* API 자동주문. **실거래 권한이
    # 아니다.** 기본 OFF. True + dry_run=false 일 때만 KIS 모의투자 API 로 실제
    # 모의 주문을 전송한다 (모의 계좌, 실제 돈 0원). KIS_IS_PAPER=true +
    # ENABLE_LIVE_TRADING=false 가 *반드시* 필요 — 둘 중 하나라도 어긋나면 차단.
    # 주문은 기존 sanctioned 경로(route_order → RiskManager → PermissionGate →
    # OrderExecutor → KisBrokerAdapter.place_order(is_paper=True))를 통과한다.
    enable_kis_paper_auto_trading:   bool  = False
    # True (기본) 이면 주문 전송 직전까지만 검증하고 KIS API 호출 0건
    # (KIS_PAPER_DRY_RUN_OK). False 일 때만 실제 KIS 모의투자 주문 전송.
    kis_paper_auto_order_dry_run:    bool  = True
    kis_paper_auto_max_orders_per_day: int = 10
    # V3(2026-10-23): KIS 모의 주문 API 형식. "legacy"(기본 — VTTC0802U/0801U, 운영 체결
    #   이력 있음) | "current"(KIS 공식 샘플 — VTTC0012U/0011U + EXCG_ID_DVSN_CD=KRX).
    #   리허설에서 current 접수·체결을 확인한 뒤에만 전환. 모의 전용(실전 TR 미정의).
    kis_paper_order_api_format:        str = "legacy"
    # FIRST-ORDER-PREFLIGHT-01: run-once 입력가 vs 서버 조회가 허용 괴리(%).
    kis_paper_run_once_max_price_deviation_pct: float = 1.0
    # 첫 실사용 리허설 가드 — True 면 프로그램 신규 BUY 는 지정 종목·하루 누적 수량
    #   상한 이내만(run-once 전용), 자동 스캔 BUY 는 전면 차단. SELL(일반·EOD)은 무제한
    #   허용(보유 이내). 기본 OFF.
    kis_paper_rehearsal_mode:          bool = False
    kis_paper_rehearsal_symbol:        str  = "005930"
    kis_paper_rehearsal_max_buy_qty:   int  = 1
    # PAPER-only hard ceiling; user-selected per-symbol budget defaults to 1M.
    kis_paper_auto_max_order_notional: int = 2_000_000
    # 주문 허용 시간창 (KST "HH:MM"). 장 시작 직후/마감 직전 변동성 회피.
    kis_paper_auto_order_window_start: str = "09:05"
    # E1(2026-06-10): 14:50→15:20 — 동시호가(15:20~30) 직전까지 연속매매 허용(하루 승인).
    #   auto_permission 윈도 게이트 *코드는 미수정*, 설정값만. 15:20 이후 신규 진입은
    #   청산 기회가 짧을 수 있음(동시호가/익일) — 설정 성격으로 인지.
    # KIS-PAPER-INTRADAY-FLAT-BY-CLOSE-V1(2026-10-23): 15:20→14:30. 이제 이 값은
    #   *신규 BUY 진입 마감* 전용이다 (SELL 청산은 auto_permission 에서 분리 — 14:30
    #   이후에도 보유 청산 가능). 실효 마감 = min(본 값, 정규장 close − buy_cutoff 분).
    kis_paper_auto_order_window_end:   str = "14:30"
    # 정규장 close 기준 신규 BUY 마감 오프셋(분). 15:30 − 60 = 14:30. 특수일(수능 등
    #   16:30 폐장)엔 마감도 같이 이동. intraday_session 이 단일 진실.
    kis_paper_buy_cutoff_minutes_before_close: int = 60
    # ── EOD 당일 청산 (overnight positions = 0 목표) ───────────────────────────
    # 프로그램(kis_paper_auto) 관리 보유만 15:00 사전점검·단계적 청산 → 15:15 전량 강제
    #   청산. 수동/타 모듈 보유는 대상 아님. 실제 주문은 기존 opt-in(enable_kis_paper_auto_
    #   trading + dry_run false + KIS_IS_PAPER=true + 실거래 OFF)이 모두 충족될 때만 전송.
    # V2(2026-10-23): EOD 를 *조용히 끄는* 설정(flatten_enabled / when_loop_stopped)은
    #   제거했다 — 당일 단타 모드에선 KIS 안전 게이트를 통과하는 한 항상 관리된다.
    #   강제청산 시작 오프셋은 [12, 30]분으로 클램프(0/과대값으로 끄기 불가).
    kis_paper_eod_flatten_minutes_before_close: int = 15
    # 15:00~15:15 단계적 청산 — tick 당 매도 종목 수 (손실 큰 종목부터).
    kis_paper_eod_staged_symbols_per_step: int = 2
    # 15:20~15:30 종가 단일가 구간의 신규 청산 주문 — KIS *모의* 서버의 단일가 시장가
    #   접수 여부가 공식 문서로 확인되지 않아 기본 OFF (운영자 리허설로 확인 후 ON).
    kis_paper_eod_closing_auction_orders_enabled: bool = False
    # 종목당 EOD 매도 재시도 상한 (거부/실패 시). 중복 매도 방지는 미체결 대조 + lease.
    kis_paper_eod_max_attempts_per_symbol: int = 3
    # 단일 *청산* SELL 1회 명목 한도 — 0 = 보유수량이 유일한 상한 (진입 한도와 분리).
    kis_paper_auto_max_exit_order_notional: int = 0
    # KRX 휴장일 override JSON 경로 (빈 값 = 내장 달력만). 형식은 intraday_session 참조.
    krx_calendar_override_path:         str = ""
    # 신호 품질 최소 기준 (자동주문 진입 게이트).
    kis_paper_auto_min_confidence:    float = 0.6   # 0~1
    kis_paper_auto_min_quality_score: int   = 60    # 0~100
    # KIS 모의 체결 조회 polling — 기본 OFF (안전). enable_fill_polling 와 별개.
    kis_paper_fill_polling:           bool  = False
    kis_paper_fill_poll_interval_seconds: int = 10

    # ── KIS Realtime Paper Auto V2 ─────────────────────────────────────────
    # 정상 Paper Auto 운용 한도 (smoke mode 아님). 조건 충족 시 *여러 종목* 을
    # 리스크 한도 내에서 KIS 모의주문. 본 값들은 KIS 모의 한도일 뿐 실거래 한도가
    # 아니다 — is_live_authorization 은 항상 False.
    kis_paper_max_concurrent_positions: int = 5
    kis_paper_per_symbol_notional_krw:  int = 1_000_000
    kis_paper_daily_buy_limit_krw:      int = 10_000_000
    # 손절/익절 기본 % (양수 magnitude — 손절 2.0=−2%, 익절 3.5=+3.5%). 런타임
    #   오버라이드(stop_loss_pct/take_profit_pct, %APPDATA% override)로 장중 변경 가능.
    #   봇 council 이 *매 사이클* effective getter 로 읽어 신규 진입 + 보유 포지션
    #   청산 판단에 모두 반영(profile 무관 — 단일 진실). 2026-06-10 기본값 하향.
    kis_paper_default_stop_loss_pct:    float = 2.0
    kis_paper_default_take_profit_pct:  float = 3.5
    # 1 tick 당 신규 진입 허용 종목 수 (버스트 방지). 0/음수는 1 로 보정.
    kis_paper_max_new_positions_per_tick: int = 1
    # 1 tick 당 KIS 실시세 조회 종목 수 상한 (rate limit 보호). 0/과대값은
    #   _scan_universe_symbols 가 클램프(전종목 폭주 차단) — scan_cap_max 참조.
    kis_paper_scan_max_symbols:         int = 10
    # 종목 풀 확장(100→400) — 단계 롤아웃. 풀 크기 = TOP402[:size]. 100/200/400 만
    #   유효(그 외 100 클램프). cap(scan_max_symbols)과 무관 — 스캔 *후보 범위*.
    #   런타임 변경은 runtime_config(effective_universe_size) 우선.
    kis_paper_universe_size:            int = 100
    # 유니버스 소스 — "auto"(시총 상위 TOP402) | "watchlist"(활성 watchlist 종목).
    #   런타임 변경은 runtime_config(effective_universe_mode) 우선.
    kis_paper_universe_mode:            str = "auto"
    # tick당 스캔 *절대 상한* — cap 폭주(전종목 스캔, 40× 부하) 방지 가드.
    kis_paper_scan_cap_max:             int = 30
    # Smoke mode — *정상 Paper Auto 의 하위 제한 모드*. True 면 단일 종목 / 1주 /
    # 1건만 (최초 안전 확인용). 정상 운용에서는 반드시 false.
    kis_paper_smoke_mode:               bool = False
    kis_paper_smoke_symbol:             str  = "005930"
    kis_paper_smoke_qty:                int  = 1

    # KIS-PAPER-REAL-TICK-RUNNER-WIRING-V1 — quick/slow one-click 모드의 tick_runner
    # 를 *V2 다종목 KIS 실시간 스캔* 으로 흘려보낼지 여부. default False (안전,
    # 기존 단일 종목 live_runner 사용). True 로 켜야만 다종목 실시간 시세 스캔으로
    # 진입한다. 본 flag 는 *실거래 활성화* 와 *전혀 무관* — 모든 KIS 모의주문은
    # 여전히 KIS_IS_PAPER=true / ENABLE_LIVE_TRADING=false 가 강제된다.
    use_real_tick_runner:               bool = False

    # MULTI-TF-SHADOW-V1 — 5분봉 entry + 60분봉 confirm(Council) 콤보를 read-only로
    # 관측(신호 빈도 + 실제 슬리피지 측정, results/multi_timeframe/design.md 후속).
    # 기본 OFF. 켜도 broker.place_order/route_order/OrderExecutor 호출 0건 —
    # fetch_realtime_quote/inquire-time-dailychartprice(둘 다 read-only 시세)만
    # 호출하며 기존 shared rate limiter를 그대로 통과한다(별도 우회 0).
    enable_multi_tf_shadow:              bool = False
    # 관측 대상 종목(콤마) — 기본 8종목(부하 최소화, results/timeframe_test 35종목
    # 백테스트와 겹치는 대형주 위주). 빈 값이면 shadow 비활성.
    multi_tf_shadow_symbols:             str  = "005930,000660,005380,035420,373220,000270,006400,035720"
    multi_tf_shadow_interval_seconds:    int  = 300   # 5분 tick(entry TF와 동일 주기)

    def multi_tf_shadow_symbol_list(self) -> list[str]:
        if not self.multi_tf_shadow_symbols:
            return []
        return [s.strip() for s in self.multi_tf_shadow_symbols.split(",") if s.strip()]

    def symbol_whitelist_set(self) -> set[str]:
        """env 콤마 문자열을 set으로 파싱. 공백 strip."""
        if not self.symbol_whitelist:
            return set()
        return {s.strip() for s in self.symbol_whitelist.split(",") if s.strip()}

    # 167: PendingApproval TTL. 0이면 만료 안 함 (기본). 운영자가 명시적으로
    # 켜야만 자동 EXPIRED 전환. 권장 600~1800 (10~30분) — 시세 stale 임계와 맞춤.
    approval_ttl_seconds: int = 0

    kis_app_key: str = ""
    kis_app_secret: str = ""
    kis_account_no: str = ""
    # KIS 계좌상품코드 (모의/실 공통). 국내주식 현금은 통상 "01".
    # default "01" — 운영자가 backend/.env 에서 override 가능. *Secret 아님*
    # (계좌 *번호* 가 아니라 상품 구분 코드) 이므로 readiness 응답에 노출 가능.
    kis_product_code: str = "01"
    kis_is_paper: bool = True
    # Phase 1(2026-12-20): KIS WebSocket 실시간 체결가 — 기본 OFF. 켜면 보유 종목이
    #   손절/익절선을 넘을 때 엔진 틱을 즉시 깨운다(주문은 기존 경로만). LIVE 모드 거부.
    kis_realtime_ws_enabled: bool = False

    # #42: Paper Trading 사용할 broker 종류. "MOCK" 또는 "KIS_PAPER".
    # default 빈 문자열 — `_default_paper_broker_kind`가 default_mode + kis_is_paper
    # 로 자동 추론. 운영자가 명시 override 가능.
    paper_broker_kind: str = ""
    # KIS 모의투자 quote API documented rate limit = 2 req/s. 이전 default(5/1.0)
    # 는 EGW00201("초당 거래건수 초과") cascade 의 직접 원인이었다 — V2 다종목 scan
    # 이 1~2 tick 만에 quote 호출 5+회 발사 후 KIS 가 500 응답 → engine 자동중단.
    # 안전 margin 포함 2 req per 1.1s (≈ 1.8 req/s) 로 default 조정. 운영자가
    # 필요 시 KIS_RATE_LIMIT_CALLS / KIS_RATE_LIMIT_WINDOW_SECONDS 로 override.
    # EGW00201 회귀(2026-06-08, 4,069건): 캡한 1.8/초(2건/1.1s)에서도 KIS 모의가
    #   거부 → 실한도가 그보다 낮음. 연속 2건 버스트를 없애고(1건/window) ~0.9/초로
    #   낮춰 모의 실한도 아래로 둔다. (판단로직·주문경로·안전플래그 미접촉.)
    kis_rate_limit_calls:          int   = 1
    kis_rate_limit_window_seconds: float = 1.1

    # EGW00201 후속 (2026-06-02): 다종목 scan 은 동일 tick 안에서 잔고를 종목마다
    # 다시 조회하고(잔고는 tick 내 사실상 불변) 같은 종목 시세를 scan + route_order
    # 가 중복 조회한다 — 06-02 EGW00201 141건 중 138건이 balance/quote 였다. 읽기
    # 전용 quote/balance 응답을 *짧게* 캐싱해 중복 호출을 제거한다.
    #   - TTL 은 STALE_PRICE_MAX_AGE_SECONDS(60) 보다 *훨씬* 짧게 둬 시세 신선도를
    #     해치지 않는다(캐시된 Quote 는 원래 조회 timestamp 를 보존 — stale 판정 정직).
    #   - 0 이면 캐싱 비활성(기존 동작). 주문 체결 후에는 balance 캐시를 즉시 무효화.
    #   2026-06-08: TTL(1.5/5s)이 틱 소요시간(~10-20s)보다 짧아 같은 틱 안에서
    #     만료 → 시세 2.2회/종목·잔고 6.4회/틱 중복 재조회(EGW00201 기여). 틱주기
    #     (30s)보다는 짧고 stale 가드(60s)보다도 짧은 20s 로 올려 *틱 내* 재조회를
    #     1회로 묶는다(틱 시작마다 fresh, 다음 틱은 만료되어 다시 fresh).
    kis_quote_cache_ttl_seconds:   float = 20.0
    kis_balance_cache_ttl_seconds: float = 20.0

    openai_api_key: str = ""
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-4-6"
    anthropic_max_retries:    int   = 2
    anthropic_timeout_seconds: float = 30.0

    # #64: Notifications. *Secret 보관 위치는 본 settings + backend .env 만*.
    # frontend / docs / git에 token 또는 chat_id를 저장하지 않는다.
    notifications_enabled:                  bool  = False
    notifications_min_severity:             str   = "INFO"   # DEBUG/INFO/WARN/CRITICAL
    notifications_dedupe_window_seconds:    int   = 60
    notifications_always_send_critical:     bool  = True
    telegram_bot_token:        str = ""      # backend/.env only — never log
    telegram_chat_id:          str = ""
    telegram_timeout_seconds:  float = 5.0
    telegram_max_retries:      int   = 1

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
