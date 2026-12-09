import { useEffect, useState } from "react";

import { backendApi } from "../../services/backend/client";

// 관찰 후 진입 — 진입 조건 설정 카드. 매수를 *줄이는* 필터만 켜고 끈다(주문 0건).
//   값 검증·저장은 서버(/api/runtime-config/entry)가 한다. 변경은 다음 스캔 틱부터 적용.
const MODE_LABEL = { observe_then_enter: "관찰 후 진입", legacy: "기존 방식" };
const GATE_LABEL = { gate: "필수", score: "가산점", off: "끔" };

const ENUM_ROWS = [
  ["entry_value_mode", "거래 활발도"],
  ["entry_flow_mode", "수급(기관·프로그램)"],
  ["entry_gap_mode", "갭상승 관찰"],
  ["entry_chase_mode", "추격 금지"],
  ["entry_theme_mode", "주도 테마"],
  ["entry_leveraged_mode", "레버리지 제외"],
];

export function gateWarning(values) {
  if (!values) return null;
  if (values.entry_flow_mode === "gate") {
    return "수급 '필수'는 기관·프로그램 매수가 확인된 종목만 사서 거래 수가 크게 줄 수 있어요.";
  }
  if (values.entry_flow_require_data) {
    return "수급 데이터가 없으면 매수하지 않아요 — 모의 서버에서 데이터가 안 오면 하루 종일 매수 0건일 수 있어요.";
  }
  return null;
}

export function EntrySettingsCard({ api = backendApi }) {
  const [cfg, setCfg] = useState(null);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);
  const [note, setNote] = useState(null);

  useEffect(() => {
    let alive = true;
    if (typeof api?.runtimeEntryConfigGet !== "function") return undefined;
    api.runtimeEntryConfigGet()
      .then((r) => { if (alive) setCfg(r); })
      .catch(() => { if (alive) setError("진입 설정을 불러오지 못했어요"); });
    return () => { alive = false; };
  }, [api]);

  const save = async (partial) => {
    setSaving(true);
    setError(null);
    try {
      const r = await api.runtimeEntryConfigPut(partial);
      setCfg((prev) => ({ ...prev, ...r, values: r.values ?? prev?.values }));
      setNote("저장했어요 — 다음 스캔부터 적용돼요.");
    } catch (e) {
      setError(e?.message || "저장하지 못했어요");
    } finally {
      setSaving(false);
    }
  };

  const box = {
    background: "#fff", border: "1px solid rgba(0,0,0,.08)", borderRadius: 16, padding: 18,
    boxShadow: "0 1px 3px rgba(0,0,0,.06)",
  };
  const select = { fontSize: 13, padding: "4px 6px", borderRadius: 8 };
  const v = cfg?.values;

  return (
    <div data-testid="entry-settings" style={box}>
      <div style={{ fontSize: 17, fontWeight: 800, marginBottom: 8 }}>진입 조건</div>
      {!v && <div style={{ fontSize: 13, color: "#64748b" }}>{error || "불러오는 중…"}</div>}
      {v && (
        <div style={{ display: "grid", gridTemplateColumns: "auto 1fr", gap: "8px 12px", alignItems: "center", fontSize: 13.5 }}>
          <label htmlFor="entry-mode">진입 모드</label>
          <select id="entry-mode" data-testid="entry-mode" style={select} disabled={saving}
            value={v.entry_mode} onChange={(e) => save({ entry_mode: e.target.value })}>
            {(cfg.options?.entry_mode || []).map((m) => <option key={m} value={m}>{MODE_LABEL[m] || m}</option>)}
          </select>
          <label htmlFor="entry-open">진입 시작 시각</label>
          <select id="entry-open" data-testid="entry-open-time" style={select}
            disabled={saving || v.entry_mode === "legacy"}
            value={v.entry_open_time} onChange={(e) => save({ entry_open_time: e.target.value })}>
            {(cfg.options?.entry_open_time || []).map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
          {ENUM_ROWS.map(([key, label]) => (
            <FragmentRow key={key}>
              <label htmlFor={key}>{label}</label>
              <select id={key} data-testid={`entry-${key}`} style={select}
                disabled={saving || v.entry_mode === "legacy"}
                value={v[key]} onChange={(e) => save({ [key]: e.target.value })}>
                {(cfg.options?.[key] || []).map((m) => <option key={m} value={m}>{GATE_LABEL[m] || m}</option>)}
              </select>
            </FragmentRow>
          ))}
        </div>
      )}
      {v && gateWarning(v) && (
        <div data-testid="entry-gate-warning" style={{
          marginTop: 10, fontSize: 12.5, fontWeight: 700, borderRadius: 10, padding: "8px 10px",
          background: "#fde68a", color: "#5a3b00",
        }}>
          ⚠ {gateWarning(v)}
        </div>
      )}
      {v && error && <div data-testid="entry-settings-error" style={{ marginTop: 8, fontSize: 12.5, color: "#b91c1c" }}>{error}</div>}
      {note && !error && <div style={{ marginTop: 8, fontSize: 12.5, color: "#166534" }}>{note}</div>}
      <div style={{ marginTop: 8, fontSize: 12, color: "#64748b" }}>
        이 조건은 신규 매수만 줄여요. 매도·손절·장마감 청산에는 영향이 없어요.
      </div>
    </div>
  );
}

function FragmentRow({ children }) {
  return <>{children}</>;
}
