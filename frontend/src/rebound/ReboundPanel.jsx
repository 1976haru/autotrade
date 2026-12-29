import { useState, useEffect } from "react";
import {
  mail,
  collect,
  plan,
  schedule,
  lastStatus,
  reliable as hasPositions,
  owned,
} from "./integration";
import { report } from "./report";
import "./rebound.css";
const percent = (n) => (n > 0 ? "+" : "") + n.toFixed(2) + "%";
const money = (n) => n.toLocaleString("ko-KR") + "원";
export function ReboundPanel({ portfolio, inline = false }) {
  const [minimum, setMin] = useState(() => plan()?.minimum ?? 55),
    [max, setMax] = useState(() => plan()?.max ?? 7);
  const [exclude, setExclude] = useState(
      () => plan()?.exclude.join(", ") || "",
    ),
    [skip, setSkip] = useState(() => plan()?.skip ?? false);
  const [result, setResult] = useState(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const manual = [...new Set(exclude.split(/[,\s]+/).filter(Boolean))];
  const valid = manual.length <= 40 && manual.every((c) => /^\d{6}$/.test(c));
  const reliable = hasPositions(portfolio),
    held = owned(portfolio);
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
    <details className="rb-panel" open={inline}>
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
          {result.review && <p>{result.review}</p>}
          <p>{result.note}</p>
        </div>
      )}
      <p>
        비공식 네이버 시세 · 업종별 최대 2개 · 점수는 조건 일치도입니다. 이
        기기의 마감 조회 이력 3회로 다음 거래일 09:10~10:30에 재점검합니다.
        점검할 기록이 없으면 장중 잠정치를 표시합니다.
      </p>
      <MailSetup
        cfg={{ minimum, max, skip, exclude: manual }}
        valid={valid}
        result={result}
        busy={busy}
      />
    </details>
  );
}

function MailSetup({ cfg, valid, result, busy }) {
  const [address, setAddress] = useState("");
  const [state, setState] = useState(null);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState("");
  const [stored, setStored] = useState(plan);
  const [last, setLast] = useState(lastStatus);
  const changed = stored && JSON.stringify(stored) !== JSON.stringify(cfg);
  useEffect(() => {
    const refresh = () => {
      setLast(lastStatus());
      setStored(plan());
    };
    window.addEventListener("rb-status", refresh);
    return () => window.removeEventListener("rb-status", refresh);
  }, []);
  async function act(name) {
    setPending(true);
    setMessage("");
    try {
      if (name === "start" || name === "stop") {
        schedule(name === "start" ? cfg : null);
        return;
      }
      if (name === "disconnect" || name === "connect") schedule(null);
      if (name === "connect")
        setMessage(
          "Windows 입력창에 네이버 애플리케이션 비밀번호를 입력하세요.",
        );
      const data = await mail(
        name,
        name === "connect"
          ? { address: address.trim() }
          : name === "send"
            ? report(result)
            : {},
      );
      if (name === "send")
        setMessage("본인 네이버 메일로 발송 요청을 완료했습니다.");
      else {
        setState(data);
        setAddress("");
        setMessage(
          name === "connect"
            ? "테스트 발송 성공 · 받은메일함을 확인하세요."
            : name === "disconnect"
              ? "이 PC의 메일 연결을 해제했습니다."
              : "",
        );
      }
    } catch (e) {
      setMessage(e.message || "메일 연결 확인 필요");
    } finally {
      setPending(false);
    }
  }
  return (
    <details
      className="rb-setup"
      onToggle={(e) => {
        if (e.currentTarget.open && !state && !pending) act("status");
      }}
    >
      <summary>
        네이버 메일 · {stored ? "자동 발송 켜짐" : "자동 발송 꺼짐"}
      </summary>
      <p>
        PC와 Agent Trader가 실행 중일 때 한국 시간 16:40에 마감 후보, 다음
        거래일 09:10에 재점검 결과를 보냅니다. 절전 중에는 발송되지 않습니다.
      </p>
      {state?.connected ? (
        <>
          <strong>{state.mask} 연결됨</strong>
          <button
            type="button"
            disabled={busy || pending || !result}
            onClick={() => act("send")}
          >
            현재 결과 보내기
          </button>
          <button
            type="button"
            disabled={!valid || pending || (stored && !changed)}
            onClick={() => act("start")}
          >
            {stored ? "현재 조건으로 예약 변경" : "자동 발송 켜기"}
          </button>
          <button
            type="button"
            disabled={!stored || pending}
            onClick={() => act("stop")}
          >
            예약 중지
          </button>
          <button
            type="button"
            disabled={pending}
            onClick={() => act("disconnect")}
          >
            연결 해제
          </button>
          {stored && (
            <p>
              예약 조건 · {stored.minimum}점 이상 · 최대 {stored.max}개 · 제외{" "}
              {stored.exclude.length}개 · 보유 종목{" "}
              {stored.skip ? "제외" : "포함"}
              {changed ? " · 현재 변경사항 미반영" : ""}
            </p>
          )}
        </>
      ) : (
        <>
          <p>
            네이버에서 2단계 인증과 IMAP/SMTP를 켜고 앱 비밀번호를 발급하세요.
            연결하면 본인에게 테스트 메일을 보내고 Windows 자격 증명 관리자에
            저장합니다. 로그인 비밀번호는 입력하지 마세요.
          </p>
          <input
            aria-label="본인 네이버 주소"
            placeholder="아이디@naver.com"
            autoComplete="off"
            value={address}
            onChange={(e) => setAddress(e.target.value)}
          />
          <button
            type="button"
            disabled={
              pending || !/^[-a-z0-9._]{2,40}@naver\.com$/i.test(address.trim())
            }
            onClick={() => act("connect")}
          >
            연결 및 테스트 발송
          </button>
          {stored && (
            <button
              type="button"
              disabled={pending}
              onClick={() => act("stop")}
            >
              예약 중지
            </button>
          )}
        </>
      )}
      <div role="status">{message}</div>
      <small>{last}</small>
    </details>
  );
}
