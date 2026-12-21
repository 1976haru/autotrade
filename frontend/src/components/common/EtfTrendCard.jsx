import { useState } from "react";

import { backendApi } from "../../services/backend/client";
import { fmtKRW } from "../../utils/format";

// ETF 추세(월 1회) — 이번 달 목표 비중 표. 표시 전용(주문 버튼 0개).
//   계산은 서버(/api/lowfreq/etf-trend)가 한다. 하루 첫 조회만 KIS 일봉을 약 20번 부르므로
//   화면을 열 때 자동으로 부르지 않고, 버튼을 눌렀을 때만 조회한다.
const DEFAULT_BUDGET = 10_000_000;
const MIN_BUDGET = 100_000;
const MAX_BUDGET = 1_000_000_000;

export function trendLabel(row) {
  if (row.above_trend == null) return "대기 자금";
  if (!row.data_ok) return "자료 부족";
  return row.above_trend ? "보유" : "쉬기";
}

export function EtfTrendCard({ api = backendApi }) {
  const [budget, setBudget] = useState(String(DEFAULT_BUDGET));
  const [plan, setPlan] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  const n = Number(budget);
  const valid = Number.isInteger(n) && n >= MIN_BUDGET && n <= MAX_BUDGET;

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      setPlan(await api.lowfreqEtfTrend(n));
    } catch (e) {
      setPlan(null);
      setError(e?.message || "신호를 불러오지 못했어요");
    } finally {
      setLoading(false);
    }
  };

  const box = {
    background: "#fff", border: "1px solid rgba(0,0,0,.08)", borderRadius: 16, padding: 18,
    boxShadow: "0 1px 3px rgba(0,0,0,.06)",
  };
  const num = { textAlign: "right", padding: "6px 4px", whiteSpace: "nowrap" };

  return (
    <div data-testid="etf-trend" style={box}>
      <div style={{ fontSize: 17, fontWeight: 800, marginBottom: 4 }}>ETF 추세 (월 1회)</div>
      <div style={{ fontSize: 12.5, color: "#64748b", marginBottom: 10 }}>
        단타와 별개예요. 지난달 말 종가가 200일 평균보다 높은 ETF만 20%씩 보유하고, 나머지는 단기채권에 둬요.
      </div>
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", fontSize: 13.5 }}>
        <label htmlFor="etf-budget">투자금(원)</label>
        <input id="etf-budget" data-testid="etf-budget" type="number" value={budget} step={100000}
          min={MIN_BUDGET} max={MAX_BUDGET} onChange={(e) => setBudget(e.target.value)}
          style={{ width: 130, fontSize: 13.5, padding: "4px 6px", borderRadius: 8 }} />
        <button type="button" data-testid="etf-load" disabled={loading || !valid} onClick={load}
          style={{ fontSize: 13.5, fontWeight: 700, padding: "6px 12px", borderRadius: 8 }}>
          {loading ? "계산 중… (최대 1분)" : "이번 달 비중 보기"}
        </button>
      </div>
      {!valid && (
        <div data-testid="etf-budget-error" style={{ marginTop: 8, fontSize: 12.5, color: "#b91c1c" }}>
          10만 원 이상 10억 원 이하로 입력해 주세요.
        </div>
      )}
      {error && <div data-testid="etf-error" style={{ marginTop: 8, fontSize: 12.5, color: "#b91c1c" }}>{error}</div>}
      {plan && (
        <div style={{ overflowX: "auto", marginTop: 10 }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
            <thead>
              <tr>
                <th style={{ textAlign: "left" }}>ETF</th><th style={num}>신호</th>
                <th style={num}>비중</th><th style={num}>현재가</th><th style={num}>참고 수량</th>
              </tr>
            </thead>
            <tbody>
              {plan.rows.map((r) => (
                <tr key={r.symbol} data-testid={`etf-row-${r.symbol}`} style={{ borderTop: "1px solid #e2e8f0" }}>
                  <td style={{ padding: "6px 4px" }}>{r.name}</td>
                  <td style={num}>{trendLabel(r)}</td>
                  <td style={num}>{Math.round(r.target_weight * 100)}%</td>
                  <td style={num}>{r.last_close == null ? "—" : fmtKRW(r.last_close)}</td>
                  <td style={num}>{r.reference_quantity}주</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!plan.complete && (
            <div data-testid="etf-incomplete" style={{ marginTop: 8, fontSize: 12.5, fontWeight: 700, color: "#92400e" }}>
              일부 ETF의 자료가 부족해 그 몫을 단기채권으로 계산했어요. 이대로 따라 하지 말고 나중에 다시 확인해 주세요.
            </div>
          )}
        </div>
      )}
      <div style={{ marginTop: 10, fontSize: 12, color: "#64748b" }}>
        과거 시험(2019년 이후): 연 10.4%, 최대 하락 −14.7%. 같은 기간 KODEX 200 보유는 연 17.7%, 최대 하락 −50.5%였어요.
        과거 성과이며 수익을 보장하지 않아요. 이 화면은 계산만 하고 주문은 내지 않아요.
      </div>
    </div>
  );
}
