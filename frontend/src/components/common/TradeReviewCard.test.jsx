import { describe, it, expect, vi, afterEach } from "vitest";
import { render, fireEvent, cleanup, waitFor } from "@testing-library/react";

import { TradeReviewCard } from "./TradeReviewCard";

afterEach(() => cleanup());

const review = {
  no_data: false, closed_count: 40, verdict: "UNCLEAR",
  gross_pnl_krw: 10000, cost_krw: 30000, net_pnl_krw: -20000, expectancy_krw: -500,
  profit_factor: 0.8, max_drawdown_krw: 25000, max_losing_streak: 6, net_without_top3_krw: -50000,
  by_hour: [{ label: "10시대", count: 40, win_rate: 0.4, avg_net_pct: -0.1, net_pnl_krw: -20000, verdict: "UNCLEAR" }],
  by_exit: [{ label: "손절", count: 40, win_rate: 0.4, avg_net_pct: -0.1, net_pnl_krw: -20000, verdict: "UNCLEAR" }],
  suggestions: ["매수 횟수를 줄이세요"],
};

describe("TradeReviewCard", () => {
  it("누르기 전에는 조회하지 않고, 누르면 판정·제안·표를 보여준다", async () => {
    const api = { performanceReview: vi.fn(async () => review) };
    const { getByTestId } = render(<TradeReviewCard api={api} />);
    expect(api.performanceReview).not.toHaveBeenCalled();
    fireEvent.click(getByTestId("review-all"));
    await waitFor(() => expect(getByTestId("review-verdict").textContent).toContain("우연과 구분되지 않아요"));
    expect(api.performanceReview).toHaveBeenCalledWith({ period: "all" });
    expect(getByTestId("review-net").textContent).toBe("-20,000원");
    expect(getByTestId("review-suggestions").textContent).toContain("매수 횟수를 줄이세요");
    expect(getByTestId("review-by-hour").textContent).toContain("10시대");
  });

  it("거래가 없으면 0 대신 없다고 말한다", async () => {
    const api = { performanceReview: vi.fn(async () => ({ no_data: true, closed_count: 0 })) };
    const { getByTestId, queryByTestId } = render(<TradeReviewCard api={api} />);
    fireEvent.click(getByTestId("review-weekly"));
    await waitFor(() => expect(getByTestId("review-nodata")).toBeTruthy());
    expect(queryByTestId("review-net")).toBeNull();
  });

  it("실패하면 이전 숫자를 남기지 않는다", async () => {
    const api = { performanceReview: vi.fn().mockResolvedValueOnce(review).mockRejectedValueOnce(new Error("x")) };
    const { getByTestId, queryByTestId } = render(<TradeReviewCard api={api} />);
    fireEvent.click(getByTestId("review-all"));
    await waitFor(() => expect(getByTestId("review-net")).toBeTruthy());
    fireEvent.click(getByTestId("review-monthly"));
    await waitFor(() => expect(getByTestId("review-fail")).toBeTruthy());
    expect(queryByTestId("review-net")).toBeNull();
  });
});
