import { it, expect } from "vitest";
import { due, review, report } from "./report";
it("KST windows", () => {
  expect(due(new Date("2026-12-28T00:10:00Z")).mode).toBe("아침 재점검");
  expect(due(new Date("2026-12-28T07:39:00Z"))).toBeNull();
  expect(due(new Date("2026-12-28T07:40:00Z")).mode).toBe("마감 후");
  expect(due(new Date("2026-12-27T07:40:00Z"))).toBeNull();
});
it("same observation date replaces the old entry", () => {
  const k = { day: "20261228" },
    am = {
      ...k,
      rows: [
        { code: "a", observed: 100, pass: true },
        { code: "b", observed: 100, pass: false },
      ],
    };
  const m = {
    ready: [
      { itemCode: "a", closePrice: "101" },
      { itemCode: "b", closePrice: 99 },
    ],
  };
  const r = review(k, m, am, []);
  expect(r.text).toContain("통과 1건 0.75% / 보류 1건 -1.25%");
  expect(review(k, m, am, r.history).history).toHaveLength(1);
});
it("never includes portfolio values", () => {
  const r = {
    mode: "마감 후",
    picks: [],
    day: "20261228",
    when: "16:40",
    m: { blocked: true, mean: -5, down: 1, ready: [{ account: "sensitive" }] },
    info: "자료",
    note: "확인",
    positions: ["sensitive"],
  };
  expect(report(r).text).not.toContain("sensitive");
  expect(report(r).text).toContain("약세");
});

it("keeps checking delayed close quotes through 20:59 KST without a new job id", () => {
  const at = (hm) => due(new Date("2026-12-30T" + hm + ":00+09:00"));
  const first = at("16:40");
  expect(first.mode).toBe("마감 후");
  for (const hm of ["18:57", "19:00", "20:20", "20:59"])
    expect(at(hm)).toEqual(first);
  expect(at("21:00")).toBeNull();
});
it("observes the KRX year-end break and the delayed 2027 opening", () => {
  const at = (s) => due(new Date(s + ":00+09:00"));
  for (const d of ["2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03"]) {
    expect(at(d + "T09:10")).toBeNull();
    expect(at(d + "T16:40")).toBeNull();
  }
  expect(at("2027-01-04T10:09")).toBeNull();
  expect(at("2027-01-04T10:10").mode).toBe("아침 재점검");
  expect(at("2027-01-04T10:31")).toBeNull();
  expect(at("2027-01-05T09:10").mode).toBe("아침 재점검");
});
