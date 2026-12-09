/**
 * feat/max10-observe-then-enter — 동시진입 최대 10 / 예산 경고 / 일일 매수 횟수 1~20.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render } from "@testing-library/react";

import { RuntimeConfigCard } from "./RuntimeConfigCard";
import { budgetPositionWarning } from "../../utils/budgetWarning";
import {
  PAPER_CAPITAL_LIMITS, PAPER_CAPITAL_PRESETS, normalizePaperCapitalSettings,
} from "../../store/usePaperCapitalSettings";
import { ensurePaperSessionApproval } from "../../services/paperSessionApproval";

afterEach(() => cleanup());

const cfg = (over = {}) => ({
  max_concurrent_positions: { value: 10, min: 1, max: 10 },
  per_stock_budget: { value: 1_000_000, min: 1_000_000, max: 2_000_000 },
  daily_buy_limit_krw: { value: 10_000_000, min: 10_000, max: 50_000_000 },
  total_paper_budget_krw: { value: 10_000_000, min: 100_000, max: 50_000_000 },
  daily_buy_count: { value: 10, min: 1, max: 20, source: "env" },
  paper_entry_limits: {
    daily_buy_krw: 10_000_000, total_budget_krw: 10_000_000,
    max_order_krw: 1_000_000, max_positions: 10, daily_buy_count: 10,
  },
  ...over,
});

describe("budget warning", () => {
  it("default 1,000만 / 100만 / 10종목 → 9종목까지만", () => {
    expect(budgetPositionWarning({ total: 10_000_000, perSymbol: 1_000_000, positions: 10 }))
      .toBe("10종목을 모두 채우려면 총 투자금이 최소 10,100,000원 필요해요(현재 10,000,000원 → 최대 9종목).");
  });
  it("충분하면 경고 없음", () => {
    expect(budgetPositionWarning({ total: 10_100_000, perSymbol: 1_000_000, positions: 10 })).toBeNull();
    expect(budgetPositionWarning({ total: 10_000_000, perSymbol: 1_000_000, positions: 5 })).toBeNull();
  });
});

describe("paper capital settings limits", () => {
  it("max 10, presets 7·10, 11 rejected", () => {
    expect(PAPER_CAPITAL_LIMITS.maxPositions.max).toBe(10);
    expect(PAPER_CAPITAL_PRESETS.maxPositions.map((p) => p.value)).toEqual([3, 5, 7, 10]);
    expect(normalizePaperCapitalSettings({ maxPositions: 10 }).settings.maxPositions).toBe(10);
    expect(normalizePaperCapitalSettings({ maxPositions: 11 }).errors[0]).toContain("10개 이하");
  });
});

describe("RuntimeConfigCard — 10종목 + 일일 매수 횟수", () => {
  it("상한 10, 예산 경고, 다음 승인 문구", () => {
    const v = render(<RuntimeConfigCard config={cfg()} api={{}} />);
    expect(v.getByTestId("rtcfg-mc-value").textContent).toContain("10개");
    expect(v.getByTestId("rtcfg-mc-inc").disabled).toBe(true);
    expect(v.getByTestId("rtcfg-budget-warning").textContent).toContain("최대 9종목");
    expect(v.getByTestId("rtcfg-apply-note").textContent).toContain("다음 승인부터");
  });

  it("일일 매수 횟수 스테퍼 1~20, 15~20 안내, 저장 payload", async () => {
    const api = { runtimeConfigPut: vi.fn(async () => cfg({ daily_buy_count: { value: 20, min: 1, max: 20 } })) };
    const v = render(<RuntimeConfigCard config={cfg()} api={api} />);
    expect(v.getByTestId("rtcfg-dbc-value").textContent).toBe("10회");
    expect(v.getByTestId("rtcfg-dbc-hint").textContent).toContain("15~20");
    for (let i = 0; i < 15; i += 1) fireEvent.click(v.getByTestId("rtcfg-dbc-inc"));
    expect(v.getByTestId("rtcfg-dbc-value").textContent).toBe("20회");
    expect(v.getByTestId("rtcfg-dbc-inc").disabled).toBe(true);
    expect(v.queryByTestId("rtcfg-dbc-hint")).toBeNull();
    fireEvent.click(v.getByTestId("rtcfg-save"));
    await vi.waitFor(() => expect(api.runtimeConfigPut).toHaveBeenCalled());
    expect(api.runtimeConfigPut.mock.calls[0][0].daily_buy_count).toBe(20);
  });

  it("총 투자금 1,010만이면 경고 없음", () => {
    const v = render(<RuntimeConfigCard config={cfg({
      total_paper_budget_krw: { value: 10_100_000, min: 100_000, max: 50_000_000 } })} api={{}} />);
    expect(v.queryByTestId("rtcfg-budget-warning")).toBeNull();
  });
});

describe("approval popup shows 최대 10종목", () => {
  beforeEach(() => { window.__TAURI_INTERNALS__ = { invoke: vi.fn(async () => ({})) }; });
  afterEach(() => { delete window.__TAURI_INTERNALS__; });
  it("uses runtime paper_entry_limits.max_positions", async () => {
    const confirmFn = vi.fn(() => true);
    const api = {
      autoPaperRunReadiness: vi.fn(async () => ({ order_blockers: [] })),
      autoPaperNextTradingDay: vi.fn(async () => ({ today: "2026-12-10", target_date: "2026-12-10" })),
      paperSessionApprovalGet: vi.fn(async () => ({ status: "NONE" })),
      runtimeConfigGet: vi.fn(async () => cfg({ daily_buy_count: { value: 20, min: 1, max: 20 },
        paper_entry_limits: { max_positions: 10, daily_buy_count: 20 } })),
    };
    await ensurePaperSessionApproval({ api, capitalSettings: { maxPositions: 5 }, confirmFn });
    expect(confirmFn.mock.calls[0][0]).toContain("최대 10종목");
    expect(confirmFn.mock.calls[0][0]).toContain("일일 매수 최대 20회");
  });
});
