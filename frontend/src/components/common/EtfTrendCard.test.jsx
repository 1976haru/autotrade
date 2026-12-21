import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, waitFor } from "@testing-library/react";

import { EtfTrendCard, trendLabel } from "./EtfTrendCard";

afterEach(() => cleanup());

const plan = (over = {}) => ({
  complete: true,
  rows: [
    { symbol: "069500", name: "KODEX 200", data_ok: true, above_trend: true, target_weight: 0.2, last_close: 100000, reference_quantity: 20 },
    { symbol: "153130", name: "KODEX 단기채권", data_ok: true, above_trend: null, target_weight: 0.8, last_close: 110000, reference_quantity: 72 },
  ],
  ...over,
});

describe("EtfTrendCard", () => {
  it("버튼을 누르기 전에는 조회하지 않고, 누르면 투자금으로 조회해 표를 그린다", async () => {
    const api = { lowfreqEtfTrend: vi.fn(async () => plan()) };
    const v = render(<EtfTrendCard api={api} />);
    expect(api.lowfreqEtfTrend).not.toHaveBeenCalled();
    fireEvent.change(v.getByTestId("etf-budget"), { target: { value: "5000000" } });
    fireEvent.click(v.getByTestId("etf-load"));
    await waitFor(() => expect(v.getByTestId("etf-row-069500").textContent).toContain("보유"));
    expect(api.lowfreqEtfTrend).toHaveBeenCalledWith(5000000);
    expect(v.getByTestId("etf-row-153130").textContent).toContain("80%");
    expect(v.queryByTestId("etf-incomplete")).toBeNull();
  });

  it("범위를 벗어난 투자금은 조회를 막는다", () => {
    const v = render(<EtfTrendCard api={{ lowfreqEtfTrend: vi.fn() }} />);
    fireEvent.change(v.getByTestId("etf-budget"), { target: { value: "5" } });
    expect(v.getByTestId("etf-load").disabled).toBe(true);
    expect(v.getByTestId("etf-budget-error")).toBeTruthy();
  });

  it("오류와 자료 부족을 알린다", async () => {
    const api = { lowfreqEtfTrend: vi.fn().mockRejectedValueOnce(new Error("연결 안 됨")).mockResolvedValueOnce(plan({ complete: false })) };
    const v = render(<EtfTrendCard api={api} />);
    fireEvent.click(v.getByTestId("etf-load"));
    await waitFor(() => expect(v.getByTestId("etf-error").textContent).toContain("연결 안 됨"));
    fireEvent.click(v.getByTestId("etf-load"));
    await waitFor(() => expect(v.getByTestId("etf-incomplete")).toBeTruthy());
    expect(v.queryByTestId("etf-error")).toBeNull();
  });

  it("신호 이름", () => {
    expect(trendLabel({ above_trend: false, data_ok: true })).toBe("쉬기");
    expect(trendLabel({ above_trend: false, data_ok: false })).toBe("자료 부족");
  });
});
