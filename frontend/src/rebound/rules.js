// Shared between the desktop panel and Apps Script. All data sources are injected.
export function rules(CFG, { quotes_, charts_, financials_, disclosures_ }) {
  const GROUPS = `
반도체 005930 000660 042700
전자부품 009150 066570 011070
자동차 005380 000270 012330 161390
은행 105560 055550 086790 316140 024110 323410
보험 032830 000810 005830
증권금융 138040 006800 005940 071050 016360 039490
통신 017670 030200 032640
IT서비스 018260 307950 064400
인터넷 035420 035720
필수소비 033780 003230
생활소비 090430 021240
제약바이오 207940 068270 000100 128940
복합지주 028260 034730 003550 267250 078930 006260
철강소재 005490 047050
에너지화학 051910 096770 010950 015760
운송 011200 003490 086280
전기설비 010120 267260 298040
건설 028050 000720
조선 009540 329180 010140 042660 443060
배터리 373220 006400
산업기계 034020 064350
항공우주 012450 047810 079550
콘텐츠 259960 352820
`
    .trim()
    .split("\n")
    .reduce((o, row) => {
      const [g, ...cc] = row.trim().split(/\s+/);
      cc.forEach((c) => (o[c] = g));
      return o;
    }, {});
  const num = (x) => Number(String(x).replace(/[,\s원배%]/g, ""));
  const avg = (a) => a.reduce((s, x) => s + x, 0) / a.length;
  const pct = (a, b) => 100 * (a / b - 1);
  const pc = (x) => (x > 0 ? "+" : "") + x.toFixed(2) + "%";
  const won = (x) => Math.round(x).toLocaleString("en-US") + "원";
  const tail = (a, n = 1) => a[a.length - n];
  const fmt = (d) => d.slice(0, 4) + "." + d.slice(4, 6) + "." + d.slice(6);
  function bars_(raw) {
    if (!Array.isArray(raw) || raw.some((x) => !x)) return [];
    return raw
      .map((x) => ({
        d: String(x.localDate),
        c: num(x.closePrice),
        o: num(x.openPrice),
        h: num(x.highPrice),
        l: num(x.lowPrice),
        v: num(x.accumulatedTradingVolume),
      }))
      .sort((a, b) => a.d.localeCompare(b.d));
  }
  function okBar_(b) {
    return (
      /^\d{8}$/.test(b.d) &&
      b.l > 0 &&
      b.v > 0 &&
      b.h >= Math.max(b.o, b.c) &&
      b.l <= Math.min(b.o, b.c) &&
      isFinite(b.h + b.v)
    );
  }
  function stats_(a) {
    if (a.length < 61) return null;
    const w = a.slice(-61),
      b = tail(w);
    if (
      !w.every(
        (x, i) =>
          okBar_(x) &&
          (!i || (w[i - 1].d < x.d && Math.abs(pct(x.c, w[i - 1].c)) < 30.1)),
      )
    )
      return null;
    const r = (n) => pct(b.c, tail(w, n + 1).c),
      d1 = r(1),
      d3 = r(3),
      d5 = r(5),
      prev = pct(tail(w, 2).c, tail(w, 3).c);
    const win = w.slice(-21, -1),
      cash = avg(win.map((x) => ((x.h + x.l + x.c) * x.v) / 3)) / 1e8;
    const vm = b.v / avg(win.map((x) => x.v)),
      loc = b.h === b.l ? 0 : (b.c - b.l) / (b.h - b.l);
    const m20 = avg(w.slice(-20).map((x) => x.c)),
      m60 = avg(w.slice(-60).map((x) => x.c));
    const dist = pct(b.c, m20),
      up = pct(b.c, b.l);
    let gain = 0,
      loss = 0,
      jump = 0;
    for (let i = 1; i < w.length; i++) {
      const delta = w[i].c - w[i - 1].c;
      gain = (i <= 14 ? gain : (gain * 13) / 14) + Math.max(0, delta);
      loss = (i <= 14 ? loss : (loss * 13) / 14) + Math.max(0, -delta);
      if (i >= 41) jump = Math.max(jump, Math.abs(pct(w[i].c, w[i - 1].c)));
    }
    const rsi = gain + loss ? (100 * gain) / (gain + loss) : 50;
    if (
      cash < 100 ||
      jump >= 15 ||
      r(20) > 25 ||
      r(20) < -25 ||
      d1 <= -10 ||
      d3 <= -15 ||
      d5 <= -18 ||
      d1 > 2.5
    )
      return null;
    if (
      !(d1 <= -3 || prev <= -3 || d3 <= -5 || d5 <= -7) ||
      dist >= 0 ||
      loc < 0.35 ||
      up < 0.7 ||
      rsi > 55 ||
      vm >= 4
    )
      return null;
    // 0~100점. 가중치는 사전에 정한 관찰 기준이며 확률로 환산하지 않는다.
    const points = [
      loc >= 0.7 ? 25 : loc >= 0.5 ? 19 : 12,
      up >= 2 ? 15 : up >= 1.2 ? 10 : 5,
      rsi < 30 ? 15 : rsi <= 40 ? 12 : rsi <= 47 ? 8 : 3,
      dist <= -5 ? 15 : dist <= -3 ? 10 : 5,
      vm >= 1 && vm <= 2.5 ? 10 : vm >= 0.7 && vm <= 3 ? 6 : 2,
      b.c >= m60 * 0.95 ? 10 : b.c >= m60 * 0.9 ? 5 : 0,
      b.c >= b.o ? 10 : b.c >= tail(w, 2).l ? 5 : 0,
    ];
    const score = points.reduce((a, b) => a + b, 0);
    return {
      d: b.d,
      c: b.c,
      l: b.l,
      h: b.h,
      o: b.o,
      priorLow: tail(w, 2).l,
      d1,
      d3,
      d5,
      prev,
      rsi,
      dist,
      loc,
      up,
      cash,
      vm,
      score,
      points,
    };
  }
  function shortlist_(arr, limit) {
    const counts = {},
      out = [];
    for (const x of arr
      .slice()
      .sort((a, b) => b.score - a.score || b.loc - a.loc || b.cash - a.cash)) {
      if (x.score < CFG.minimum || (counts[x.group] || 0) >= 2) continue;
      counts[x.group] = (counts[x.group] || 0) + 1;
      out.push(x);
      if (out.length >= limit) break;
    }
    return out;
  }
  function stress_(changes) {
    return (
      avg(changes) <= -2.5 ||
      changes.filter((x) => x < 0).length / changes.length >= 0.85
    );
  }

  function kst_(now) {
    const k = new Date(+now + 32400000),
      iso = k.toISOString();
    return {
      day: iso.slice(0, 10).replace(/-/g, ""),
      week: k.getUTCDay(),
      hm: iso.slice(11, 16),
      min: k.getUTCHours() * 60 + k.getUTCMinutes(),
    };
  }
  function back_(d, n) {
    return new Date(
      Date.UTC(+d.slice(0, 4), +d.slice(4, 6) - 1, +d.slice(6) - n),
    )
      .toISOString()
      .slice(0, 10)
      .replace(/-/g, "");
  }
  function market_(k) {
    const stocks = quotes_();
    if (!Array.isArray(stocks) || stocks.length < 60)
      throw Error("코스피 목록 응답 형식 확인 필요");
    const records = stocks.filter(
      (x) =>
        GROUPS[x.itemCode] &&
        x.stockEndType === "stock" &&
        x.stockType === "domestic",
    );
    if (records.length < 30)
      throw Error("종목 목록이 부족합니다. 데이터 형식을 확인하세요.");
    const current = records.filter(
      (x) => String(x.localTradedAt).slice(0, 10).replace(/-/g, "") === k.day,
    );
    if (!current.length) return null;
    if (new Set(current.map((x) => x.itemCode)).size !== current.length)
      throw Error("시세 목록 중복으로 보류했습니다.");
    const ready = current.filter(
      (x) =>
        x.tradeStopType &&
        x.tradeStopType.name === "TRADING" &&
        (!x.tradableStatus || x.tradableStatus === "tradable") &&
        num(x.closePrice) > 0 &&
        String(x.fluctuationsRatio ?? "").trim() !== "" &&
        isFinite(num(x.fluctuationsRatio)) &&
        num(x.marketValue) >= 30000,
    );
    if (ready.length < 25 || ready.length < 0.6 * records.length)
      throw Error("당일 자료가 불충분해 선별을 보류했습니다.");
    const open = ready.some((x) => x.marketStatus === "OPEN");
    if (
      k.min >= 945 &&
      !open &&
      ready.some((x) => !["CLOSE", "CLOSED"].includes(x.marketStatus))
    )
      throw Error("마감 상태 미확인");
    if (
      k.min < 660 &&
      ready.filter((x) => fresh_(x, k)).length < ready.length * 0.8
    )
      throw Error("아침 시세가 지연되어 보류했습니다.");
    const early = k.min < 945 || open;
    const changes = ready.map((x) => num(x.fluctuationsRatio));
    return {
      ready,
      early,
      mean: avg(changes),
      down: changes.filter((x) => x < 0).length,
      blocked: CFG.guard && stress_(changes),
    };
  }
  function fresh_(x, k) {
    const t = new Date(x.localTradedAt);
    if (!isFinite(+t)) return false;
    const age = k.min - kst_(t).min;
    return x.marketStatus === "OPEN" && age >= -1 && age <= 10;
  }
  function matches_(a, x, k, early) {
    const b = tail(a);
    return (
      a.length >= 61 &&
      okBar_(b) &&
      b.d === k.day &&
      Math.abs(pct(b.c, num(x.closePrice))) <= (early ? 1.2 : 0.11)
    );
  }
  function sameBase_(a, x) {
    const implied = num(x.closePrice) / (1 + num(x.fluctuationsRatio) / 100);
    return Math.abs(pct(implied, tail(a, 2).c)) <= 0.5;
  }
  function quality_(row) {
    if (!row || !Array.isArray(row.totalInfos)) return null;
    const find = (c) => row.totalInfos.find((x) => x.code === c);
    const eps = find("eps"),
      per = find("per");
    if (!eps || !per) return null;
    if (
      /투자경고|투자위험|거래정지|관리종목|투자주의|단기과열/.test(
        JSON.stringify(row.iconInfos || []),
      )
    )
      return false;
    return num(eps.value) > 0 && num(per.value) > 0 && num(per.value) <= 50;
  }
  function scan_(k, m, prior) {
    const base = m.ready.filter((x) => !CFG.exclude.includes(x.itemCode)),
      codes = base.map((x) => x.itemCode);
    const history = Array.from(
      new Set(prior.flatMap((r) => r.picks.map((x) => x.code))),
    );
    const data = charts_(Array.from(new Set(codes.concat(history))), k);
    const rows = [];
    let good = 0,
      missing = 0,
      diff = 0;
    for (const x of base) {
      const c = x.itemCode,
        a = data[c];
      if ((m.early && !fresh_(x, k)) || !matches_(a, x, k, m.early)) continue;
      good++;
      if (!sameBase_(a, x)) {
        diff++;
        continue;
      }
      const s = stats_(a);
      if (s && s.score >= CFG.minimum && !m.blocked)
        rows.push({ ...s, code: c, name: x.stockName, group: GROUPS[c] });
    }
    if (good > 0 && good === diff)
      throw Error("모든 종목의 비교 기준가가 달라 보류했습니다.");
    if (!base.length || good - diff < base.length * 0.8)
      throw Error(
        "당일 시세와 일봉이 맞지 않거나 일봉 20% 초과 누락으로 보류했습니다.",
      );
    const more = financials_(rows.map((x) => x.code));
    if (more === undefined) return rows.map((x) => x.code);
    const qualified = rows.filter((x) => {
      const v = more[x.code],
        q = v && v.itemCode === x.code ? quality_(v) : null;
      if (q === null) missing++;
      return q === true;
    });
    if (rows.length && missing === rows.length)
      throw Error("EPS 및 PER 자료를 확인할 수 없어 보류했습니다.");
    const dart = qualified.length
      ? disclosures_(k.day)
      : { flags: {}, note: "후보가 없어 공시 점검 생략" };
    const picks = shortlist_(
      qualified.filter((x) => !dart.flags[x.code]),
      CFG.max,
    );
    const priorCodes = new Set(
      prior.length ? tail(prior).picks.map((p) => p.code) : [],
    );
    for (const x of picks) {
      x.repeat = priorCodes.has(x.code);
      x.relative = x.d1 - m.mean;
      x.margin = pct(x.l, x.c);
    }
    const follow = [];
    if (!m.early)
      for (const record of prior)
        for (const x of record.picks) {
          const a = data[x.code],
            i = a.findIndex((b) => b.d === record.day),
            n = a.length - i - 1;
          if (
            i < 0 ||
            n < 1 ||
            n > 2 ||
            tail(a).d !== k.day ||
            !a.slice(i).every(okBar_) ||
            (x.c && !record.early && Math.abs(pct(a[i].c, x.c)) > 0.11) ||
            a
              .slice(i + 1)
              .some((b, j) => Math.abs(pct(b.c, a[i + j].c)) >= 30.1)
          )
            continue;
          follow.push(
            x.name +
              " · " +
              fmt(record.day).slice(5) +
              " 선정 → " +
              n +
              "일차 " +
              pc(pct(tail(a).c, a[i + 1].o)),
          );
        }
    return {
      picks,
      follow,
      note: dart.note,
      info:
        "일봉 일치 " +
        good +
        "/" +
        base.length +
        "개 · 기준가 차이 제외 " +
        diff +
        "개 · 재무자료 누락 " +
        missing +
        "개 · 공시 제외 " +
        qualified.filter((x) => dart.flags[x.code]).length +
        "개",
    };
  }
  function morning_(k, m, rec) {
    const data = charts_(
        rec.picks.map((x) => x.code),
        k,
      ),
      dart = disclosures_(k.day);
    const checks = [];
    let current = 0;
    for (const x of rec.picks) {
      const a = data[x.code],
        t = tail(a),
        p = tail(a, 2),
        quote = m.ready.find((y) => y.itemCode === x.code);
      let reason = "",
        detail = "";
      if (CFG.exclude.includes(x.code)) reason = "사용자 제외";
      else if (
        !quote ||
        !fresh_(quote, k) ||
        !matches_(a, quote, k, true) ||
        p.d !== rec.day ||
        !okBar_(p)
      )
        reason = "기준일·가격 확인 불가";
      else {
        current++;
        const gap = pct(t.o, p.c);
        detail =
          "시가 갭 " +
          pc(gap) +
          " · 현재 " +
          won(t.c) +
          " · 전일 저가 " +
          won(p.l) +
          " · 시가 " +
          won(t.o) +
          " · 장중 저가 " +
          won(t.l) +
          " · 전일 고가 " +
          won(p.h);
        if (
          (x.c && !rec.early && Math.abs(pct(p.c, x.c)) > 0.11) ||
          !sameBase_(a, quote)
        )
          reason = "기준가 차이 · 권리락 등 확인";
        else if (m.blocked) reason = "시장 전반 약세";
        else if (dart.flags[x.code]) reason = "주요 공시";
        else if (Math.abs(t.o - p.c) * 100 >= p.c * 2)
          reason = "시가 갭 2% 이상";
        else if (t.l <= p.l) reason = "전일 저가 도달 또는 이탈";
        else if (t.c <= t.o) reason = "시가 회복 미확인";
        else if (t.c * 100 >= p.c * 103) reason = "전일 대비 3% 이상 상승";
        else if (t.c <= p.c) reason = "전일 종가 회복 대기";
        else if (x.score < 70 && t.c < p.h)
          reason = "70점 미만 · 전일 고가 회복 대기";
      }
      checks.push({
        ...x,
        detail,
        reason,
        observed: detail && !reason.startsWith("기준가") ? t.c : null,
      });
    }
    if (!current && checks.some((x) => x.reason !== "사용자 제외")) {
      const dated = rec.picks
        .map((x) => data[x.code])
        .filter((a) => a.length >= 2 && tail(a).d === k.day);
      if (dated.length && dated.every((a) => tail(a, 2).d > rec.day))
        return null;
      throw Error("직전 거래일 자료 또는 아침 시세 대조 실패");
    }
    return {
      checks,
      picks: checks.filter((x) => !x.reason),
      note: dart.note,
      info:
        fmt(rec.day) +
        " 후보 중 시가 위에서 전일 저가를 지킨 종목 · 아침 재점검",
    };
  }

  return {
    market_,
    scan_,
    morning_,
    kst_,
    bars_,
    back_,
    fmt,
    won,
    pc,
    pct,
    tail,
    num,
    stats_,
    shortlist_,
    quality_,
    stress_,
    GROUPS,
  };
}
