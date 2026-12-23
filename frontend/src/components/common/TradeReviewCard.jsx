import { useCallback, useState } from "react";

import { backendApi } from "../../services/backend/client";
import { fmtKRW } from "../../utils/format";

// 매매 복기 — 읽기 전용. 버튼을 눌렀을 때만 조회(폴링 0). 제안만 하고 설정은 바꾸지 않는다.
const PERIODS = [
  { key: "all", label: "전체" },
  { key: "monthly", label: "이번 달" },
  { key: "weekly", label: "이번 주" },
];
const VERDICT = {
  PROFIT: "수익이 뚜렷해요",
  LOSS: "손실이 뚜렷해요",
  UNCLEAR: "우연과 구분되지 않아요",
  TOO_FEW: "아직 거래가 적어요",
};
const MUTED = "rgba(40,20,24,.65)";
const signed = (v) => `${v > 0 ? "+" : ""}${fmtKRW(v)}원`;
const pct = (v) => `${v > 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
const color = (v) => (v > 0 ? "#c0392b" : v < 0 ? "#1f6feb" : "#2a1418");

function Item({ k, v, testid, tone }) {
  return (
    <div>
      <div style={{ fontSize: 12, color: MUTED, fontWeight: 600 }}>{k}</div>
      <div data-testid={testid} style={{ fontSize: 14, fontWeight: 800, color: tone || "#2a1418", marginTop: 2 }}>{v}</div>
    </div>
  );
}

function GroupTable({ title, rows, testid }) {
  return (
    <table data-testid={testid} style={{ width: "100%", marginTop: 12, borderCollapse: "collapse", fontSize: 12.5, color: "#2a1418" }}>
      <thead>
        <tr style={{ color: MUTED, textAlign: "right" }}>
          <th style={{ textAlign: "left", padding: "3px 0" }}>{title}</th>
          <th>건수</th><th>승률</th><th>평균</th><th>순손익</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((g) => (
          <tr key={g.label} style={{ textAlign: "right" }}>
            <td style={{ textAlign: "left", padding: "4px 0", fontWeight: 700 }}>{g.label}</td>
            <td>{g.count}</td>
            <td>{Math.round(g.win_rate * 100)}%</td>
            <td>{pct(g.avg_net_pct)}</td>
            <td style={{ fontWeight: 800, color: color(g.net_pnl_krw) }}>{signed(g.net_pnl_krw)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function TradeReviewCard({ api = backendApi }) {
  const [period, setPeriod] = useState(null);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async (next) => {
    setPeriod(next);
    setLoading(true);
    setFailed(false);
    try {
      setData(await api.performanceReview({ period: next }));
    } catch {
      setData(null);
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }, [api]);

  return (
    <div data-testid="review-card" style={{ background: "rgba(255,255,255,.5)", borderRadius: 12, padding: "12px 14px", marginTop: 12 }}>
      <div style={{ fontSize: 13, fontWeight: 800, color: "#2a1418" }}>매매 복기 (비용 차감 후)</div>
      <div style={{ display: "flex", gap: 6, marginTop: 8 }}>
        {PERIODS.map((p) => (
          <button key={p.key} type="button" data-testid={`review-${p.key}`} disabled={loading} onClick={() => load(p.key)}
            style={{
              flex: 1, padding: "7px 0", borderRadius: 8, fontFamily: "inherit", fontSize: 12.5, fontWeight: 800, cursor: "pointer",
              border: `1px solid ${period === p.key ? "#5b9dff" : "rgba(40,20,24,.2)"}`,
              background: period === p.key ? "rgba(91,157,255,.16)" : "transparent",
              color: period === p.key ? "#2563eb" : "rgba(40,20,24,.75)",
            }}>{p.label}</button>
        ))}
      </div>

      {!period && <div style={{ marginTop: 8, fontSize: 12.5, color: MUTED }}>기간을 누르면 무엇이 문제였는지 정리해요.</div>}
      {loading && <div data-testid="review-loading" style={{ marginTop: 8, fontSize: 12.5, color: MUTED }}>정리하는 중…</div>}
      {failed && !loading && <div data-testid="review-fail" style={{ marginTop: 8, fontSize: 12.5, color: MUTED }}>불러오지 못했어요. 기간을 다시 눌러 주세요.</div>}
      {data?.no_data && !loading && <div data-testid="review-nodata" style={{ marginTop: 8, fontSize: 12.5, color: MUTED }}>이 기간에 끝난 거래가 없어요.</div>}

      {data && !data.no_data && !loading && (
        <>
          <div data-testid="review-verdict" style={{ marginTop: 10, fontSize: 14, fontWeight: 800, color: "#2a1418" }}>
            {data.closed_count}건 · {VERDICT[data.verdict] || VERDICT.UNCLEAR}
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(3,1fr)", gap: 10, marginTop: 8 }}>
            <Item k="비용 전 손익" v={signed(data.gross_pnl_krw)} testid="review-gross" />
            <Item k="비용(추정)" v={`-${fmtKRW(data.cost_krw)}원`} testid="review-cost" />
            <Item k="순손익" v={signed(data.net_pnl_krw)} tone={color(data.net_pnl_krw)} testid="review-net" />
            <Item k="거래 1건 평균" v={signed(data.expectancy_krw)} testid="review-expectancy" />
            <Item k="총이익÷총손실" v={data.profit_factor == null ? "—" : Number(data.profit_factor).toFixed(2)} testid="review-pf" />
            <Item k="최대 낙폭" v={`-${fmtKRW(data.max_drawdown_krw)}원`} testid="review-mdd" />
          </div>
          <div style={{ marginTop: 8, fontSize: 12, color: MUTED }}>
            가장 긴 연속 손실 {data.max_losing_streak}번 · 제일 잘된 3건을 빼면 {signed(data.net_without_top3_krw)}
          </div>
          <ul data-testid="review-suggestions" style={{ margin: "10px 0 0", paddingLeft: 18, fontSize: 13, lineHeight: 1.55, color: "#2a1418" }}>
            {data.suggestions.map((s) => <li key={s}>{s}</li>)}
          </ul>
          <GroupTable title="매수 시간" rows={data.by_hour} testid="review-by-hour" />
          <GroupTable title="매도 이유" rows={data.by_exit} testid="review-by-exit" />
          <div style={{ marginTop: 8, fontSize: 11.5, color: MUTED }}>제안은 참고용이에요. 설정은 자동으로 바뀌지 않아요.</div>
        </>
      )}
    </div>
  );
}
