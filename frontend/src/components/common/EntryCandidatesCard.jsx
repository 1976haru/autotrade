import { useEffect, useRef, useState } from "react";

import { backendApi } from "../../services/backend/client";
import { fmtKRW } from "../../utils/format";

// 관찰 후 진입(OBSERVE_THEN_ENTER) — "오늘의 진입 후보" 카드. 표시 전용(주문 버튼 0개).
//   모든 판단은 서버(/api/auto-paper/entry-candidates)가 한다 — 프론트는 그리기만.
export const ENTRY_POLL_MS = 10_000;

const GATE_LABEL = {
  G0: "관찰", G1: "거래", G2: "수급", G3: "갭", G4: "추격", G5: "테마", G6: "레버리지",
};
const GATE_ORDER = ["G0", "G1", "G2", "G3", "G4", "G5", "G6"];

const pct = (v, digits = 1) => (v == null ? "—" : `${v >= 0 ? "+" : ""}${(v * 100).toFixed(digits)}%`);
const eok = (v) => (v == null ? "—" : `${(v / 100_000_000).toFixed(v >= 10_000_000_000 ? 0 : 1)}억`);

function gateMark(g) {
  if (!g) return { mark: "·", title: "" };
  if (g.status === "fail") return { mark: "✗", title: g.message_ko || "" };
  if (g.status === "off") return { mark: "–", title: "꺼짐" };
  if (g.status === "skip") return { mark: "○", title: g.message_ko || "데이터 없음" };
  return { mark: "✓", title: g.status === "score" ? "점수 반영" : "통과" };
}

export function phaseLine(data) {
  return data?.phase?.message_ko ?? null;
}

export function rejectionLine(top3) {
  if (!Array.isArray(top3) || top3.length === 0) return null;
  return top3.map((r) => `${r.label} ${r.count}`).join(" · ");
}

export function EntryCandidatesCard({ api = backendApi, pollMs = ENTRY_POLL_MS, onData }) {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const onDataRef = useRef(onData);
  useEffect(() => { onDataRef.current = onData; }, [onData]);

  useEffect(() => {
    let alive = true;
    if (typeof api?.autoPaperEntryCandidates !== "function") return undefined;
    const load = async () => {
      try {
        const res = await api.autoPaperEntryCandidates();
        if (!alive) return;
        setData(res);
        setFailed(false);
        onDataRef.current?.(res);
      } catch {
        if (alive) setFailed(true);
      }
    };
    load();
    const t = setInterval(load, pollMs);
    return () => { alive = false; clearInterval(t); };
  }, [api, pollMs]);

  const box = {
    background: "#fff", border: "1px solid rgba(0,0,0,.08)", borderRadius: 16, padding: 18,
    boxShadow: "0 1px 3px rgba(0,0,0,.06)",
  };
  const title = <div style={{ fontSize: 17, fontWeight: 800, marginBottom: 8 }}>오늘의 진입 후보</div>;

  if (!data) {
    return (
      <div data-testid="entry-card" style={box}>
        {title}
        <div data-testid="entry-loading" style={{ fontSize: 13, color: "#64748b" }}>
          {failed ? "진입 후보를 불러오지 못했어요" : "불러오는 중…"}
        </div>
      </div>
    );
  }

  const legacy = data.entry_mode === "legacy";
  const rejection = rejectionLine(data.rejections_top3);
  const shadow = data.shadow_today;

  return (
    <div data-testid="entry-card" style={box}>
      {title}
      <div data-testid="entry-phase" style={{
        fontSize: 14, fontWeight: 800, marginBottom: 6,
        color: data.phase?.phase === "OBSERVING" ? "#92400e" : data.phase?.phase === "OPEN" ? "#166534" : "#334155",
      }}>
        {data.phase?.phase === "OBSERVING" ? "👀 " : data.phase?.phase === "OPEN" ? "✅ " : ""}{phaseLine(data)}
      </div>
      {data.flow_badge_ko && (
        <div data-testid="entry-flow-badge" style={{
          display: "inline-block", fontSize: 12.5, fontWeight: 800, borderRadius: 999,
          padding: "4px 10px", background: "#fde68a", color: "#5a3b00", border: "1px solid #f59e0b",
          marginBottom: 8,
        }}>
          ⚠ {data.flow_badge_ko}
        </div>
      )}
      <div data-testid="entry-summary" style={{ fontSize: 13.5, fontWeight: 700, color: "#0f172a", marginBottom: 8 }}>
        {data.summary?.text_ko}
      </div>
      {legacy && (
        <div style={{ fontSize: 12.5, color: "#64748b", marginBottom: 6 }}>
          기존(legacy) 진입 모드라 아래 조건은 참고용이에요.
        </div>
      )}
      <div style={{ overflowX: "auto" }}>
        <table data-testid="entry-table" style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
          <thead>
            <tr style={{ textAlign: "left", color: "#64748b" }}>
              <th>종목</th><th>거래대금</th><th>속도</th><th>프로그램/기관</th><th>갭</th><th>VWAP 대비</th>
              {GATE_ORDER.map((g) => <th key={g} title={g}>{GATE_LABEL[g]}</th>)}
            </tr>
          </thead>
          <tbody>
            {(data.rows || []).map((r) => (
              <tr key={r.symbol} data-testid={`entry-row-${r.symbol}`}
                style={{ borderTop: "1px solid rgba(0,0,0,.06)", background: r.passed ? "rgba(21,160,95,.06)" : "transparent" }}>
                <td title={r.reason_message_ko}>
                  <div style={{ fontWeight: 800 }}>{r.name || r.symbol}</div>
                  <div style={{ color: "#64748b", fontSize: 11 }}>{r.passed ? "통과" : r.reason_message_ko}</div>
                </td>
                <td>{eok(r.trading_value)}</td>
                <td>{r.pace == null ? "—" : `${r.pace.toFixed(1)}배`}</td>
                <td>
                  {r.program_ratio == null ? "—" : pct(r.program_ratio)}
                  {" / "}
                  {r.institution_ratio == null ? "—" : pct(r.institution_ratio)}
                </td>
                <td>{pct(r.gap)}</td>
                <td>{pct(r.vwap_extension)}</td>
                {GATE_ORDER.map((g) => {
                  const m = gateMark(r.gates?.[g]);
                  return (
                    <td key={g} title={m.title} data-testid={`entry-gate-${r.symbol}-${g}`}
                      style={{ textAlign: "center", color: m.mark === "✗" ? "#b91c1c" : "#166534", fontWeight: 800 }}>
                      {m.mark}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {(data.rows || []).length === 0 && (
        <div style={{ fontSize: 12.5, color: "#64748b", marginTop: 6 }}>
          아직 받은 시세가 없어요 — 장중 스캔이 돌면 채워져요.
        </div>
      )}
      <div data-testid="entry-rejections" style={{ fontSize: 12.5, color: "#334155", marginTop: 10 }}>
        오늘 탈락 사유 상위 3개: {rejection ?? "없음"}
      </div>
      {shadow && !legacy && (
        <div data-testid="entry-shadow" style={{ fontSize: 12, color: "#64748b", marginTop: 4 }}>
          실제 진입 {shadow.observe_actual_buys}건 / legacy였다면 {shadow.legacy_shadow_buys}건
        </div>
      )}
      {data.presweep?.total > 0 && data.presweep?.running && (
        <div style={{ fontSize: 12, color: "#64748b", marginTop: 4 }}>
          사전 스윕 {Math.round((data.presweep.progress || 0) * 100)}% ({fmtKRW(data.presweep.done)}/{fmtKRW(data.presweep.total)})
        </div>
      )}
    </div>
  );
}
