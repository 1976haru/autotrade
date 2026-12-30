import { rules } from "./rules";
const { kst_ } = rules({}, {});
// KRX 2026 year-end notice (2026-12-17). A fresh same-day quote is
// still required on every other weekday, including unscheduled closures.
export function morningWindow(k) {
  const start = k.day === "20270104" ? 610 : 550;
  return k.min >= start && k.min <= 630;
}
export function due(now) {
  const k = kst_(now);
  if (k.week === 0 || k.week === 6 || ["20261231", "20270101"].includes(k.day))
    return null;
  const mode =
    morningWindow(k)
      ? "아침 재점검"
      : k.min >= 1000 && k.min < 1260
        ? "마감 후"
        : "";
  return mode ? { id: k.day + mode, day: k.day, mode } : null;
}
export function review(k, m, am, history) {
  if (!m.early && am?.day === k.day) {
    const pairs = [
      [0, 0],
      [0, 0],
    ];
    for (const row of am.rows) {
      const quote = m.ready.find((x) => x.itemCode === row.code);
      const price = Number(String(quote?.closePrice).replaceAll(",", ""));
      if (!(price > 0 && row.observed > 0)) continue;
      const move = (price / row.observed - 1) * 100;
      if (Math.abs(move) > 45) continue;
      const group = pairs[row.pass ? 0 : 1];
      group[0]++;
      group[1] += move;
    }
    history = [
      ...history.filter((x) => x.day !== k.day),
      { day: k.day, pairs },
    ].slice(-20);
  }
  const text = history.length
    ? ["통과", "보류"]
        .map((name, i) => {
          const n = history.reduce((s, x) => s + x.pairs[i][0], 0);
          const total = history.reduce((s, x) => s + x.pairs[i][1], 0);
          return (
            name +
            " " +
            n +
            "건 " +
            (n ? (total / n - 0.25).toFixed(2) + "%" : "집계 전")
          );
        })
        .join(" / ")
    : "";
  return {
    history,
    text: text
      ? "최근 " +
        history.length +
        "회 아침 관찰가 → 종가 · 가정 비용 0.25%p 차감 · " +
        text
      : "",
  };
}
export function report(r) {
  const rows = r.checks || r.picks;
  const lines = [
    r.when + " · " + r.mode,
    r.m.blocked ? "시장 약세로 보류" : "통과 " + r.picks.length + "개",
    "대상 평균 " +
      r.m.mean.toFixed(2) +
      "% · 하락 " +
      r.m.down +
      "/" +
      r.m.ready.length +
      "개",
    r.info,
    "",
  ];
  for (const x of rows) {
    lines.push(
      x.name + " (" + x.code + ") · " + x.group + " · " + x.score + "점",
    );
    if (r.checks)
      lines.push(x.reason ? "보류 · " + x.reason : "재점검 통과", x.detail);
    else
      lines.push(
        "기준가 " +
          x.c +
          "원 · 저가 " +
          x.l +
          "원 · 저점 회복 " +
          x.up.toFixed(2) +
          "%",
        "1일 " +
          x.d1.toFixed(2) +
          "% · 3일 " +
          x.d3.toFixed(2) +
          "% · 5일 " +
          x.d5.toFixed(2) +
          "% · RSI " +
          x.rsi.toFixed(1),
        "거래량 " +
          x.vm.toFixed(2) +
          "배 · 대상 평균 대비 " +
          x.relative.toFixed(2) +
          "%p",
      );
    lines.push("");
  }
  if (r.follow?.length)
    lines.push("이전 후보 · 다음 거래일 시가 기준, 비용 차감 전", ...r.follow);
  if (r.review) lines.push(r.review);
  lines.push(
    r.note,
    "관찰용 · 점수는 상승 확률이 아닙니다. 비공식 시세의 지연과 누락에 유의하세요.",
  );
  return { day: r.day, mode: r.mode, text: lines.join("\n") };
}
