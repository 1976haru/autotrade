import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, waitFor } from "@testing-library/react";

import { EntryCandidatesCard, rejectionLine } from "./EntryCandidatesCard";

afterEach(() => cleanup());

const payload = (over = {}) => ({
  entry_mode: "observe_then_enter",
  phase: { phase: "OBSERVING", message_ko: "관찰 중 — 09:50부터 진입해요" },
  summary: { text_ko: "스캔 3종목 중 진입 조건 통과 1종목 · 오늘 매수 0건" },
  flow_badge_ko: "수급 데이터 없음 — 수급 가산점 없이 진입 중",
  rows: [{ symbol: "005930", name: "삼성전자", trading_value: 9e11, pace: 1.2, passed: false,
    reason_message_ko: "관찰 중", gates: { G0: { status: "fail", message_ko: "관찰 중" }, G1: { status: "pass" } } }],
  rejections_top3: [{ label: "추격 금지", count: 42 }, { label: "거래 부진", count: 17 }, { label: "갭 관찰 중", count: 9 }],
  shadow_today: { observe_actual_buys: 2, legacy_shadow_buys: 5 },
  ...over,
});

describe("EntryCandidatesCard", () => {
  it("관찰 중 문구, 수급 배지, 요약, 게이트 표시, 탈락 상위3", async () => {
    const api = { autoPaperEntryCandidates: vi.fn(async () => payload()) };
    const v = render(<EntryCandidatesCard api={api} pollMs={60_000} />);
    await waitFor(() => expect(v.getByTestId("entry-phase").textContent).toContain("09:50부터 진입해요"));
    expect(v.getByTestId("entry-flow-badge").textContent).toContain("수급 데이터 없음");
    expect(v.getByTestId("entry-summary").textContent).toContain("통과 1종목");
    expect(v.getByTestId("entry-gate-005930-G0").textContent).toBe("✗");
    expect(v.getByTestId("entry-rejections").textContent).toContain("추격 금지 42 · 거래 부진 17 · 갭 관찰 중 9");
    expect(v.getByTestId("entry-shadow").textContent).toContain("legacy였다면 5건");
  });
  it("진입 가능 시간 + 배지 없음", async () => {
    const api = { autoPaperEntryCandidates: vi.fn(async () => payload({
      phase: { phase: "OPEN", message_ko: "진입 가능 시간" }, flow_badge_ko: null })) };
    const v = render(<EntryCandidatesCard api={api} pollMs={60_000} />);
    await waitFor(() => expect(v.getByTestId("entry-phase").textContent).toContain("진입 가능 시간"));
    expect(v.queryByTestId("entry-flow-badge")).toBeNull();
  });
  it("rejectionLine empty", () => { expect(rejectionLine([])).toBeNull(); });
});
