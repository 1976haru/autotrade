import { useState } from "react";
import { backendFetch } from "../services/backend/client";
import { rules } from "./rules";
import script from "./Rebound.gs?raw";
import shared from "./rules.js?raw";
import "./rebound.css";

const key = "haru.rebound.close.v2";
const percent = (n) => (n > 0 ? "+" : "") + n.toFixed(2) + "%";
const money = (n) => n.toLocaleString("ko-KR") + "원";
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
async function collect(cfg) {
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
      note: "PC에서는 공시를 직접 확인하세요. 메일은 별도로 공시 필터를 설정할 수 있습니다.",
    }),
  });
  const k = api.kst_(new Date(snapshot.at)),
    m = api.market_(k);
  if (!m)
    throw Error("오늘 시세가 없습니다. 휴장 또는 자료 지연을 확인하세요.");
  const prior = historyBefore(k.day),
    last = prior.at(-1);
  const morning =
    k.min >= 550 &&
    k.min <= 630 &&
    last?.picks.length > 0 &&
    last.day >= api.back_(k.day, 10);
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
    warning,
    when: api.fmt(k.day) + " " + k.hm + " KST",
    mode: morning ? "아침 재점검" : m.early ? "장중 잠정" : "마감 후",
    m,
  };
}

function MailSetup({ cfg, manual }) {
  const [to, setTo] = useState(""),
    [status, setStatus] = useState("");
  const valid = /^[a-zA-Z0-9._-]{2,40}@naver\.com$/i.test(to.trim());
  const scriptCfg = {
    ...cfg,
    exclude: manual,
    to: to.trim(),
    time: "16:40",
    morning: true,
    fee: 0.25,
  };
  const source = valid
    ? script.replace(
        /^const CFG = .*$/m,
        () => "const CFG = " + JSON.stringify(scriptCfg) + ";",
      ) +
      "\n" +
      shared.replace("export function rules", "function rules")
    : "";
  async function copy() {
    try {
      await navigator.clipboard.writeText(source);
      setStatus("복사했습니다. 개인용 Apps Script 프로젝트에 붙여넣으세요.");
    } catch {
      setStatus("아래 코드를 클릭한 뒤 Ctrl+A, Ctrl+C를 누르세요.");
    }
  }
  return (
    <details className="rb-setup">
      <summary>네이버 메일 예약 설정</summary>
      <p>
        거래일 16:40 마감 보고서 · 후보가 있으면 다음 거래일 09:10 재점검 · 한국
        시간 기준으로 발송이 지연될 수 있습니다.
      </p>
      <p>
        입력한 제외 코드만 메일에 적용합니다. 계좌와 보유 내역은 보내지
        않습니다. PC 조회 기록과 메일 기록은 별개입니다.
      </p>
      <label>
        본인 네이버 메일{" "}
        <input
          value={to}
          autoComplete="off"
          placeholder="아이디@naver.com"
          onChange={(e) => {
            setTo(e.target.value);
            setStatus("");
          }}
        />
      </label>
      <button type="button" disabled={!valid} onClick={copy}>
        설치 코드 복사
      </button>
      <div role="status">{status}</div>
      {valid && (
        <textarea
          aria-label="예약 코드"
          readOnly
          value={source}
          onFocus={(e) => e.target.select()}
        />
      )}
      <p>
        브라우저에서 script.google.com을 열고 개인 프로젝트에 붙여넣은 뒤
        저장하세요. testMail로 수신 확인 후 setup을 실행합니다. stop으로
        중지합니다. 코드에 수신 주소가 포함되므로 공개하지 마세요.
      </p>
    </details>
  );
}

export function ReboundPanel({ portfolio }) {
  const [minimum, setMin] = useState(55),
    [max, setMax] = useState(7);
  const [exclude, setExclude] = useState(""),
    [skip, setSkip] = useState(false);
  const [result, setResult] = useState(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const manual = [...new Set(exclude.split(/[,\s]+/).filter(Boolean))];
  const valid = manual.length <= 40 && manual.every((c) => /^\d{6}$/.test(c));
  const reliable =
    portfolio?.ready &&
    !portfolio.stale &&
    !portfolio.error &&
    !portfolio.loading &&
    Array.isArray(portfolio.positions);
  const held = new Set(
    (portfolio?.positions || [])
      .filter((p) => p.qty > 0)
      .map((p) => String(p.code).replace(/^A/, "").padStart(6, "0")),
  );
  const cfg = {
    guard: true,
    minimum,
    max,
    exclude: skip ? [...new Set([...manual, ...held])] : manual,
  };
  async function refresh() {
    setBusy(true);
    setResult(null);
    setError("");
    try {
      setResult(await collect(cfg));
    } catch (e) {
      setError(
        e.status === 404
          ? "반등 기능이 포함된 백엔드를 먼저 실행하세요."
          : e.name === "TimeoutError"
            ? "시간이 초과되었습니다. 잠시 후 다시 확인하세요."
            : e instanceof TypeError
              ? "로컬 서버 연결 및 시세 형식을 확인하세요."
              : e.message,
      );
    } finally {
      setBusy(false);
    }
  }
  const list = result?.checks || result?.picks || [];
  return (
    <details className="rb-panel">
      <summary>
        반등 후보 <span>코스피 대형주 · 관찰 전용</span>
      </summary>
      <fieldset
        disabled={busy}
        onChange={() => {
          setResult(null);
          setError("");
        }}
      >
        <label>
          최소 점수{" "}
          <select value={minimum} onChange={(e) => setMin(+e.target.value)}>
            {[55, 60, 65, 70, 75, 80, 85, 90].map((n) => (
              <option key={n}>{n}</option>
            ))}
          </select>
        </label>
        <label>
          최대 종목{" "}
          <select value={max} onChange={(e) => setMax(+e.target.value)}>
            {[5, 6, 7, 8, 9, 10].map((n) => (
              <option key={n}>{n}</option>
            ))}
          </select>
        </label>
        <label>
          제외 코드{" "}
          <input
            value={exclude}
            placeholder="005930, 000660"
            onChange={(e) => setExclude(e.target.value)}
          />
        </label>
        <label>
          <input
            type="checkbox"
            checked={skip}
            onChange={(e) => setSkip(e.target.checked)}
          />{" "}
          보유 종목 제외
        </label>
        <button
          type="button"
          onClick={refresh}
          disabled={!valid || (skip && !reliable)}
        >
          {busy ? "시세 대조 중…" : "지금 조회"}
        </button>
      </fieldset>
      {!valid && <p>6자리 종목코드를 최대 40개까지 입력하세요.</p>}
      {skip && !reliable && (
        <p>보유 내역이 최신인지 확인할 수 없습니다. 잔고 갱신 후 조회하세요.</p>
      )}
      <div role="status">{error}</div>
      {result && (
        <div>
          <h3>
            {result.mode} ·{" "}
            {result.m.blocked
              ? "시장 약세로 보류"
              : result.picks.length + "종목 통과"}
          </h3>
          <p>
            {result.when} 평균 {percent(result.m.mean)} 하락 {result.m.down}/
            {result.m.ready.length}개<br />
            {result.info} {result.warning}
          </p>
          <div className="rb-grid">
            {list.map((x) => (
              <article key={x.code}>
                <strong>
                  {x.name} {x.score}점
                </strong>{" "}
                <span>
                  {x.code} · {x.group}
                  {reliable && held.has(x.code) ? " · 보유 중" : ""}
                </span>
                {result.checks ? (
                  <p>
                    {x.reason ? "보류 · " + x.reason : "재확인 통과"}
                    <br />
                    {x.detail}
                  </p>
                ) : (
                  <>
                    <p>
                      {x.repeat ? "직전 기록에도 포함" : "직전 기록에 없음"} ·{" "}
                      {money(x.c)} 저가 {money(x.l)}
                      <br />
                      당일 {percent(x.d1)} 3일 {percent(x.d3)} 5일{" "}
                      {percent(x.d5)}
                      <br />
                      저점 회복 {percent(x.up)} 대상 평균 대비{" "}
                      {percent(x.relative)}p
                    </p>
                    <details>
                      <summary>점수 근거 보기</summary>RSI {x.rsi.toFixed(1)}
                       20일선 대비 {percent(x.dist)} 거래량 {x.vm.toFixed(2)}
                      배<br />
                      {[
                        "가격 위치",
                        "저점 회복",
                        "RSI",
                        "이격",
                        "거래량",
                        "60일선",
                        "가격 방어",
                      ]
                        .map((l, i) => l + " " + x.points[i])
                        .join(" · ")}
                    </details>
                  </>
                )}
              </article>
            ))}
          </div>
          {result.follow?.length > 0 && (
            <p>
              다음 거래일 시가 기준 변화 · 비용 제외
              <br />
              {result.follow.join(" / ")}
            </p>
          )}
          <p>{result.note}</p>
        </div>
      )}
      <p>
        비공식 네이버 시세 · 업종별 최대 2개 · 점수는 조건 일치도입니다. 이
        기기의 마감 조회 이력 3회로 다음 거래일 09:10~10:30에 재점검합니다.
        점검할 기록이 없으면 장중 잠정치를 표시합니다.
      </p>
      {valid && <MailSetup cfg={cfg} manual={manual} />}
    </details>
  );
}
