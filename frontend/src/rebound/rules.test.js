import { describe, expect, it } from "vitest";
import { rules } from "./rules";
import mail from "./Rebound.gs?raw";
import source from "./rules.js?raw";
import { runInNewContext } from "node:vm";

const cfg = { minimum: 55, guard: true, max: 7, exclude: [] };
const api = rules(cfg, {});
describe("반등 후보", () => {
  it("시각 변환, 시장 급락 및 업종 집중", () => {
    expect(api.kst_(new Date("2026-01-02T00:10:00Z")).hm).toBe("09:10");
    expect(api.stress_([-1, -2, -3, -4])).toBe(true);
    expect(api.stress_([0, 1, -1])).toBe(false);
    expect(
      api
        .shortlist_(
          [60, 76, 77, 51].map((score) => ({ score, group: "반도체" })),
          7,
        )
        .map((x) => x.score),
    ).toEqual([77, 76]);
  });
  it("공백 일봉 및 적자 제외", () => {
    expect(api.stats_([])).toBeNull();
    expect(
      api.quality_({
        totalInfos: [
          { code: "eps", value: "-5원" },
          { code: "per", value: "12배" },
        ],
      }),
    ).toBe(false);
  });
  it("지연, 중복 및 이전 날짜 차단", () => {
    const stocks = Object.keys(api.GROUPS).map((itemCode) => ({
      itemCode,
      stockEndType: "stock",
      stockType: "domestic",
      tradeStopType: { name: "TRADING" },
      closePrice: 100,
      fluctuationsRatio: "0",
      marketValue: "50,000",
      marketStatus: "OPEN",
      localTradedAt: "2026-01-02T09:10:00+09:00",
    }));
    const m = rules(cfg, { quotes_: () => stocks });
    const k = { day: "20260102", min: 550 };
    expect(m.market_(k).ready.length).toBe(75);
    expect(m.market_({ ...k, day: "20260103" })).toBeNull();
    expect(() => m.market_({ ...k, min: 570 })).toThrow(/지연/);
    stocks.push(stocks[0]);
    expect(() => m.market_(k)).toThrow(/중복/);
  });
  it("메일 코드 결합, 수신자 검사와 비용 차감", () => {
    const bundle =
      mail + "\n" + source.replace("export function rules", "function rules");
    const run = (s) => runInNewContext(bundle + "\n" + s, {});
    expect(() => run("recipient_()")).toThrow();
    expect(
      run(`const store={getProperty:key=>key==="recheck_v2"?JSON.stringify({day:'20260102',items:[['005930',100,true],['000660',100,false]]}):null,setProperty:()=>{}};
 review_({day:'20260102'},{ready:[{itemCode:'005930',closePrice:101},{itemCode:'000660',closePrice:99}]},store)`),
    ).toContain("통과 1건 +0.75%  /  보류 1건 -1.25%");
  });
});
