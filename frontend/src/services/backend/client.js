// fix/frontend-detects-fallback-backend-port:
// backend sidecar 가 8000 stale port 충돌 시 8001/8002 로 fallback bind 한다.
// frontend 도 동일 순서로 multi-port probe 후 *성공한 포트* 의 baseUrl 을
// 전역 API client 에 반영해 이후 모든 호출 (감사 / 에이전트 / 대시보드 /
// auto-paper) 이 같은 포트를 사용한다.
import {
  IDENTITY_REASON_KO,
  fetchHealth,
  isTauriRuntime,
  judgeBackendIdentity,
  orderPorts,
  readDesktopPortInfo,
} from "../../desktop/backendIdentity";

const DEFAULT_BACKEND_URL = "http://127.0.0.1:8000";
const FALLBACK_PORTS = [8000, 8001, 8002];

let _currentBackendBaseUrl =
  (typeof import.meta !== "undefined" && import.meta.env?.VITE_BACKEND_URL) ||
  DEFAULT_BACKEND_URL;

export function getBackendBaseUrl() {
  return _currentBackendBaseUrl;
}

export function setBackendBaseUrl(url) {
  if (typeof url !== "string" || !url) return;
  _currentBackendBaseUrl = url;
}

export function resetBackendBaseUrl() {
  // 테스트 / 운영자 명시 reset 용 — env / default 로 복귀.
  _currentBackendBaseUrl =
    (typeof import.meta !== "undefined" && import.meta.env?.VITE_BACKEND_URL) ||
    DEFAULT_BACKEND_URL;
}

/**
 * 8000 → 8001 → 8002 순서로 GET /api/status (or /health fallback) 를 시도해
 * 첫 success 의 baseUrl 을 전역에 set. caller 가 명시적으로 호출.
 *
 * 반환: { ok, baseUrl, port, viaHealth } / 실패: { ok: false, error }.
 * 본 함수는 *어떤 broker / 실거래 API 도 호출하지 않는다*.
 */
export async function discoverBackendBaseUrl({
  ports = FALLBACK_PORTS,
  fetchImpl = (typeof globalThis !== "undefined" && globalThis.fetch),
  // WINDOWS-ONECLICK-EXE-V1: 데스크톱(EXE)에서는 이번 실행본 신원 검사를 강제.
  //   테스트/웹 모드는 기본 false (종전 동작). desktopPortInfo 주입 가능(테스트).
  requireIdentity = isTauriRuntime(),
  desktopPortInfo,
} = {}) {
  if (typeof fetchImpl !== "function") {
    return { ok: false, error: "fetch not available" };
  }
  let expectedInstanceId = null;
  if (requireIdentity) {
    const info = desktopPortInfo !== undefined ? desktopPortInfo : await readDesktopPortInfo();
    if (info) {
      ports = orderPorts(ports, info.port);
      expectedInstanceId = info.instanceId;
    }
  }
  let lastError = "no ports tried";
  for (const port of ports) {
    const baseUrl = `http://127.0.0.1:${port}`;
    if (requireIdentity) {
      const verdict = judgeBackendIdentity(await fetchHealth(baseUrl, fetchImpl),
        { expectedInstanceId });
      if (!verdict.ok) {
        lastError = `${verdict.reason}: ${IDENTITY_REASON_KO[verdict.reason] || ""}`;
        continue;
      }
    }
    try {
      const sres = await fetchImpl(`${baseUrl}/api/status`);
      if (sres && sres.ok) {
        setBackendBaseUrl(baseUrl);
        return { ok: true, baseUrl, port, viaHealth: false };
      }
      // /api/status 실패 → /health fallback (PR #25)
      try {
        const hres = await fetchImpl(`${baseUrl}/health`);
        if (hres && hres.ok) {
          setBackendBaseUrl(baseUrl);
          return { ok: true, baseUrl, port, viaHealth: true };
        }
      } catch (he) {
        lastError = he?.message || String(he);
      }
      lastError = `http ${sres?.status}`;
    } catch (e) {
      lastError = e?.message || String(e);
    }
  }
  return { ok: false, error: lastError };
}

// Format the FastAPI HTTPException detail into something an operator can read
// without having to mentally parse JSON. Structured server errors get
// dedicated wording; everything else falls back to JSON stringify so we don't
// accidentally swallow useful diagnostic data.
export function formatBackendErrorDetail(detail) {
  if (detail == null) return null;
  if (typeof detail === "string") return detail;
  if (detail.error === "risk_check_failed_at_approve" && Array.isArray(detail.reasons)) {
    // 070: re-eval at approve time blocked execution. Keep the operator-facing
    // wording focused on the cause, not the internal error code.
    return `승인 시점 재평가에서 거부됨: ${detail.reasons.join(" / ")}`;
  }
  if (Array.isArray(detail.reasons)) {
    return detail.reasons.join(" / ");
  }
  return JSON.stringify(detail);
}

export async function backendFetch(path, options = {}) {
  // *매 호출* 시점에 현재 baseUrl 사용 — discoverBackendBaseUrl 이 바뀐 후
  // 모든 후속 호출이 자동으로 새 포트로 향함.
  const res = await fetch(`${_currentBackendBaseUrl}${path}`, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!res.ok) {
    let body = null;
    try { body = await res.json(); } catch { /* non-JSON error body */ }
    // FastAPI wraps errors in {detail: ...}. Fall back to the body itself if
    // a different layer (proxy, middleware) returned a flat object.
    const detail = body?.detail ?? body;
    const message = formatBackendErrorDetail(detail) || `Backend API error: ${res.status}`;
    const err = new Error(message);
    err.status = res.status;
    err.detail = detail;
    throw err;
  }
  if (res.status === 204) return null;
  return res.json();
}

export const backendApi = {
  getStatus: () => backendFetch("/api/status"),
  // #70/#71/#72: 실매매 기본 OFF + KIS Paper/Live 분리 + Live Capital Review 상태
  //   (read-only — 실전 활성화/주문 0건).
  liveSafetyStatus: () => backendFetch("/api/status/live-safety"),
  // BUILD-01: 최종 빌드 전 전체 프로그램 정합성 점검 (read-only, offline/fake).
  programIntegrity: () => backendFetch("/api/system/program-integrity"),
  // BUILD-02A: 장 열리기 전 사전 검증 (read-only, fast mode — 실제 KIS API 0건).
  premarketReadiness: () => backendFetch("/api/system/premarket-readiness"),
  // BUILD-02B-0: KIS 모의 AI 자동매매 전체 코드 감사 (read-only, offline/fake).
  kisPaperAutotradeAudit: () => backendFetch("/api/system/kis-paper-autotrade-audit"),
  // AI Paper Auto Loop + Desktop health.
  // 모든 경로는 PAPER/SIMULATION 한정 — broker.place_order 호출 0건.
  desktopHealth:          () => backendFetch("/api/desktop/health"),
  autoPaperStatus:        () => backendFetch("/api/auto-paper/status"),
  // 실시간 현황판("지금 AI가 하는 일") — read-only 최근 판단 로그. broker 호출 0건.
  paperDecisionLog:       (limit = 12) =>
    backendFetch(`/api/auto-paper/decision-log?limit=${limit}`),
  // P-16: Paper 자금 설정 영구 저장 — 사용자 설정 폴더(.env 와 분리).
  //       민감정보 저장 0건, broker.place_order 호출 0건.
  paperCapitalSettingsGet:   () =>
    backendFetch("/api/auto-paper/paper-capital-settings"),
  paperCapitalSettingsSave:  (body = {}) =>
    backendFetch("/api/auto-paper/paper-capital-settings", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  paperCapitalSettingsReset: () =>
    backendFetch("/api/auto-paper/paper-capital-settings/reset", {
      method: "POST",
    }),
  // P-01: Paper 시드머니 설정 — Paper 전용, 실전 계좌와 무관.
  paperCapitalConfig:     () => backendFetch("/api/auto-paper/capital-config"),
  // 라이브 포지션 상황판 + 수동 전량 매도.
  positionsLive:          () => backendFetch("/api/positions/live"),
  positionsShadowFilter:  () => backendFetch("/api/positions/shadow-filter"),
  positionSellAll:        (symbol) =>
    backendFetch(`/api/positions/${encodeURIComponent(symbol)}/sell-all`, { method: "POST" }),
  // 설계 B 조각 1: 수동 매수(직접 보유) — route_order 경유, trade_reason=manual_buy.
  manualBuy:              (symbol, quantity) =>
    backendFetch("/api/positions/manual-buy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol, quantity }),
    }),
  // Task D: 수동 매매 통합 엔드포인트 (BUY/SELL) — /api/manual-order 경유.
  manualOrder:            ({ symbol, side, quantity }) =>
    backendFetch("/api/manual-order", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol, side, quantity }),
    }),
  manualOrderQuote:       (symbol) =>
    backendFetch(`/api/manual-order/quote/${encodeURIComponent(symbol)}`),
  manualOrderUniverse:    () => backendFetch("/api/manual-order/universe"),
  // 수동 포트폴리오 — 직접 보유 현황 + 기간 손익 (read-only).
  manualPortfolioSummary: ({ period = "today", from, to } = {}) => {
    const qs = new URLSearchParams({ period });
    if (from) qs.set("from", from);
    if (to)   qs.set("to", to);
    return backendFetch(`/api/manual-portfolio/summary?${qs}`);
  },
  // 성과 대시보드 (읽기 전용 집계). 탭 전환/수동 새로고침 시에만 조회.
  performanceGet:         ({ period = "daily", from, to } = {}) => {
    const qs = new URLSearchParams({ period });
    if (from) qs.set("from", from);
    if (to) qs.set("to", to);
    return backendFetch(`/api/performance?${qs.toString()}`);
  },
  performanceReview: ({ period = "all" } = {}) =>
    backendFetch(`/api/performance/review?period=${encodeURIComponent(period)}`),
  performanceByTechnique: ({ period = "daily" } = {}) =>
    backendFetch(`/api/performance/by-technique?period=${encodeURIComponent(period)}`),
  // AI 에이전트 대시보드 (읽기 전용).
  agentFunnel:      ({ period = "daily" } = {}) => backendFetch(`/api/agent/funnel?period=${encodeURIComponent(period)}`),
  agentCalibration: ({ period = "daily" } = {}) => backendFetch(`/api/agent/calibration?period=${encodeURIComponent(period)}`),
  agentShadow:      ({ period = "daily" } = {}) => backendFetch(`/api/agent/shadow?period=${encodeURIComponent(period)}`),
  agentLearning:    ({ period = "daily" } = {}) => backendFetch(`/api/agent/learning?period=${encodeURIComponent(period)}`),
  // B1/B2 아침 브리핑 (읽기 전용).
  briefingMarkets:   () => backendFetch("/api/briefing/markets"),
  briefingHeadlines: () => backendFetch("/api/briefing/headlines"),
  // 테마 브리핑 2단계: 전일 미국 테마 ETF/지수 등락률(정보 표시 전용, 자동 토글 없음).
  briefingThemes:    () => backendFetch("/api/briefing/themes"),
  // ★key 명을 `preflightStatus` 로 — 아래(#63)에 이미 `preflight:`(/api/system/preflight,
  //   EXE smoke)가 있어 같은 객체의 중복 키로 *뒤엣것이 이김* → 홈 출발전점검 패널이
  //   엉뚱한 /api/system/preflight(다른 shape)를 때려 "불러오지 못했어요"에 갇혔다.
  preflightStatus:   () => backendFetch("/api/preflight"),
  // 장중 런타임 설정 (동시진입 종목 수 / 종목당 투자금) — 2개 전용.
  runtimeConfigGet:       () => backendFetch("/api/runtime-config"),
  runtimeConfigPut:       (body) =>
    backendFetch("/api/runtime-config", {
      method: "PUT",
      body: JSON.stringify(body || {}),
    }),
  // 관찰 후 진입(OBSERVE_THEN_ENTER) — 진입 조건 설정 / 진입 후보 / 탈락 집계 / 비교.
  runtimeEntryConfigGet:  () => backendFetch("/api/runtime-config/entry"),
  runtimeEntryConfigPut:  (body) =>
    backendFetch("/api/runtime-config/entry", {
      method: "PUT",
      body: JSON.stringify(body || {}),
    }),
  // ETF 추세(월 1회) 목표 비중 — 읽기 전용, 주문 없음.
  lowfreqEtfTrend: (budgetKrw) => backendFetch(`/api/lowfreq/etf-trend?budget_krw=${budgetKrw}`),
  autoPaperEntryCandidates: () => backendFetch("/api/auto-paper/entry-candidates"),
  autoPaperEntryRejections: () => backendFetch("/api/auto-paper/entry-rejections"),
  autoPaperEntryModeComparison: ({ start, end } = {}) => {
    const q = new URLSearchParams();
    if (start) q.set("start", start);
    if (end) q.set("end", end);
    const qs = q.toString();
    return backendFetch(`/api/auto-paper/entry-mode-comparison${qs ? `?${qs}` : ""}`);
  },
  runtimeProfilePut:      (profile) =>
    backendFetch("/api/runtime-config/profile", {
      method: "PUT",
      body: JSON.stringify({ profile }),
    }),
  themeFilterGet:         () => backendFetch("/api/theme-filter"),
  themeFilterPatch:       (themeId, body) =>
    backendFetch(`/api/theme-filter/${encodeURIComponent(themeId)}`, {
      method: "PATCH",
      body: JSON.stringify(body || {}),
    }),
  setPaperCapitalConfig:  ({ initialCash, fallbackToDefault = false } = {}) =>
    backendFetch("/api/auto-paper/capital-config", {
      method: "POST",
      body: JSON.stringify({
        initial_cash: initialCash,
        fallback_to_default: fallbackToDefault,
      }),
    }),
  // P-02: 종목당 한도 설정 — Paper 전용, 실전 주문금액 아님.
  setPaperPerSymbolAllocation: ({
    mode = null,
    perSymbolMaxKrw = null,
    perSymbolMaxPct = null,
    fallbackToDefault = false,
  } = {}) =>
    backendFetch("/api/auto-paper/per-symbol-allocation", {
      method: "POST",
      body: JSON.stringify({
        mode,
        per_symbol_max_krw: perSymbolMaxKrw,
        per_symbol_max_pct: perSymbolMaxPct,
        fallback_to_default: fallbackToDefault,
      }),
    }),
  // P-03: 최대 동시 보유 종목 수 — Paper 전용, 실전 주문 한도 아님.
  setPaperMaxConcurrentPositions: ({ maxConcurrentPositions, fallbackToDefault = false } = {}) =>
    backendFetch("/api/auto-paper/max-concurrent-positions", {
      method: "POST",
      body: JSON.stringify({
        max_concurrent_positions: maxConcurrentPositions,
        fallback_to_default: fallbackToDefault,
      }),
    }),
  previewPaperConcurrentBuy: ({ action = "BUY", symbol = null, currentHeldSymbols = [] } = {}) =>
    backendFetch("/api/auto-paper/max-concurrent-positions/preview", {
      method: "POST",
      body: JSON.stringify({
        action,
        symbol,
        current_held_symbols: currentHeldSymbols,
      }),
    }),
  // P-04: Paper BUY 후보 affordability 사전 검사 — advisory.
  previewPaperAffordability: ({
    action = "BUY",
    symbol = null,
    price = null,
    availableCashKrw = 0,
    currentHeldSymbols = [],
    effectivePerSymbolCapKrw = null,
    maxConcurrentPositions = null,
  } = {}) =>
    backendFetch("/api/auto-paper/affordability/preview", {
      method: "POST",
      body: JSON.stringify({
        action,
        symbol,
        price,
        available_cash_krw: availableCashKrw,
        current_held_symbols: currentHeldSymbols,
        effective_per_symbol_cap_krw: effectivePerSymbolCapKrw,
        max_concurrent_positions: maxConcurrentPositions,
      }),
    }),
  // P-05: Paper 최소 1주 매수 가드 — 정수/floor 강제. advisory.
  validatePaperMinLot: ({ action = "BUY", symbol = null, quantity = null } = {}) =>
    backendFetch("/api/auto-paper/min-lot/validate", {
      method: "POST",
      body: JSON.stringify({ action, symbol, quantity }),
    }),
  paperMinLotPreview: () => backendFetch("/api/auto-paper/min-lot/preview"),
  // P-06: 고가주 처리 정책 사전 advisory (EXCLUDE / HOLD / INCREASE_BUDGET_HINT).
  // policy 미지정 시 backend 가 default EXCLUDE 적용.
  previewPaperHighPrice: ({
    action = "BUY",
    symbol = null,
    price = null,
    policy = null,
    effectivePerSymbolCapKrw = null,
  } = {}) =>
    backendFetch("/api/auto-paper/high-price/preview", {
      method: "POST",
      body: JSON.stringify({
        action,
        symbol,
        price,
        policy,
        effective_per_symbol_cap_krw: effectivePerSymbolCapKrw,
      }),
    }),
  // P-07: Paper 현금 잔고 사전 검사 (price × qty vs 남은 Paper 현금).
  // available_cash_krw=null 이면 backend singleton 자동 사용.
  // 종목당 한도와는 *별개* — 차단 사유 코드: INSUFFICIENT_PAPER_CASH.
  previewPaperCashCheck: ({
    action = "BUY",
    symbol = null,
    price = null,
    quantity = 0,
    availableCashKrw = null,
  } = {}) =>
    backendFetch("/api/auto-paper/cash-check/preview", {
      method: "POST",
      body: JSON.stringify({
        action,
        symbol,
        price,
        quantity,
        available_cash_krw: availableCashKrw,
      }),
    }),
  paperCashState:      () => backendFetch("/api/auto-paper/cash-state"),
  // P-18: 가상 포트폴리오 상태 요약 (read-only 표시 전용).
  autoPaperPortfolio:  ({ lastPrices = null } = {}) => {
    const qs = lastPrices ? `?last_prices=${encodeURIComponent(lastPrices)}` : "";
    return backendFetch(`/api/auto-paper/portfolio${qs}`);
  },
  paperCashStateReset: () =>
    backendFetch("/api/auto-paper/cash-state/reset", { method: "POST" }),
  // #55 / 7-03: Paper + KIS Paper 포트폴리오 source 통일 상태 (read-only).
  // 현금/총자산/포지션을 source/status/reason_code/last_updated 와 함께 반환.
  // 조회 실패 시 0원 fallback 금지 — cash/total_asset=null → "확인 불가".
  portfolioSource: ({ lastPrices = null } = {}) => {
    const qs = lastPrices ? `?last_prices=${encodeURIComponent(lastPrices)}` : "";
    return backendFetch(`/api/auto-paper/portfolio-source${qs}`);
  },
  // 운영 진단 + 이벤트 로그 — *advisory* read-only. broker / DB write 0건.
  // 본 응답은 *민감정보 0건* (backend event_log 가 fail-closed 로 차단).
  systemDiagnostics: ({
    frontendMode = null,
    isDesktop = false,
  } = {}) => {
    const qs = new URLSearchParams();
    if (frontendMode) qs.set("frontend_mode", frontendMode);
    if (isDesktop)    qs.set("is_desktop", "true");
    return backendFetch(`/api/system/diagnostics?${qs.toString()}`);
  },
  systemDiagnosticsPost: (body) =>
    backendFetch("/api/system/diagnostics", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  paperDiagnosticsSummary: ({ frontendMode = null } = {}) => {
    const qs = new URLSearchParams();
    if (frontendMode) qs.set("frontend_mode", frontendMode);
    const tail = qs.toString();
    return backendFetch(
      `/api/auto-paper/diagnostics/summary${tail ? `?${tail}` : ""}`,
    );
  },
  systemEventsRecent: ({
    limit = 100,
    level = null,
    minLevel = null,
    category = null,
    code = null,
    since = null,
  } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (level)     qs.set("level",     level);
    if (minLevel)  qs.set("min_level", minLevel);
    if (category)  qs.set("category",  category);
    if (code)      qs.set("code",      code);
    if (since)     qs.set("since",     since);
    return backendFetch(`/api/system/events/recent?${qs.toString()}`);
  },
  systemEventTest: ({ level, category, code, message, details = {} } = {}) =>
    backendFetch("/api/system/events/test", {
      method: "POST",
      body: JSON.stringify({ level, category, code, message, details }),
    }),
  // feat/step2-05-pre-market-gate: optional `body` carry — pre_market 결과를
  // 포함시켜 backend 가 BLOCK 검증. body 미제공 시 backwards-compat.
  autoPaperStart:         (body = null) => backendFetch(
    "/api/auto-paper/start",
    {
      method: "POST",
      ...(body != null ? { body: JSON.stringify(body) } : {}),
    },
  ),
  paperSessionApprovalGet: () =>
    backendFetch("/api/auto-paper/paper-session-approval"),
  autoPaperStop:          () => backendFetch("/api/auto-paper/stop", { method: "POST" }),
  autoPaperEmergencyStop: () =>
    backendFetch("/api/auto-paper/emergency-stop", { method: "POST" }),
  autoPaperReset:         () =>
    backendFetch("/api/auto-paper/reset", { method: "POST" }),
  // #2-09: Paper Loop advisory ledger — read-only.
  autoPaperLedger: ({ limit = 20, action = null } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (action) qs.append("action", String(action));
    return backendFetch(`/api/auto-paper/ledger?${qs.toString()}`);
  },
  // #2-10: AI Paper 자동매수/매도 skeleton — read-only latest decision.
  autoPaperLatestDecision: () =>
    backendFetch("/api/auto-paper/decision/latest"),

  // P-17: 오늘 매수 불가 사유 집계 (read-only 표시 전용).
  autoPaperBlockedReasonsToday: ({ limit = 10, allEvents = false } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (allEvents) qs.set("all_events", "true");
    return backendFetch(`/api/auto-paper/blocked-reasons/today?${qs.toString()}`);
  },
  // 3-09: 오늘 거래 없음(no-trade) 사유 집계 (read-only 표시 전용).
  autoPaperNoTradeReasonsToday: ({ limit = 10, allEvents = false } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (allEvents) qs.set("all_events", "true");
    return backendFetch(`/api/auto-paper/no-trade-reasons/today?${qs.toString()}`);
  },
  // 자동매매 실행 점검: run-readiness (준비 상태 한눈에) — read-only.
  autoPaperRunReadiness: () =>
    backendFetch("/api/auto-paper/run-readiness"),
  // P2: KRX 달력 기준 승인 대상 거래일 — read-only.
  autoPaperNextTradingDay: () =>
    backendFetch("/api/auto-paper/next-trading-day"),
  // 강제 진단 run-once — 파이프라인 전체 1회 실행 + reason_code. 실거래 아님.
  autoPaperRunOnceDiagnostic: (body = {}) =>
    backendFetch("/api/auto-paper/run-once-diagnostic", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // Paper 모의매매 전체 흐름 — VirtualOrder 생성 + 체결 + 현금 반영. 실거래 아님.
  // dry_run / allow_simulated_fills 미지정 시 backend .env 안전 기본값 사용.
  autoPaperRunOnceTrade: (body = {}) =>
    backendFetch("/api/auto-paper/run-once-trade", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // Agent Council — 4전략 투표 → BUY/SELL/HOLD 판단 (advisory, read-only).
  agentCouncilEvaluate: (body = {}) =>
    backendFetch("/api/agents/council/evaluate", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // #PaperCandidateWire: Paper 후보 ↔ Auto Paper Loop 승인 endpoints.
  autoPaperCandidates: () =>
    backendFetch("/api/auto-paper/candidates"),
  autoPaperActiveCandidate: () =>
    backendFetch("/api/auto-paper/active-candidate"),
  autoPaperApproveCandidate: (candidateId, body) => backendFetch(
    `/api/auto-paper/candidates/${encodeURIComponent(candidateId)}/approve-paper`,
    { method: "POST", body: JSON.stringify(body || {}) },
  ),
  autoPaperRejectCandidate: (candidateId, body) => backendFetch(
    `/api/auto-paper/candidates/${encodeURIComponent(candidateId)}/reject`,
    { method: "POST", body: JSON.stringify(body || {}) },
  ),
  // #4-05: Paper 실행 전 최종 설명 카드 — advisory, read-only.
  paperStartExplanation: (body = {}) => backendFetch(
    "/api/agents/paper-start-explanation",
    { method: "POST", body: JSON.stringify(body || {}) },
  ),
  getRiskPolicy: () => backendFetch("/api/risk/policy"),
  setEmergencyStop: (enabled, decision) => backendFetch("/api/risk/emergency-stop", {
    method: "POST",
    body: JSON.stringify({ enabled, ...(decision || {}) }),
  }),
  emergencyStopHistory: ({ limit = 50, offset = 0 } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    return backendFetch(`/api/risk/emergency-stop/history?${qs.toString()}`);
  },
  emergencyStopSummary: () => backendFetch("/api/risk/emergency-stop/summary"),
  // 37: 3-level Kill Switch — read-only status + candidate endpoints.
  emergencyStopStatus: () => backendFetch("/api/risk/emergency-stop/status"),
  emergencyStopCancelCandidates: () =>
    backendFetch("/api/risk/emergency-stop/cancel-candidates"),
  emergencyStopLiquidationCandidates: () =>
    backendFetch("/api/risk/emergency-stop/liquidation-candidates"),
  // 39: AI Permission Gate — read-only status surface.
  aiPermissionStatus: () => backendFetch("/api/risk/ai-permission/status"),
  // 42: Paper Trading status — read-only.
  paperStatus:        () => backendFetch("/api/paper/status"),
  // 64: Notifications — read-only status + test/mock-event endpoints.
  // 본 client는 *Token / chat_id를 절대 보내지 않는다* — 모든 Secret은 backend
  // .env에만 존재한다.
  notificationsStatus: () => backendFetch("/api/notifications/status"),
  notificationsTest:   () => backendFetch("/api/notifications/test", {
    method: "POST", body: JSON.stringify({}),
  }),
  notificationsMockEvent: (payload) =>
    backendFetch("/api/notifications/mock-event", {
      method: "POST", body: JSON.stringify(payload || {}),
    }),
  // 68: 통합 audit_event timeline. DELETE 엔드포인트 호출 0건 — archive만.
  auditEventsList: (params = {}) => {
    const qs = new URLSearchParams();
    if (params.limit  != null) qs.set("limit",  String(params.limit));
    if (params.offset != null) qs.set("offset", String(params.offset));
    if (params.eventType)      qs.set("event_type", params.eventType);
    if (params.severity)       qs.set("severity",  params.severity);
    if (params.source)         qs.set("source",    params.source);
    if (params.symbol)         qs.set("symbol",    params.symbol);
    if (params.strategy)       qs.set("strategy",  params.strategy);
    if (params.actor)          qs.set("actor",     params.actor);
    if (params.includeArchived) qs.set("include_archived", "true");
    const suffix = qs.toString();
    return backendFetch(`/api/audit/events${suffix ? `?${suffix}` : ""}`);
  },
  auditEventGet:  (id) => backendFetch(`/api/audit/events/${id}`),
  auditEventNote: (payload) => backendFetch("/api/audit/events", {
    method: "POST", body: JSON.stringify(payload || {}),
  }),
  auditEventArchive: (id, payload) =>
    backendFetch(`/api/audit/events/${id}/archive`, {
      method: "PATCH", body: JSON.stringify(payload || {}),
    }),
  // 60: AI Agent 모의매매 — read-only status / portfolio / decisions + run-once + emergency.
  autoTraderStatus:    () => backendFetch("/api/auto-trader/status"),
  autoTraderPortfolio: () => backendFetch("/api/auto-trader/portfolio"),
  autoTraderDecisions: (limit = 20) =>
    backendFetch(`/api/auto-trader/decisions?limit=${limit}`),
  autoTraderRunOnce:   (payload) => backendFetch("/api/auto-trader/run-once", {
    method: "POST",
    body: JSON.stringify(payload),
  }),
  autoTraderEmergencyStop: (enabled, note) =>
    backendFetch("/api/auto-trader/emergency-stop", {
      method: "POST",
      body: JSON.stringify({ enabled, ...(note ? { note } : {}) }),
    }),
  brokerPrice:     (symbol) => backendFetch(`/api/broker/price/${symbol}`),
  brokerPrices:    (symbols) => backendFetch(
    `/api/broker/prices?symbols=${encodeURIComponent(symbols.join(","))}`,
  ),
  brokerBalance:   () => backendFetch("/api/broker/balance"),
  brokerPositions: () => backendFetch("/api/broker/positions"),
  brokerOrder:     (order) => backendFetch("/api/broker/orders", {
    method: "POST",
    body: JSON.stringify(order),
  }),
  listApprovals: () => backendFetch("/api/approvals"),
  approveApproval: (id, decision) => backendFetch(`/api/approvals/${id}/approve`, {
    method: "POST",
    body: JSON.stringify(decision || {}),
  }),
  rejectApproval: (id, decision) => backendFetch(`/api/approvals/${id}/reject`, {
    method: "POST",
    body: JSON.stringify(decision || {}),
  }),
  cancelApproval: (id, decision) => backendFetch(`/api/approvals/${id}/cancel`, {
    method: "POST",
    body: JSON.stringify(decision || {}),
  }),
  listApprovalHistory: ({ limit = 50, offset = 0, status } = {}) => {
    const qs = new URLSearchParams();
    qs.set("limit",  String(limit));
    qs.set("offset", String(offset));
    if (status) qs.set("status", status);
    return backendFetch(`/api/approvals/history?${qs.toString()}`);
  },
  runBacktest: (req) => backendFetch("/api/backtest/run", {
    method: "POST",
    body: JSON.stringify(req),
  }),
  compareBacktests: (req) => backendFetch("/api/backtest/compare", {
    method: "POST",
    body: JSON.stringify(req),
  }),
  getBacktestRun: (id) => backendFetch(`/api/backtest/runs/${id}`),
  marketBars: (params) => {
    const qs = new URLSearchParams(params).toString();
    return backendFetch(`/api/market/bars?${qs}`);
  },
  listOrderAudits: ({ limit = 50, offset = 0, include_archived = false } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (include_archived) qs.set("include_archived", "true");
    return backendFetch(`/api/audit/orders?${qs.toString()}`);
  },
  listAiAudits:    (limit = 50) => backendFetch(`/api/audit/ai?limit=${limit}`),
  listBacktestRuns:(limit = 50) => backendFetch(`/api/audit/backtests?limit=${limit}`),
  // 33: Signal Explainability — read-only audit row 분석. PASS/WARN/FAIL/BLOCKED/
  // INFO grouped reasons + summary + final_status를 반환.
  explainSignal: (auditId) => backendFetch(`/api/signals/${auditId}/explain`),
  engineRegistry:  () => backendFetch("/api/strategies/registry"),
  // 81: Beginner-friendly strategy metadata layer (read-only).
  // 기존 매매 로직 0줄 변경 — displayName / beginnerName / riskLevel /
  // supportedModes / live_trading_available 등 메타만 carry.
  engineBeginnerRegistry: () => backendFetch("/api/strategies/beginner-registry"),
  engineStatus:    () => backendFetch("/api/strategies/status"),
  engineScoreboard: () => backendFetch("/api/strategies/scoreboard"),
  engineConfigure: (req) => backendFetch("/api/strategies/configure", {
    method: "POST",
    body:   JSON.stringify(req),
  }),
  engineTick:      (req) => backendFetch("/api/strategies/tick", {
    method: "POST",
    body:   JSON.stringify(req),
  }),
  engineReset:     () => backendFetch("/api/strategies/reset", { method: "POST" }),
  engineReplay:    (req) => backendFetch("/api/strategies/replay", {
    method: "POST",
    body:   JSON.stringify(req),
  }),
  // 187: Agent Council surface.
  aiAgentStats:    (lookbackDays = 7) =>
    backendFetch(`/api/ai/agent-stats?lookback_days=${lookbackDays}`),
  aiAgentDecisions: (limit = 50, chainId = null, opts = {}) => {
    const qs = new URLSearchParams();
    if (chainId) qs.set("chain_id", chainId);
    else qs.set("limit", String(limit));
    if (opts.agent_name) qs.set("agent_name", opts.agent_name);
    if (opts.decision)   qs.set("decision",   opts.decision);
    return backendFetch(`/api/ai/agent-decisions?${qs.toString()}`);
  },
  aiAgentDecisionsSummary: (lookbackDays = 0) =>
    backendFetch(`/api/ai/agent-decisions/summary?lookback_days=${lookbackDays}`),
  // P-21: Agent Decision Episode (read-only) — 판단→주문→체결→성과 추적.
  agentDecisionEpisodes: ({ limit = 5, symbol = null, action = null } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (symbol) qs.set("symbol", symbol);
    if (action) qs.set("action", action);
    return backendFetch(`/api/agents/decision-episodes?${qs.toString()}`);
  },
  // P-28: 전략별 성과 대시보드 (read-only, 실 계좌 미사용).
  agentStrategyPerformance: ({ limit = 500, period } = {}) =>
    backendFetch(`/api/agents/strategy-performance?limit=${limit}${period ? `&period=${encodeURIComponent(period)}` : ""}`),
  // #49 / 6-04: 주문 품질 + 차단 사유 집계 (read-only — 실패율/거절률/부분체결률).
  agentOrderQualityMetrics: ({ limit = 500 } = {}) =>
    backendFetch(`/api/agents/order-quality-metrics?limit=${limit}`),
  // #52 / 6-07: AI 판단 설명 (read-only — council dict → entry/counter/exit/risk 설명).
  agentDecisionExplanation: ({ council = null, marketRegime = null, timePhase = null } = {}) =>
    backendFetch("/api/agents/decision-explanation", {
      method: "POST",
      body: JSON.stringify({ council, market_regime: marketRegime, time_phase: timePhase }),
    }),
  // #50 / 6-05: PostTradeReview 피드백 루프 (read-only — 자동 적용 금지).
  agentFeedbackLoop: ({ limit = 200 } = {}) =>
    backendFetch(`/api/agents/feedback-loop?limit=${limit}`),
  // #51 / 6-06: 고도화 quality_score (read-only — council dict → breakdown + HOLD 권고).
  agentDecisionQuality: ({ council = null, minQuality = 60, dataStatus = null,
                          priceStale = null, volumeOk = null, feedbackPenalty = 0 } = {}) =>
    backendFetch("/api/agents/decision-quality", {
      method: "POST",
      body: JSON.stringify({
        council, min_quality: minQuality, data_status: dataStatus,
        price_stale: priceStale, volume_ok: volumeOk, feedback_penalty: feedbackPenalty,
      }),
    }),
  // P-29: 전략 가중치 개선 후보 추천 (read-only, 자동 적용 금지).
  agentWeightRecommendation: ({ lookbackCount = 100, riskProfile = null,
                                marketRegime = null } = {}) => {
    const qs = new URLSearchParams({ lookback_count: String(lookbackCount) });
    if (riskProfile) qs.set("risk_profile", riskProfile);
    if (marketRegime) qs.set("market_regime", marketRegime);
    return backendFetch(`/api/agents/weight-recommendation?${qs.toString()}`);
  },
  // P-30: Paper Gate 성과 리포트 (read-only, 실 계좌 미사용).
  agentPaperGateReport: ({ limit = 1000 } = {}) =>
    backendFetch(`/api/agents/paper-gate-report?limit=${limit}`),
  // P-31: decision_episode 학습/분석 데이터 export (CSV/JSONL, secret-safe).
  agentExportDecisionEpisodes: (body = {}) =>
    backendFetch("/api/agents/decision-episodes/export", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // P-32: 이벤트 로그 품질 점검 (read-only diagnostics).
  eventIntegrityDiagnostics: ({ lookbackDays = 7, includeInfo = false } = {}) =>
    backendFetch(`/api/diagnostics/event-integrity?lookback_days=${lookbackDays}`
                 + `&include_info=${includeInfo ? "true" : "false"}`),
  // 193: Virtual order ledger surface.
  virtualOrders: ({ limit = 50, offset = 0, status = null, symbol = null } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (status) qs.set("status", status);
    if (symbol) qs.set("symbol", symbol);
    return backendFetch(`/api/virtual/orders?${qs.toString()}`);
  },
  virtualOrdersSummary: () => backendFetch("/api/virtual/orders/summary"),
  virtualPositions: ({ lastPrices = null } = {}) => {
    const qs = new URLSearchParams();
    if (lastPrices) qs.set("last_prices", lastPrices);
    const tail = qs.toString();
    return backendFetch(`/api/virtual/positions${tail ? `?${tail}` : ""}`);
  },
  // 194: Futures order audit surface (read-only).
  futuresOrders: ({ limit = 50, offset = 0, contract = null,
                    decision = null, forced = null } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (contract)        qs.set("contract", contract);
    if (decision)        qs.set("decision", decision);
    if (forced != null)  qs.set("forced",   String(forced));
    return backendFetch(`/api/futures/orders?${qs.toString()}`);
  },
  futuresOrdersSummary: () => backendFetch("/api/futures/orders/summary"),
  // 212: Position vs broker reconciliation status.
  reconciliationStatus: () => backendFetch("/api/reconciliation/status"),
  // 223: Agent Operating Loop — 모든 라우트가 deterministic stub이라 AI Key
  // 미설정 환경에서도 mock output 반환.
  operatingLoopStatus: () => backendFetch("/api/agents/operating-loop/status"),
  preMarketBrief: (req) => backendFetch("/api/agents/pre-market-brief", {
    method: "POST",
    body: JSON.stringify(req || {}),
  }),
  marketOpenWatch: (req) => backendFetch("/api/agents/market-open-watch", {
    method: "POST",
    body: JSON.stringify(req || {}),
  }),
  intradaySummary: (req) => backendFetch("/api/agents/intraday-summary", {
    method: "POST",
    body: JSON.stringify(req || {}),
  }),
  positionMonitor: (req) => backendFetch("/api/agents/position-monitor", {
    method: "POST",
    body: JSON.stringify(req || {}),
  }),
  postMarketReview: (req) => backendFetch("/api/agents/post-market-review", {
    method: "POST",
    body: JSON.stringify(req || {}),
  }),
  // 225: Market Regime Filter — 10가지 regime 분류 + 전략 허용/차단 + risk
  // 곱셈 계수. 입력은 정량 지표만, deterministic.
  marketRegime: (req) => backendFetch("/api/agents/market-regime", {
    method: "POST",
    body: JSON.stringify(req || {}),
  }),
  // 226: Signal Quality Gate — agent-aware scoring. 입력은 항목별 0-100 점수,
  // 출력은 quality_score / grade / approval_recommendation / breakdown.
  signalQuality: (req) => backendFetch("/api/agents/signal-quality", {
    method: "POST",
    body: JSON.stringify(req || {}),
  }),
  // 18: Watchlist — universe 후보군 (주문 신호 아님).
  listWatchlists:    () => backendFetch("/api/watchlists"),
  watchlistSummary:  () => backendFetch("/api/watchlists/summary"),
  getWatchlist:      (id) => backendFetch(`/api/watchlists/${id}`),
  createWatchlist:   (req) => backendFetch("/api/watchlists", {
    method: "POST",
    body: JSON.stringify(req),
  }),
  patchWatchlist:    (id, req) => backendFetch(`/api/watchlists/${id}`, {
    method: "PATCH",
    body: JSON.stringify(req),
  }),
  deleteWatchlist:   (id) => backendFetch(`/api/watchlists/${id}`, { method: "DELETE" }),
  addWatchlistItem:  (id, req) => backendFetch(`/api/watchlists/${id}/items`, {
    method: "POST",
    body: JSON.stringify(req),
  }),
  removeWatchlistItem: (id, itemId) =>
    backendFetch(`/api/watchlists/${id}/items/${itemId}`, { method: "DELETE" }),
  importWatchlistCsv: (id, csv) => backendFetch(`/api/watchlists/${id}/import-csv`, {
    method: "POST",
    body: JSON.stringify({ csv }),
  }),
  // 43: Live Shadow trade ledger — 실제 주문 0건, 추정 기록만. broker call 0건.
  shadowTrades: ({ limit = 50, offset = 0, symbol = null,
                   strategy = null, would_have_decision = null } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (symbol)              qs.set("symbol", symbol);
    if (strategy)            qs.set("strategy", strategy);
    if (would_have_decision) qs.set("would_have_decision", would_have_decision);
    return backendFetch(`/api/shadow/trades?${qs.toString()}`);
  },
  shadowSummary: () => backendFetch("/api/shadow/summary"),
  // 44: AI Assist — AI candidate 제출 + 사람 승인 큐 등록. 본 호출은 broker
  // place_order로 직결되지 않는다 — RiskManager 사전검사 + PendingApproval 큐.
  aiAssistSubmit: (candidate) => backendFetch("/api/ai/assist/submit", {
    method: "POST",
    body: JSON.stringify(candidate),
  }),
  aiAssistPending: () => backendFetch("/api/ai/assist/pending"),
  aiAssistSummary: () => backendFetch("/api/ai/assist/summary"),
  // 45: AIExecutionGate read-only surface — 정책 조회만, 토글 / 활성화 X.
  aiExecutionPolicy:   () => backendFetch("/api/ai-execution/policy"),
  aiExecutionEvaluate: (body) => backendFetch("/api/ai-execution/evaluate", {
    method: "POST",
    body: JSON.stringify(body),
  }),
  // 48: Futures margin / leverage / liquidation read-only preview.
  // broker call 0건, audit row 0건 — UI 사전 시뮬 전용.
  futuresMarginPreview: (body) => backendFetch("/api/futures/margin/preview", {
    method: "POST",
    body: JSON.stringify(body),
  }),
  // 52: Market Observer — 장중 시장 환경 snapshot. 주문 신호 아님.
  // broker call 0건, audit row 0건, 외부 네트워크 호출 0건.
  marketObserver: (body = {}) => backendFetch("/api/agents/market-observer", {
    method: "POST",
    body: JSON.stringify(body),
  }),
  // 53: News / Trend Agent — theme_signals 기반 후보 필터 요약. 주문 신호 아님.
  // broker call 0건, DB write 0건, 외부 API 호출 0건.
  newsTrend: ({ limit = 100, minScore = null } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (minScore !== null) qs.set("min_score", String(minScore));
    return backendFetch(`/api/agents/news-trend?${qs.toString()}`);
  },
  // 54: Risk Auditor — 장중 리스크 감사 advisory. 주문 신호 아님,
  // emergency_stop 직접 토글 X (권고만). broker call 0건, DB write 0건.
  riskAuditorReport: ({ windowSeconds = 3600, dailyRealizedPnl = 0,
                          maxDailyLoss = 0,
                          marginRiskPct = null,
                          futuresLiquidationPct = null } = {}) => {
    const qs = new URLSearchParams({
      window_seconds: String(windowSeconds),
      daily_realized_pnl: String(dailyRealizedPnl),
      max_daily_loss: String(maxDailyLoss),
    });
    if (marginRiskPct !== null) qs.set("margin_risk_pct", String(marginRiskPct));
    if (futuresLiquidationPct !== null)
      qs.set("futures_liquidation_pct", String(futuresLiquidationPct));
    return backendFetch(`/api/agents/risk-auditor/report?${qs.toString()}`);
  },
  riskAuditorMock: (body) => backendFetch("/api/agents/risk-auditor/mock", {
    method: "POST",
    body: JSON.stringify(body || {}),
  }),
  // 85: Strategy Selection Agent — 4개 단타 전략 vote → 최적 조합 advisory.
  // 주문 신호 아님 (is_order_intent / is_order_signal / can_execute_order = false).
  // broker call 0건, audit row 0건, DB write 0건, 외부 네트워크 호출 0건.
  strategySelection: (body) => backendFetch("/api/agents/strategy-selection", {
    method: "POST",
    body: JSON.stringify(body || { votes: [] }),
  }),
  // 56: Execution Recommender — 매수/매도 *제안*만. 직접 주문 X.
  executionRecommenderRecommend: (body) =>
    backendFetch("/api/agents/execution-recommender/recommend", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  executionRecommenderPrecheck: (proposal) =>
    backendFetch("/api/agents/execution-recommender/precheck", {
      method: "POST",
      body: JSON.stringify({ proposal }),
    }),
  executionRecommenderSubmit: (proposal) =>
    backendFetch("/api/agents/execution-recommender/submit", {
      method: "POST",
      body: JSON.stringify({ proposal }),
    }),
  // Agent Memory — 과거 학습 기록. 주문 신호 아님.
  memorySearch: (params = {}) => {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== null && v !== undefined && v !== "") qs.set(k, String(v));
    }
    return backendFetch(`/api/agents/memory/search?${qs.toString()}`);
  },
  memoryGet: (id) => backendFetch(`/api/agents/memory/${id}`),
  memoryCreate: (body) => backendFetch("/api/agents/memory", {
    method: "POST",
    body: JSON.stringify(body || {}),
  }),
  memoryArchive: (id, archived) =>
    backendFetch(`/api/agents/memory/${id}/archive`, {
      method: "POST",
      body: JSON.stringify({ archived }),
    }),
  // 55: Strategy Researcher — read-only advisory. 자동 반영 안 됨.
  strategyResearcherRecent: ({ limit = 20, strategy = null } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (strategy) qs.set("strategy", strategy);
    return backendFetch(`/api/agents/strategy-researcher/recent?${qs.toString()}`);
  },
  strategyResearcherReport: (runId) =>
    backendFetch(`/api/agents/strategy-researcher/report/${runId}`),
  strategyResearcherMock: (body) =>
    backendFetch("/api/agents/strategy-researcher/mock", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // 26: Monte Carlo risk simulation — read-only 분석.
  monteCarlo: (req) => backendFetch("/api/backtest/monte-carlo", {
    method: "POST",
    body: JSON.stringify(req),
  }),
  // 27: Strategy Promotion Gate — read-only 평가.
  evaluatePromotion: (req) => backendFetch("/api/governance/strategy-promotion/evaluate", {
    method: "POST",
    body: JSON.stringify(req),
  }),
  // 22: Theme signals — 후보 필터 전용 (주문 신호 아님).
  themeSignals: ({ limit = 50, grade = null, provider = null } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (grade)    qs.set("grade", grade);
    if (provider) qs.set("provider", provider);
    return backendFetch(`/api/themes/signals?${qs.toString()}`);
  },
  themesSummary: () => backendFetch("/api/themes/summary"),
  themesScan:    ({ universe = null, limit = 20 } = {}) =>
    backendFetch("/api/themes/scan", {
      method: "POST",
      body: JSON.stringify({ universe, limit }),
    }),
  // 70: Monitoring — 서버/API/데이터/주문 안정성 read-only 집계.
  // 본 client는 어떤 monitoring write endpoint도 호출하지 않는다 (alerts는
  // 후보 *조회*만, 송신은 backend / NotificationService가 결정).
  monitoringHealth:  () => backendFetch("/api/monitoring/health"),
  monitoringMetrics: () => backendFetch("/api/monitoring/metrics"),
  monitoringAlerts:  () => backendFetch("/api/monitoring/alerts"),
  // 73: Live Manual Gate — readiness 평가 + 운영 기간 요약. *실거래 활성화
  // 호출은 본 client에 추가하지 않는다* (CLAUDE.md 절대 원칙).
  liveManualGateEvaluate: (body) =>
    backendFetch("/api/governance/live-manual-gate/evaluate", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  liveManualPeriodSummary: ({ periodStart = null, periodEnd = null } = {}) => {
    const qs = new URLSearchParams();
    if (periodStart) qs.set("period_start", periodStart);
    if (periodEnd)   qs.set("period_end",   periodEnd);
    const q = qs.toString();
    return backendFetch(`/api/governance/live-manual-gate/period-summary${q ? "?" + q : ""}`);
  },
  // 74: AI Assist Gate — AI 제안 품질 검증 (시스템 검증 자료).
  // 본 client는 LIVE_AI_EXECUTION 활성화 / AI 자동매매 호출을 제공하지 않는다.
  aiAssistGateEvaluate: (body) =>
    backendFetch("/api/governance/ai-assist-gate/evaluate", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // 75: AI Execution Activation Gate — readiness 평가 + 정책 조회 (read-only).
  // 본 client는 ENABLE_AI_EXECUTION 토글 / AI 자동매매 시작 호출을 제공하지 않는다.
  aiExecutionGateEvaluate: (body) =>
    backendFetch("/api/governance/ai-execution-gate/evaluate", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  aiExecutionGatePolicy: () =>
    backendFetch("/api/governance/ai-execution-gate/policy"),
  // 77: Alpha Decay Monitor — 전략 알파 감쇠 read-only 분석 (자동 비활성 없음).
  alphaDecayEvaluate: (body) =>
    backendFetch("/api/governance/alpha-decay/evaluate", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // 78: Correlation Guard — sector/theme 익스포저 사전 검사 (read-only preview).
  // BUY만 차단 / SELL은 SKIP_NON_BUY. 실제 주문 제출은 별도 흐름.
  correlationGuardPreview: (body) =>
    backendFetch("/api/risk/correlation-guard/preview", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // 79: Loss Tagging — 손실 거래 *추정* 원인 분석 (read-only + review only,
  // DELETE 미제공). 본 client는 어떤 LossReasonLog row 도 직접 삭제하지 않는다.
  lossTagsEstimate: (body) =>
    backendFetch("/api/analytics/loss-tags/estimate", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // 80: Pre-market Checklist — 장 시작 전 자동 점검 (read-only).
  // 본 client는 어떤 자동매매 시작 / mode 변경 호출도 제공하지 않는다.
  preMarketCheckGet: ({ mode = "SIMULATION", strict = false } = {}) => {
    const qs = new URLSearchParams({ mode, strict: String(strict) });
    return backendFetch(`/api/governance/pre-market-check?${qs.toString()}`);
  },
  preMarketCheckPost: (body) =>
    backendFetch("/api/governance/pre-market-check", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // 92: Release Readiness Report — advisory meta-aggregator (read-only).
  // READY_TO_TAG 라벨은 *실거래 활성화 / 자동 promotion 이 아니다*.
  releaseReadinessEvaluate: (body) =>
    backendFetch("/api/governance/release-readiness/evaluate", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  releaseReadinessMarkdown: (body) =>
    backendFetch("/api/governance/release-readiness/markdown", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // 94: Signal Alpha Decay — *신호 단위* 신선도 분석 (read-only).
  // 본 endpoint 는 어떤 주문도 발행하지 않는다. EXPIRED verdict 인 신호는
  // 신규 진입 근거로 사용 금지.
  // fix/frontend-eslint-ci-baseline: 이전엔 `alphaDecayEvaluate` 라는 동일 이름 →
  // #77 governance 의 같은 이름과 *충돌* (object literal duplicate key — 후자가
  // 전자를 override 해 governance 호출이 실제로는 analytics 로 가는 버그).
  // 의미 차이를 보존하도록 `signalAlphaDecayEvaluate` 로 분리.
  signalAlphaDecayEvaluate: (body) =>
    backendFetch("/api/analytics/alpha-decay/evaluate", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  alphaDecayFreshness: ({ ageMinutes = 0 } = {}) => {
    const qs = new URLSearchParams({ age_minutes: String(ageMinutes) });
    return backendFetch(`/api/analytics/alpha-decay/freshness?${qs.toString()}`);
  },
  // 95: Portfolio Correlation Guard — *수익률 상관관계* advisory (read-only).
  // 본 endpoint 는 어떤 주문도 발행하지 않는다. BLOCK verdict 도 권고 수준.
  portfolioCorrelationEvaluate: (body) =>
    backendFetch("/api/risk/portfolio-correlation/evaluate", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  // 96: Loss Root Cause Tagging — 결정/실행 단계 손실 원인 *추정* 태깅 (read-only).
  // 본 결과는 추정 태그이며 확정 원인 아님. AI Agent 성능 개선 학습 자료.
  lossRootCauseEvaluate: (body) =>
    backendFetch("/api/analytics/loss-root-cause/evaluate", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  lossRootCauseSummarize: (body) =>
    backendFetch("/api/analytics/loss-root-cause/summarize", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  lossTagsSummary: ({ days = 7, strategy = null } = {}) => {
    const qs = new URLSearchParams({ days: String(days) });
    if (strategy) qs.set("strategy", strategy);
    return backendFetch(`/api/analytics/loss-tags/summary?${qs.toString()}`);
  },
  lossTagsRecent: ({ limit = 50, strategy = null, symbol = null } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (strategy) qs.set("strategy", strategy);
    if (symbol)   qs.set("symbol", symbol);
    return backendFetch(`/api/analytics/loss-tags/recent?${qs.toString()}`);
  },
  lossTagsReview: (id, payload) =>
    backendFetch(`/api/analytics/loss-tags/${id}/review`, {
      method: "PATCH",
      body: JSON.stringify(payload || {}),
    }),

  // #89 KIS Paper one-click test — 한투 모의투자 전용. 실거래 0건 invariant.
  kisPaperReadiness: () => backendFetch("/api/kis-paper/readiness"),
  kisPaperStart: ({ mode, confirm = false, dryRunPreview = false,
                    paperOrderConfirm = false } = {}) =>
    backendFetch("/api/kis-paper/start", {
      method: "POST",
      // 실제 KIS 모의주문은 dry_run_preview=false AND paper_order_confirm=true 일 때만.
      // 둘 다 기본 false → 안전하게 dry-run(주문 전송 0건).
      body: JSON.stringify({
        mode, confirm,
        dry_run_preview: dryRunPreview,
        paper_order_confirm: paperOrderConfirm,
      }),
    }),
  kisPaperStop: () => backendFetch("/api/kis-paper/stop", { method: "POST" }),
  kisPaperStatus: () => backendFetch("/api/kis-paper/status"),
  kisPaperReport: () => backendFetch("/api/kis-paper/report"),
  // 0-04: KIS 모의 자동매매 env/설정 상태 (read-only). secret 값 0건.
  kisPaperAutoStatus: () => backendFetch("/api/kis-paper/auto/status"),
  // INTRADAY-FLAT-BY-CLOSE-V1: 14:30 매수마감·15:15 강제청산·EOD 상태 (read-only, 서버 시계).
  kisPaperEodStatus: () => backendFetch("/api/kis-paper/eod/status"),
  // WINDOWS-ONECLICK-EXE-V1: 앱 종료 전 확인 (보유/미체결 → 자동 청산 불가 경고). read-only.
  kisPaperEodShutdownCheck: () => backendFetch("/api/kis-paper/eod/shutdown-check"),
  // FLATTEN_INCOMPLETE 운영자 확인 — 다음 거래일 신규 매수 차단 해제. 주문 0건.
  kisPaperEodAcknowledge: ({ tradingDate, decidedBy, note } = {}) =>
    backendFetch("/api/kis-paper/eod/acknowledge", {
      method: "POST",
      body: JSON.stringify({ trading_date: tradingDate, decided_by: decidedBy, note: note || null }),
    }),
  // #53 / 7-01: EXE 운영 상태 표준 enum (read-only). secret 값 0건.
  exeStatus: () => backendFetch("/api/system/exe-status"),
  // #57 / 7-05: backend sidecar build metadata (read-only). secret 값 0건.
  buildInfo: () => backendFetch("/api/system/build-info"),
  // #63 / 8-01: EXE preflight smoke (read-only). 주문 발생 0건, secret 값 0건.
  preflight: () => backendFetch("/api/system/preflight"),
  // STRATEGY-VALIDATION-01: 전략 가능성 종합 평가 (advisory, read-only).
  // 자동 적용/실전 전환/주문 0건. sample fixture 결과는 기능 확인용.
  strategyPotential: () => backendFetch("/api/system/strategy-potential"),
  // REAL-DATA-STRATEGY-01: 실제/준실제 데이터 전략 검증 latest (advisory, read-only).
  // 자동 적용/실전 전환/주문 0건. KIS historical 미구현(CSV/yfinance).
  realDataStrategyValidationLatest: () =>
    backendFetch("/api/system/real-data-strategy-validation/latest"),
  // INTRADAY-DATA-01: 분봉 단타 전략 검증 latest (advisory, read-only).
  // 자동 적용/실전 전환/주문 0건. KIS 분봉 미구현(분봉 CSV 입력).
  intradayStrategyValidationLatest: () =>
    backendFetch("/api/system/intraday-strategy-validation/latest"),
  // INTRADAY-DATA-02: 분봉 데이터 소스 상태 (read-only). KIS 실제 호출 0건, secret 0건.
  intradayDataSourceStatus: () =>
    backendFetch("/api/system/intraday-data-source/status"),
  // ROBUST-DATASET-COLLECTION-01: robust 분봉 데이터셋 상태 (read-only).
  // 수집/품질검증/메타데이터 전용 · 백테스트/주문/실전 전환/EXE 빌드 0건 · 수익 보장 아님.
  robustDatasetStatus: () =>
    backendFetch("/api/system/robust-dataset/status"),
  // REAL-INTRADAY-TEST-01: 실제 분봉 전략 가능성 최종 판정 latest (read-only).
  // 자동 적용/실전 전환/주문 0건. 수익 보장 아님.
  realIntradayFinalResult: () =>
    backendFetch("/api/system/real-intraday-final-result/latest"),
  // KIS-INTRADAY-100-VALIDATION-01: 실제 KIS 분봉 100종목 전략 최종 판정 latest (read-only).
  // KIS 주문 API 호출 0건. 자동 적용/실전 전환/주문 0건. 수익 보장 아님.
  kisIntraday100ValidationLatest: () =>
    backendFetch("/api/system/kis-intraday-100-validation/latest"),
  // WF-6M-50SYMBOLS-01: 6개월·50종목·1000만원 전략 종합 검증 latest (read-only).
  // Paper/Backtest only · KIS 주문 API 0건 · 자동 적용/실전 전환/주문 0건 · 수익 보장 아님.
  wf6m50SymbolsLatest: () =>
    backendFetch("/api/system/wf-6m-50symbols/latest"),
  // WF-6M ROOT-CAUSE+REBUILD: 손실 원인분해 / 재설계 실험 latest (read-only).
  // Paper/Backtest only · 자동 적용/실전 전환/주문 0건 · 수익 보장 아님.
  wf6mRootCauseLatest: () =>
    backendFetch("/api/system/wf-6m-root-cause/latest"),
  wf6mRebuildLatest: () =>
    backendFetch("/api/system/wf-6m-rebuild/latest"),
  // WF-6M 매매기법/Agent 분해 latest (read-only). Paper/Backtest only · EXE 빌드 0건.
  strategyAgentDecompositionLatest: () =>
    backendFetch("/api/system/strategy-agent-decomposition/latest"),
  // WF-6M forward/OOS 검증 latest (read-only). Paper/Backtest only · EXE 빌드 0건 · 실전 금지.
  forwardValidationLatest: () =>
    backendFetch("/api/system/forward-validation/latest"),
  // WF-6M forward universe rebuild latest (read-only). point-in-time 종목선별 · EXE 빌드 0건.
  forwardUniverseLatest: () =>
    backendFetch("/api/system/forward-universe/latest"),
  // 60d/weekly 고정 룰 재검증 latest (read-only). holdout · EXE 빌드 0건 · 실전 금지.
  locked60dWeeklyLatest: () =>
    backendFetch("/api/system/locked-60d-weekly/latest"),
  // 60d/weekly 고정 룰 — 추가 기간 새 데이터 재검증 latest (read-only). 룰 변경 0건 · 실전 금지.
  locked60dWeeklyNewDataLatest: () =>
    backendFetch("/api/system/locked-60d-weekly-new-data/latest"),
  // 1년 데이터 10/25/50 확장 검증 latest (read-only). 룰 변경 0건 · EXE 빌드 0건 · 실전 금지.
  intraday1yScaledValidationLatest: () =>
    backendFetch("/api/system/intraday-1y-scaled-validation/latest"),
  // CHECKLIST-04 P1: 1분봉 intrabar 체결 + composite signal ranking (read-only).
  intrabarSignalRankingLatest: () =>
    backendFetch("/api/system/intrabar-signal-ranking/latest"),
  // CHECKLIST-04 P2: 실제 1분봉 intrabar 백테스트 (read-only).
  intrabarRealDataBacktestLatest: () =>
    backendFetch("/api/system/intrabar-realdata-backtest/latest"),
  // CHECKLIST-04 ranking-redesign: composite ranking 후보 비교 (read-only).
  rankingRedesignLatest: () =>
    backendFetch("/api/system/ranking-redesign/latest"),
  // CHECKLIST-04 risk-filter: RISK_FILTER_ONLY OOS 검증 (read-only, 자동 적용 0).
  riskFilterValidationLatest: () =>
    backendFetch("/api/system/risk-filter-validation/latest"),
  // CHECKLIST-04 capstone: 4전략 단독 + Council 통합 백테스트 (read-only, 자동 적용 0).
  finalBacktestReportLatest: () =>
    backendFetch("/api/system/final-backtest-report/latest"),
  // CHECKLIST-05: 전략 엣지 재설계 연구 (read-only, 신규 후보 자동 적용 0).
  strategyEdgeRedesignLatest: () =>
    backendFetch("/api/system/strategy-edge-redesign/latest"),
  // CHECKLIST-05: 장중 평균회귀 전략 연구 (read-only, research-only, 자동 적용 0).
  meanReversionStrategyLatest: () =>
    backendFetch("/api/system/mean-reversion-strategy/latest"),
  // CHECKLIST-05: 평균회귀 exit 구조 연구 (read-only, research-only, 자동 적용 0).
  meanReversionExitLatest: () =>
    backendFetch("/api/system/mean-reversion-exit/latest"),
  // CHECKLIST-05: 종목군 × 시장국면 다변화 백테스트 (read-only, research-only, 자동 적용 0).
  universeRegimeBacktestLatest: () =>
    backendFetch("/api/system/universe-regime-backtest/latest"),
  // 11-00: EXE 빌드 전 통합 검증 Gate (fast, read-only). subprocess/KIS 호출 0건.
  finalPrebuildGate: () => backendFetch("/api/system/final-prebuild-gate"),
  // #54 / 7-02: 기본 Universe 50개 상태 (read-only). secret 값 0건.
  universeStatus: () => backendFetch("/api/auto-paper/universe-status"),
  // #56 / 7-04: 통합 오류/이벤트 로그 뷰어 (read-only, 최근 100건). secret 0건.
  systemLogs: ({ source = "ALL", severity = "ALL", q = null, limit = 100 } = {}) => {
    const qs = new URLSearchParams({
      source: String(source), severity: String(severity), limit: String(limit),
    });
    if (q) qs.set("q", String(q));
    return backendFetch(`/api/system/logs?${qs.toString()}`);
  },
};
