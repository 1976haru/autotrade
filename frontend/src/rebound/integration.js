import { backendFetch } from "../services/backend/client";
import {
  readDesktopPortInfo,
  judgeBackendIdentity,
} from "../desktop/backendIdentity";
import { rules } from "./rules";
import { review, due, report, morningWindow } from "./report";

const planKey = "haru.rebound.plan.v3";
const logKey = "haru.rebound.status.v3";
const amKey = "haru.rebound.am.v3";
const reviewsKey = "haru.rebound.reviews.v3";
export function plan() {
  try {
    return JSON.parse(localStorage.getItem(planKey) || "null");
  } catch {
    return null;
  }
}
export function lastStatus() {
  try {
    return localStorage.getItem(logKey) || "";
  } catch {
    return "";
  }
}
function note(text) {
  localStorage.setItem(
    logKey,
    new Date().toLocaleString("ko-KR", { timeZone: "Asia/Seoul" }) +
      " · " +
      text,
  );
  window.dispatchEvent(new Event("rb-status"));
}
export function schedule(value) {
  if (value) localStorage.setItem(planKey, JSON.stringify(value));
  else localStorage.removeItem(planKey);
  note(value ? "예약을 켰습니다." : "예약을 껐습니다.");
}
export async function mail(action, data = {}) {
  const desktop = await readDesktopPortInfo();
  if (!desktop?.instanceId)
    throw Error("메일은 Windows Agent Trader 실행본에서만 연결됩니다.");
  if (![8000, 8001, 8002].includes(desktop.port))
    throw Error("Agent Trader 연결 포트를 확인하세요.");
  const base = "http://127.0.0.1:" + desktop.port;
  const opts = {
    cache: "no-store",
    redirect: "error",
    credentials: "omit",
    referrerPolicy: "no-referrer",
  };
  let res;
  try {
    const h = await fetch(base + "/health", {
      ...opts,
      signal: AbortSignal.timeout(6000),
    });
    const health = h.ok ? await h.json() : null;
    if (
      health?.instance_id !== desktop.instanceId ||
      !judgeBackendIdentity(health, { expectedInstanceId: desktop.instanceId })
        .ok
    ) {
      throw Error("identity");
    }
  } catch {
    throw Error(
      "실행 중인 모의투자 서버를 확인할 수 없습니다. 앱을 안전 종료한 뒤 다시 실행하세요.",
    );
  }
  try {
    res = await fetch(base + "/api/rebound/mail/" + action, {
      ...opts,
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Rebound-Instance": desktop.instanceId,
      },
      signal: AbortSignal.timeout(55000),
      body: JSON.stringify(data),
    });
  } catch {
    throw Error(
      "메일 요청의 응답을 받지 못했습니다. 중복 발송 전에 전체메일을 확인하세요.",
    );
  }
  const result = await res.json().catch(() => null);
  if (res.status === 404)
    throw Error(
      "이전 버전 서버입니다. Agent Trader를 트레이에서 안전 종료하고 업데이트된 앱을 실행하세요.",
    );
  if (!res.ok || !result)
    throw Error(
      typeof result?.detail === "string"
        ? result.detail
        : "메일 연결을 확인하세요.",
    );
  return result;
}
export function reliable(p) {
  return (
    p?.ready && !p.stale && !p.error && !p.loading && Array.isArray(p.positions)
  );
}
export function owned(p) {
  return new Set(
    (p?.positions || [])
      .filter((x) => x.qty > 0)
      .map((x) => String(x.code).replace(/^A/, "").padStart(6, "0")),
  );
}
export function filters(cfg, p) {
  if (cfg.skip && !reliable(p)) throw Error("보유 내역 확인 대기");
  return {
    guard: true,
    max: cfg.max,
    minimum: cfg.minimum,
    exclude: cfg.skip
      ? [...new Set([...cfg.exclude, ...owned(p)])]
      : cfg.exclude,
  };
}
let running = false,
  attempted = "",
  lastTry = 0;
export async function tick(portfolio) {
  const job = due(new Date()),
    saved = plan();
  if (
    !job ||
    !saved ||
    running ||
    attempted === job.id ||
    Date.now() - lastTry < 180000
  )
    return;
  running = true;
  try {
    if (localStorage.getItem("rb-last-job") === job.id) {
      attempted = job.id;
      return;
    }
    if (
      job.mode === "아침 재점검" &&
      !historyBefore(job.day).at(-1)?.picks.length
    ) {
      attempted = job.id;
      note("이전 마감 후보가 없어 아침 발송을 건너뜁니다.");
      return;
    }
    lastTry = Date.now();
    const r = await collect(filters(saved, portfolio), job);
    if (
      !r ||
      due(new Date())?.id !== job.id ||
      JSON.stringify(saved) !== JSON.stringify(plan())
    )
      return;
    // Once submitted, ambiguous SMTP failures require a manual check, not an automatic duplicate.
    localStorage.setItem("rb-last-job", job.id);
    attempted = job.id;
    await mail("send", report(r));
    note(job.mode + " 발송 요청 완료 · 통과 " + r.picks.length + "개");
  } catch (e) {
    try {
      note(job.mode + " · " + (e.message || "발송 확인 필요"));
    } catch {
      return;
    }
  } finally {
    running = false;
  }
}
const key = "haru.rebound.close.v2";
function historyBefore(day) {
  try {
    const data = JSON.parse(localStorage.getItem(key) || "[]");
    return data
      .filter(
        (x) =>
          /^\d{8}$/.test(x.day) &&
          x.day < day &&
          Array.isArray(x.picks) &&
          x.picks.every((p) => /^\d{6}$/.test(p.code)),
      )
      .slice(-3);
  } catch {
    return [];
  }
}
async function load(kind, codes) {
  if (!codes.length) return {};
  return backendFetch("/api/rebound/data", {
    method: "POST",
    body: JSON.stringify({ kind, codes }),
    signal: AbortSignal.timeout(65000),
  });
}
export async function collect(cfg, job) {
  const snapshot = await backendFetch("/api/rebound/market", {
    cache: "no-store",
    signal: AbortSignal.timeout(18000),
  });
  let raw = {},
    quality;
  const api = rules(cfg, {
    quotes_: () => snapshot.stocks,
    charts_: (codes) =>
      Object.fromEntries(codes.map((c) => [c, api.bars_(raw[c])])),
    financials_: () => quality,
    disclosures_: () => ({
      flags: {},
      note: "반등 관련 악재 자동 확인 꺼짐 · 기업 공시와 뉴스를 직접 확인하세요.",
    }),
  });
  const k = api.kst_(new Date(snapshot.at)),
    m = api.market_(k);
  if (!m)
    throw Error("오늘 시세가 없습니다. 휴장 또는 자료 지연을 확인하세요.");
  const prior = historyBefore(k.day),
    last = prior.at(-1);
  const morning =
    morningWindow(k) &&
    last?.picks.length > 0 &&
    last.day >= api.back_(k.day, 10);
  if (job && job.day !== k.day)
    throw Error("조회 일자와 예약 일자가 달라 발송을 보류했습니다.");
  if (job?.mode === "아침 재점검" && !morning)
    throw Error("재점검할 직전 거래일 마감 자료가 없습니다.");
  if (job?.mode === "마감 후" && m.early) {
    const open = m.ready.filter((x) => x.marketStatus === "OPEN").length;
    throw Error(
      "미발송 · 마감 미확정 " +
        open +
        "종목 · 21시 전까지 재확인 후 종료합니다. 이후에는 ‘지금 조회’ 후 ‘현재 결과 보내기’를 누르세요.",
    );
  }
  const codes = morning
    ? last.picks.map((x) => x.code)
    : Array.from(
        new Set([
          ...m.ready.map((x) => x.itemCode),
          ...prior.flatMap((x) => x.picks.map((p) => p.code)),
        ]),
      );
  raw = await load("charts", codes);
  let result;
  if (morning) {
    result = api.morning_(k, m, last);
    if (!result)
      throw Error(
        "직전 거래일의 마감 기록이 없습니다. 이전 후보는 재사용하지 않습니다.",
      );
  } else {
    quality = await load("quality", api.scan_(k, m, prior));
    result = api.scan_(k, m, prior);
  }
  let warning = "";
  try {
    const am = JSON.parse(localStorage.getItem(amKey) || "null");
    if (morning && am?.day !== k.day) {
      localStorage.setItem(
        amKey,
        JSON.stringify({
          day: k.day,
          rows: result.checks.map((x) => ({
            code: x.code,
            observed: x.observed,
            pass: !x.reason,
          })),
        }),
      );
    }
    if (!m.early) {
      const next = review(
        k,
        m,
        am,
        JSON.parse(localStorage.getItem(reviewsKey) || "[]"),
      );
      localStorage.setItem(reviewsKey, JSON.stringify(next.history));
      result.review = next.text;
    }
  } catch {
    warning = "아침 점검 기록을 저장하지 못했습니다.";
  }
  if (!m.early && !morning) {
    const picks = result.picks.map(({ code, name, group, c, score }) => ({
      code,
      name,
      group,
      c,
      score,
    }));
    try {
      localStorage.setItem(
        key,
        JSON.stringify([...prior, { day: k.day, picks }].slice(-3)),
      );
    } catch {
      warning = "이 기기에 마감 이력을 저장하지 못했습니다.";
    }
  }
  return {
    ...result,
    day: k.day,
    warning,
    when: api.fmt(k.day) + " " + k.hm + " KST",
    mode: morning ? "아침 재점검" : m.early ? "장중 잠정" : "마감 후",
    m,
  };
}

export const previous = (day) => historyBefore(day).at(-1);
