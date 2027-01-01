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
  const mode = morningWindow(k)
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
const won = (n) => (Math.round(n * 100) / 100).toLocaleString("ko-KR") + "원";
export function decision(x, morning) {
  if (morning)
    return x.reason
      ? "신규 매수 보류 · " + x.reason
      : "모의 진입 검토 · 시가 이탈 시 취소";
  const grade = x.score < 70 ? "관찰" : "우선 재점검";
  const defense = [
    "시가와 전일 저가 미달",
    "전일 저가 방어 · 시가 미달",
    "시가 방어",
  ][x.points[6] / 5];
  return "신규 매수 보류 · " + grade + " · " + defense;
}
export function explanation(x) {
  const p = x.points;
  return [
    "장중 범위 내 위치 " +
      (x.loc * 100).toFixed(1) +
      "% → " +
      p[0] +
      "/25 · 저점 회복 " +
      x.up.toFixed(2) +
      "% → " +
      p[1] +
      "/15",
    "RSI " +
      x.rsi.toFixed(1) +
      " → " +
      p[2] +
      "/15 · 20일선 대비 " +
      x.dist.toFixed(2) +
      "% → " +
      p[3] +
      "/15",
    "거래량 " +
      x.vm.toFixed(2) +
      "배 → " +
      p[4] +
      "/10 · 60일선 " +
      (p[5] === 10 ? "95% 이상" : p[5] === 5 ? "90~95% 미만" : "90% 미만") +
      " → " +
      p[5] +
      "/10",
    "가격 방어 " +
      p[6] +
      "/10 · 시가 " +
      won(x.o) +
      " · 전일 저가 " +
      won(x.priorLow),
  ];
}
export function nextCheck(x) {
  if (x.score < 70 && x.h * 100 >= x.c * 103)
    return "전일 고가 회복 시 추격 제한에 걸려 다음 날은 관찰만 합니다.";
  return (
    "다음 거래일 · " +
    won(x.c * 0.98) +
    " < 시가 < " +
    won(x.c * 1.02) +
    " · 저가 > " +
    won(x.l) +
    "\n현재가가 시가와 " +
    won(x.c) +
    " 모두 초과" +
    (x.score < 70 ? " · " + won(x.h) + " 이상" : "") +
    " · " +
    won(x.c * 1.03) +
    " 미만"
  );
}
export function report(r) {
  const rows = r.checks || r.picks;
  const lines = [
    r.when +
      " · " +
      r.mode +
      (rows.length === 1
        ? " · " +
          rows[0].name +
          " " +
          rows[0].score +
          "점 · " +
          decision(rows[0], !!r.checks)
        : ""),
    r.m.blocked
      ? "시장 약세로 보류"
      : (r.checks ? "모의 검토 " : "신규 매수 보류 · 관찰 ") +
        r.picks.length +
        "개",
    "대상 평균 " +
      r.m.mean.toFixed(2) +
      "% · 하락 " +
      r.m.down +
      "/" +
      r.m.ready.length +
      "개",
    r.info,
    "관찰용 · 70점 미만은 전일 고가 회복까지 기다립니다. 시장 약세·시세 불일치 시 보류합니다.",
    "",
  ];
  for (const x of rows) {
    lines.push(
      x.name + " (" + x.code + ") · " + x.group + " · " + x.score + "점",
    );
    if (r.checks) lines.push(decision(x, true), x.detail);
    else
      lines.push(
        decision(x, false),
        ...explanation(x),
        r.mode === "마감 후"
          ? nextCheck(x)
          : "장중 잠정 · 마감 후 다시 확인하세요.",
        "기준가 " + won(x.c) + " · 저가 " + won(x.l) + " · 고가 " + won(x.h),
        "1일 " +
          x.d1.toFixed(2) +
          "% · 3일 " +
          x.d3.toFixed(2) +
          "% · 5일 " +
          x.d5.toFixed(2) +
          "% · 대상 평균 대비 " +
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
