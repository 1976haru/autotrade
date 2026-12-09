# KIS Paper — 최대 10종목 + 관찰 후 진입 (OBSERVE_THEN_ENTER)

> 모의(PAPER) 신규 매수 앞단의 **추가 필터**다. 매수를 줄이는 방향만 있고, 늘리는 경로는 없다.
> `route_order → RiskManager → PermissionGate → OrderExecutor` 체인, 1일 승인, 데스크톱 토큰,
> `authorize_order()`, EOD 강제청산, 휴장일 처리, `order_path_blockers`는 바뀌지 않았다.

## 1. 동시 보유 최대 10종목 · 일일 매수 최대 20회

| 항목 | 이전 | 지금 |
|---|---|---|
| `PAPER_MAX_POSITIONS` (하드캡) | 5 | 10 |
| `MAX_CONCURRENT_MAX` (런타임 설정 상한) | 5 | 10 |
| `PAPER_MAX_BUYS_PER_DAY` (하드캡) | 10 | 20 |
| 일일 매수 횟수 런타임 설정 `daily_buy_count` | 없음 | 1~20, 기본 10 |
| `PAPER_MAX_BUYS_PER_TICK` | 1 | 1 (그대로) |

- 총 투자금이 `종목당 투자금 × 종목 수` + 여유분보다 작으면 설정 화면이 "10종목을 모두 채우려면
  총 투자금이 최소 10,100,000원 필요해요(현재 N원 → 최대 M종목)." 경고를 띄운다 (`budget_position_warning`).
- 그날 승인 기록의 일일 매수 횟수는 승인 시점에 고정된다. 바꾼 값은 **다음 승인부터** 적용된다.
- 승인 팝업은 런타임 실효값으로 "최대 N종목 · 일일 매수 최대 N회"를 보여준다.

## 2. 관찰 후 진입

런타임 설정 `entry_settings` (`GET/PUT /api/runtime-config/entry`, `runtime_overrides.json`에 저장).
기본 `entry_mode=observe_then_enter`; `legacy`는 이전 동작과 같다(테스트로 고정).

| 게이트 | 내용 | 기본 |
|---|---|---|
| G0 관찰 | 진입 시작 시각(09:30/09:40/09:50/10:00, 기본 09:50) 전 신규 BUY 없음. 시작 시각은 자동매매 시작 시각보다 이르지 않고, 지연 개장 시 같이 밀린다 | 필수 |
| G1 거래 활발도 | 누적 거래대금 ≥ 10억 **또는** 20일 평균 대비 속도 ≥ 1.0배. 순위 컷 없음. 시세 600초 초과 → `ENTRY_VALUE_STALE` | 필수 |
| G2 수급 | 프로그램 순매수 + (10:00 이후) 기관 추정. 동반 순매도면 차단, 그 외 가산점 | 가산점 |
| G3 갭 | +2% 이상 갭상승은 개장 후 60분 관찰 + 갭 유지(메움 50% 이하) 확인 | 필수 |
| G4 추격 금지 | VWAP 대비 3% 초과 또는 전일 대비 15% 이상 | 필수 |
| G5 테마 | 주도 테마 상위 3개면 가산점 | 가산점 |
| G6 레버리지 | 레버리지·인버스 상품 신규 매수 제외 | 필수 |

- 통과 후보는 `rank_score`(거래대금 백분위 0.4, 속도 0.2, 수급 0.25, 테마 0.15; 수급 데이터가 없으면
  그 가중치를 나머지에 재분배) 순으로 처리한다. 낮은 점수도 버리지 않는다.
- 수급 데이터가 없으면 차단하지 않는다(`entry_flow_require_data=false`). 홈에 노란 배지
  "수급 데이터 없음 — 수급 가산점 없이 진입 중"이 뜬다.
- 갭 관찰 중에는 Council 의 GAP 표(`evaluate_gap`)도 `HOLD (GAP_OBSERVING)`를 낸다.
- **매도·손절·EOD 청산은 G0~G6의 영향을 받지 않는다.**
- 사전 스윕: 진입 시작 10분 전부터 유니버스 전체 현재가 + 20일 평균 거래대금을 백그라운드로 1회 조회
  (KIS rate limiter 공유, 틱 비차단). 유니버스 200 ≈ 7~10분, 402 ≈ 15~20분 소요 추정
  (1건/1.1초, 종목당 2건) — 402는 진입 시작 후에야 끝난다.

## 3. 그림자 비교

- 실제 매수(observe)와 "legacy였다면 샀을" 매수를 가상 장부 2개로 기록한다(`AgentDecisionLog`,
  `agent_name=entry_shadow`, 주문 0건). 가상 청산은 실제 손절·익절·Council SELL 규칙, 미청산은 종가.
- `GET /api/auto-paper/entry-mode-comparison?start=&end=` — 왕복 0.33% 차감 후 비교 + 채택 기준.
- 채택 기준: 모의 20거래일·30건 이상에서 ① 표본 충분 ② 건당 순수익 > 0 ③ legacy 그림자보다 높음
  ④ 최대낙폭이 나쁘지 않음 ⑤ 매수 수 ≥ legacy 60% — 모두 만족하면 유지, 아니면 legacy 복귀 또는 재검토.
  자동 전환 없음.

## 4. 백테스트 (연구용)

`python scripts/backtest_entry_mode.py --relax` → `results/entry_mode_backtest/`.
35종목 · 250거래일 5분봉 Council replay(G2·G5 제외): legacy 1,917건 −0.61%/건(PF 0.41) vs
관찰 후 진입 1,581건 −0.38%/건(PF 0.55), 매수 수 82.5%. **두 모드 모두 비용 차감 후 손실**이다.

## 5. API / 코드

- `app/kis_paper/entry_config.py` 설정·검증, `entry_filters.py` 순수 게이트, `entry_market_cache.py`
  당일 캐시, `entry_runtime.py` 사전 스윕·후보 구성, `entry_shadow.py` 그림자 장부.
- `app/kis_paper/driver_bridge.py` — observe 모드에서 Council BUY 를 모아 필터 후 rank 순으로 기존
  pre-guard → executor → `route_order` 경로에 넣는다.
- `GET /api/auto-paper/entry-candidates`, `/entry-rejections`, `/entry-mode-comparison`.
- KIS 읽기 전용 추가: `inquire_daily_itemchartprice`(FHKST03010100),
  `inquire_investor_trend_estimate`(HHPTJ04160200 — 모의 서버 지원 미확인).
