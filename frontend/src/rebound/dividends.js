import { rules } from "./rules";
const { kst_, back_ } = rules({}, {});
const key = "haru.dividend.v5.";
export const enabled = () => localStorage.getItem(key + "off") !== "1";
export const status = () => localStorage.getItem(key + "status") || "";
function note(message) {
  localStorage.setItem(
    key + "status",
    new Date().toLocaleString("ko-KR", { timeZone: "Asia/Seoul" }) +
      " · " +
      message,
  );
  window.dispatchEvent(new Event("rb-dividend"));
}
export function toggle(on) {
  localStorage.setItem(key + "off", on ? "0" : "1");
  note(
    on ? "네이버 자동 발송 예약 시 배당 일정 포함" : "배당 일정 자동 발송 끔",
  );
}
export function dividendReport(data, prior) {
  const last = prior && prior.day >= back_(data.day, 10) ? prior : null;
  const overlap = new Set(last?.picks.map((x) => x.code));
  const rows = [...data.rows].sort(
    (a, b) => Number(overlap.has(b.code)) - Number(overlap.has(a.code)),
  );
  const lines = [
    data.day + " · 배당 매수 마감 10~1거래일 전 · " + rows.length + "건",
    "보통주 현금배당 · 날짜는 T+2 추정 · 주문 전 증권사 권리일정과 정정 공시를 확인하세요.",
    "반등 중복 → 관찰 목록 75종목 → 기타 순으로 각 그룹 내 마감이 가까운 순입니다.",
    "이번 주당 배당금만큼 주가가 떨어지면 세전 배당 효과가 사라집니다. 세금과 거래 비용은 별도입니다.",
    "중간배당은 반기 여부를 원문에서 확인하세요. 주총 승인 등으로 변경될 수 있습니다.",
    "자료 · PlainRatio 배당 달력 및 DART. 미공시·수집 지연·정정 누락 가능.",
    data.partial ? "주의 · 일부 자료가 누락됐습니다." : "",
    data.conflicts ? "공시 불일치 " + data.conflicts + "건 제외" : "",
    !rows.length ? "현재 조회된 해당 일정이 없습니다." : "",
  ].filter(Boolean);
  const cards = rows.map((x) =>
    [
      "D-" +
        x.days +
        "  " +
        x.name +
        " (" +
        x.code +
        ") · " +
        (x.term || "구분 미확인") +
        (overlap.has(x.code)
          ? " · " + last.day + " 반등 후보와 중복"
          : x.tracked
            ? " · 관찰 목록"
            : ""),
      "매수 마감 " + x.buy + " · 배당락 " + x.ex + " · 기준일 " + x.record,
      (x.differential
        ? "차등배당 · 적용 금액 확인 필요"
        : x.term
          ? "이번 1주당 " + x.cash.toLocaleString("ko-KR") + "원 (세전)"
          : "원문 대조 전 · 금액 확인 필요") +
        " · 지급 예정 " +
        (x.payment || "미확인"),
      "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + x.filing,
    ].join("\n"),
  );
  if (cards.length > 30)
    lines.push(
      "메일은 앞 30건만 표시합니다. 앱의 ‘배당 일정 조회’에서 전체를 확인하세요.",
    );
  return {
    day: data.day,
    mode: "배당 일정",
    text: [lines.join("\n"), ...cards.slice(0, 30)].join("\n\n"),
  };
}
let active = false,
  retry = 0;
function due(k) {
  return (
    k.week > 0 &&
    k.week < 6 &&
    k.min >= 510 &&
    k.min < 1260 &&
    enabled() &&
    localStorage.getItem(key + "done") !== k.day
  );
}
export async function dividendTick(plan, mail, previous) {
  const now = kst_(new Date());
  if (active || Date.now() < retry || !plan() || !due(now)) return;
  active = true;
  let submitted = false;
  try {
    const data = await mail("dividends");
    const moment = kst_(new Date());
    if (
      !plan() ||
      !due(moment) ||
      data.day !== now.day ||
      moment.day !== now.day
    )
      return;
    if (!data.trading) {
      localStorage.setItem(key + "done", now.day);
      note("휴장일 · 배당 발송 쉬는 날");
      return;
    }
    if (!data.rows.length) {
      retry = Date.now() + (data.partial ? 900000 : 10800000);
      note(
        (data.partial ? "일부 자료 누락 · " : "") +
          "해당 일정 없음 · 미발송" +
          (data.conflicts
            ? " · 공시 불일치 제외 " + data.conflicts + "건"
            : ""),
      );
      return;
    }
    const payload = dividendReport(data, previous(now.day));
    localStorage.setItem(key + "done", now.day);
    submitted = true;
    await mail("send", payload);
    note(
      "네이버 접수 · 배당 일정 " +
        Math.min(data.rows.length, 30) +
        "건" +
        (data.partial ? " · 일부 자료 누락" : ""),
    );
  } catch (e) {
    if (submitted && e.message === "다른 메일 작업이 진행 중입니다.") {
      localStorage.removeItem(key + "done");
      submitted = false;
    }
    retry = Date.now() + 900000;
    note(
      (submitted
        ? "수신함 확인 필요 · 자동 재전송 중지"
        : "조회 지연 · 시간 내 재시도") +
        " · " +
        e.message,
    );
  } finally {
    active = false;
  }
}
