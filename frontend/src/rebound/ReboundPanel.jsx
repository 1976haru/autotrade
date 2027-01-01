import { useState, useEffect, useRef } from "react";
import {
  mail,
  previous,
  collect,
  plan,
  schedule,
  lastStatus,
  reliable as hasPositions,
  owned,
} from "./integration";
import { status, enabled, toggle, dividendReport } from "./dividends";
import { report, decision, explanation, nextCheck } from "./report";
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
                    {decision(x, true)}
                    <br />
                    {x.detail}
                  </p>
                ) : (
                  <>
                    <strong>{decision(x, false)}</strong>
                    {result.mode === "마감 후" && (
                      <p className="rb-check">{nextCheck(x)}</p>
                    )}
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
                      <summary>점수 근거 보기</summary>
                      {explanation(x).map((line) => (
                        <div key={line}>{line}</div>
                      ))}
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
        기기의 마감 조회 이력 3회로 다음 거래일 아침에 재점검합니다. 점검할
        기록이 없으면 장중 잠정치를 표시합니다.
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
  const [editing, setEditing] = useState(false);
  const password = useRef(null);
  const [state, setState] = useState(null);
  const [pending, setPending] = useState("");
  const lock = useRef(false);
  const [message, setMessage] = useState("");
  const [problem, setProblem] = useState(false);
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
    if (lock.current) return;
    lock.current = true;
    setPending(name);
    setProblem(false);
    setMessage("");
    try {
      if (name === "start" || name === "stop") {
        schedule(name === "start" ? cfg : null);
        setMessage(
          name === "start"
            ? "자동 발송 조건을 저장했습니다."
            : "예약을 중지했습니다.",
        );
        return;
      }
      let payload = {};
      if (name === "connect-inline") {
        if (!editing && !/^[-a-z0-9._]{2,40}@naver\.com$/i.test(address.trim()))
          throw Error("본인 네이버 주소를 입력하세요.");
        if (!password.current?.value.trim())
          throw Error("앱 비밀번호를 입력하세요.");
        payload = {
          address: editing ? undefined : address.trim(),
          replacePassword: editing,
          appPassword: password.current.value,
        };
        password.current.value = "";
      } else if (name === "send") {
        payload = report(result);
      }
      const data = await mail(name, payload);
      if (name === "status" && data.version !== 3)
        throw Error(
          "이전 버전 서버입니다. 트레이에서 Agent Trader를 안전 종료한 뒤 다시 실행하세요.",
        );
      if (name === "receipt") {
        setMessage(
          data.found
            ? "받은메일함 도착 확인 · " + data.code
            : "아직 받은메일함에서 찾지 못했습니다. 1분 뒤 다시 확인하거나 전체메일과 스팸함에서 " +
                data.code +
                "를 검색하세요.",
        );
      } else if (name === "send") {
        setMessage(
          "네이버 서버가 보고서를 접수했습니다. 전체메일에서 Agent Trader를 검색하세요.",
        );
      } else {
        setState(data);
        if (data.readError) {
          setProblem(true);
          setMessage(data.readError);
        }
        if (name === "connect-inline" || name === "test") {
          setAddress("");
          setEditing(false);
          setMessage(
            name === "connect-inline"
              ? "네이버 서버가 테스트 메일을 접수했습니다. Windows에서 앱 비밀번호 저장을 확인했습니다."
              : "네이버 서버가 테스트 메일을 접수했습니다. 아래 ‘받은메일함 도착 확인’을 눌러 주세요.",
          );
        } else if (name === "disconnect") {
          setEditing(false);
          schedule(null);
          setMessage("이 PC에서 연결과 예약을 해제했습니다.");
        }
      }
    } catch (e) {
      setProblem(true);
      setMessage(e.message || "메일 연결을 확인하세요.");
    } finally {
      lock.current = false;
      setPending("");
    }
  }
  const active = !!pending;
  return (
    <details
      className="rb-setup"
      onToggle={(e) => {
        if (!e.currentTarget.open) {
          if (password.current) password.current.value = "";
          setEditing(false);
          return;
        }
        if (!state && !active) act("status");
      }}
    >
      <summary>
        네이버 메일 · {stored ? "자동 발송 켜짐" : "자동 발송 꺼짐"}
      </summary>
      <small>메일 설정 v5</small>
      {state?.readError ? (
        <div>
          <p>
            초기화하면 이 앱에 저장된 네이버 메일 연결과 발송 예약만 삭제됩니다.
          </p>
          <button
            type="button"
            disabled={active}
            onClick={() => act("disconnect")}
          >
            저장된 메일 연결 초기화
          </button>
        </div>
      ) : state?.connected && !editing ? (
        <div className="rb-line">
          <strong>{state.mask} 연결됨 · 저장 확인</strong>
          <button type="button" disabled={active} onClick={() => act("test")}>
            테스트 다시 보내기
          </button>
          <button
            type="button"
            disabled={active}
            onClick={() => {
              setMessage("");
              setEditing(true);
            }}
          >
            앱 비밀번호 변경
          </button>
          <button
            type="button"
            disabled={active || busy || !result}
            onClick={() => act("send")}
          >
            현재 결과 보내기
          </button>
          <button
            className="rb-outline"
            type="button"
            disabled={active}
            onClick={() => act("disconnect")}
          >
            연결 해제
          </button>
        </div>
      ) : (
        <>
          {editing ? (
            <p>
              {state.mask}에 새 앱 비밀번호로 테스트 메일을 보냅니다. 네이버가
              접수하면 저장된 비밀번호를 교체합니다.
            </p>
          ) : (
            <p>
              네이버 2단계 인증과 IMAP/SMTP 사용을 켜세요. 이 화면에 네이버에서
              발급받은 앱 비밀번호만 입력하세요. 로그인 비밀번호는 사용하지
              마세요.
            </p>
          )}
          <div className="rb-line">
            {!editing && (
              <label>
                본인 네이버 주소
                <input
                  aria-label="본인 네이버 주소"
                  type="email"
                  disabled={active}
                  placeholder="아이디@naver.com"
                  value={address}
                  onChange={(e) => setAddress(e.target.value)}
                  autoComplete="off"
                />
              </label>
            )}
            <label>
              앱 비밀번호
              <input
                ref={password}
                type="password"
                aria-label="앱 비밀번호"
                disabled={active}
                autoComplete="new-password"
                placeholder="네이버 앱 비밀번호 입력"
                maxLength={128}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    act("connect-inline");
                  }
                }}
              />
            </label>
            <button
              type="button"
              disabled={active}
              onClick={() => act("connect-inline")}
            >
              {editing ? "변경 및 테스트 발송" : "연결 및 테스트 발송"}
            </button>
            {editing && (
              <button
                type="button"
                className="rb-outline"
                disabled={active}
                onClick={() => {
                  password.current.value = "";
                  setMessage("");
                  setEditing(false);
                }}
              >
                취소
              </button>
            )}
          </div>
          <small>
            본인 주소로 한 통을 보내고 접수되면 Windows 자격 증명 관리자에
            저장합니다.
          </small>
        </>
      )}
      <div
        role="status"
        aria-live="polite"
        className={problem ? "rb-bad" : "rb-feedback"}
      >
        {active
          ? pending === "status"
            ? "저장된 연결 확인 중…"
            : pending === "receipt"
              ? "받은메일함 확인 중…"
              : pending === "disconnect"
                ? "연결 해제 중…"
                : "네이버 연결 및 발송 처리 중…"
          : message}
      </div>
      {state?.code && !editing && (
        <div className="rb-receipt">
          <b>최근 테스트 · {state.code}</b>
          <button
            type="button"
            disabled={active}
            onClick={() => act("receipt")}
          >
            받은메일함 도착 확인
          </button>
          <div>
            버튼을 누를 때만 받은메일함에서 이 테스트의 메시지 ID를 검색합니다.
            메일 본문은 읽지 않습니다.
          </div>
        </div>
      )}
      {state?.connected && !editing && (
        <button
          type="button"
          disabled={active || !valid || !!(stored && !changed)}
          onClick={() => act("start")}
        >
          {stored ? "현재 조건으로 예약 변경" : "자동 발송 켜기"}
        </button>
      )}
      {stored && (
        <button
          type="button"
          className="rb-outline"
          disabled={active}
          onClick={() => act("stop")}
        >
          예약 중지
        </button>
      )}
      {stored && (
        <p>
          예약 조건 · {stored.minimum}점 이상 · 최대 {stored.max}개 · 제외{" "}
          {stored.exclude.length}개 · 보유 종목 {stored.skip ? "제외" : "포함"}
          {changed ? " · 변경사항 미반영" : ""}
        </p>
      )}
      <p>
        16:40부터 마감 시세를 확인하고 확정되면 한 번 발송합니다. 지연되면 21시
        전까지 재확인합니다. 다음 거래일 재점검은 09:10부터 시작합니다 (2027년
        1월 4일은 10:10부터). PC와 앱이 켜져 있어야 하며 절전 중에는 발송되지
        않습니다.
      </p>
      {last && <small>이전 예약 기록 · {last}</small>}
      <DividendSetup
        stored={stored}
        connected={state?.connected && !editing}
        active={active}
      />
    </details>
  );
}

function DividendSetup({ stored, connected, active }) {
  const [on, setOn] = useState(enabled);
  const [log, setLog] = useState(status);
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  useEffect(() => {
    const refresh = () => {
      setLog(status());
      setOn(enabled());
    };
    window.addEventListener("rb-dividend", refresh);
    return () => window.removeEventListener("rb-dividend", refresh);
  }, []);
  async function load(send) {
    setBusy(true);
    setMessage("");
    setData(null);
    try {
      const result = await mail("dividends");
      const payload = dividendReport(result, previous(result.day));
      setData({ result, payload });
      if (send) {
        await mail("send", payload);
        setMessage("네이버가 배당 일정 메일을 접수했습니다.");
      }
    } catch (e) {
      setMessage(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="rb-receipt">
      <strong>
        배당 일정 · {stored && on ? "자동 발송 켜짐" : "자동 발송 꺼짐"}
      </strong>
      <p>
        <label>
          <input
            type="checkbox"
            checked={on}
            onChange={(e) => toggle(e.target.checked)}
          />{" "}
          네이버 자동 발송에 배당 일정 포함
        </label>
      </p>
      <p>
        매수 마감 10~1거래일 전 · 거래일 08:30부터 21시 전까지 일정이 있으면
        하루 한 통 보냅니다. 반등 점수·보유·제외 조건과 별도로 국내 보통주
        현금배당 공시를 확인합니다.
      </p>
      <p>
        공시 달력에 없는 일정은 빠질 수 있습니다. 매수 마감과 배당락일은
        2027년까지의 휴장일을 반영한 추정치입니다.
      </p>
      <button
        type="button"
        disabled={busy || active}
        onClick={() => load(false)}
      >
        {busy ? "공시 확인 중…" : "배당 일정 조회"}
      </button>
      {connected && (
        <button
          type="button"
          className="rb-outline"
          disabled={busy || active}
          onClick={() => load(true)}
        >
          배당 메일 지금 보내기
        </button>
      )}
      <div role="status">{message}</div>
      {log && <small>배당 예약 기록 · {log}</small>}
      {data && (
        <div className="rb-dividend-list">
          <p>
            {data.result.rows.length}건 조회 ·{" "}
            {data.result.partial ? "일부 자료 누락" : "수집 완료"} · 공시 불일치{" "}
            {data.result.conflicts}건 제외
          </p>
          {data.result.rows.map((x) => (
            <article key={x.code + x.record}>
              <strong>
                D-{x.days} {x.name} · {x.term || "구분 미확인"}
              </strong>
              <div>
                매수 마감 {x.buy} · 배당락 {x.ex} · 기준일 {x.record}
              </div>
              <div>
                {x.differential
                  ? "차등배당 · 적용액 확인 필요"
                  : x.term
                    ? "1주당 세전 " + money(x.cash)
                    : "원문 확인 필요"}{" "}
                · 지급 예정 {x.payment || "미확인"}
              </div>
              <small>
                공시 주소 · https://dart.fss.or.kr/dsaf001/main.do?rcpNo=
                {x.filing}
              </small>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
