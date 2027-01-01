import { expect, it, vi, afterEach } from "vitest";
import { dividendReport, dividendTick } from "./dividends";
import { nextCheck, report } from "./report";
import { rules } from "./rules";
const row = {
  code: "123456",
  name: "가상회사",
  term: "중간배당",
  cash: 500,
  filing: "20261201000000",
  record: "2026-12-31",
  buy: "2026-12-28",
  ex: "2026-12-29",
  days: 1,
};
const data = { day: "20261224", trading: true, rows: [row] };
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
it("tags overlap, distinguishes differential payouts, and limits mail size", () => {
  const msg = dividendReport(
    { ...data, rows: Array(51).fill({ ...row, differential: true }) },
    { day: "20261223", picks: [row] },
  );
  expect(msg.text).toContain("반등 후보와 중복");
  expect(msg.text).toContain("차등배당");
  expect(msg.text).not.toContain("500원");
  expect(msg.text).toContain("30건");
  expect(msg.text.length).toBeLessThan(12000);
});
it("only sends once when enabled, without a rebound result", async () => {
  const store = new Map();
  vi.stubGlobal("localStorage", {
    getItem: (k) => store.get(k),
    setItem: (k, v) => store.set(k, v),
  });
  vi.stubGlobal("window", { dispatchEvent: () => {} });
  vi.useFakeTimers();
  const mail = vi.fn(async () => data),
    run = () =>
      dividendTick(
        () => true,
        mail,
        () => null,
      );
  vi.setSystemTime(new Date("2026-12-24T08:29:00+09:00"));
  await run();
  expect(mail).not.toHaveBeenCalled();
  vi.setSystemTime(new Date("2026-12-24T08:30:00+09:00"));
  store.set("haru.dividend.v5.off", "1");
  await run();
  expect(mail).not.toHaveBeenCalled();
  store.clear();
  await Promise.all([run(), run()]);
  await run();
  expect(mail.mock.calls.map((c) => c[0])).toEqual(["dividends", "send"]);
  expect(mail.mock.calls[1][1].text).toContain("500원");
});
it("applies strict thresholds to weak candidates", () => {
  const p = { d: "20261223", c: 10000, h: 10100, l: 9700, o: 9900, v: 1 };
  function check(c, o = 10000, l = 9900, score = 62) {
    const t = { ...p, d: "20261224", c, o, l, h: Math.max(c, o) };
    const api = rules(
      { exclude: [] },
      {
        charts_: () => ({ X: [...Array(60).fill(p), t] }),
        disclosures_: () => ({ flags: {} }),
      },
    );
    const q = {
      itemCode: "X",
      marketStatus: "OPEN",
      localTradedAt: "2026-12-24T09:10:00+09:00",
      closePrice: c,
      fluctuationsRatio: (c / 10000 - 1) * 100,
    };
    return api.morning_(
      { day: t.d, min: 550 },
      { ready: [q] },
      { day: p.d, picks: [{ code: "X", score, c: p.c }] },
    ).checks[0].reason;
  }
  expect(check(10099)).toContain("전일 고가");
  expect(check(10100)).toBe("");
  expect(check(10099, 10000, 9900, 70)).toBe("");
  expect(check(10300)).toContain("3%");
  expect(check(10250, 10200)).toContain("2%");
  expect(check(10100, 10000, 9700)).toContain("전일 저가");
});
it("shows seven score components and the next session plan", () => {
  const x = {
    ...row,
    c: 10000,
    h: 10100,
    l: 9700,
    o: 10100,
    priorLow: 10200,
    score: 62,
    points: [19, 15, 3, 5, 10, 10, 0],
    loc: 0.69,
    up: 3.1,
    rsi: 49.4,
    dist: -1.44,
    vm: 1.16,
    d1: -3,
    d3: -7,
    d5: -4,
    relative: -1,
  };
  const msg = report({
    mode: "마감 후",
    day: data.day,
    when: data.day,
    m: { mean: 0, down: 0, ready: [] },
    picks: [x],
  });
  expect(msg.text).toContain("가격 방어 0/10");
  expect(msg.text).toContain("신규 매수 보류");
  expect(nextCheck(x)).toContain("10,100원 이상");
});
