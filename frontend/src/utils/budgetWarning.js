/** PAPER 총 투자금 ↔ 동시진입 종목 수 정합성 경고 (advisory). */

export const COST_RESERVE_BPS = 100; // 백엔드 PAPER_COST_RESERVE_BPS 와 동일(1%)

/** 총 투자금으로 설정 종목 수를 다 못 채우면 경고 문구(백엔드 budget_position_warning 과 동일 공식). */
export function budgetPositionWarning({ total, perSymbol, positions, reserveBps = COST_RESERVE_BPS }) {
  const t = Number(total), p = Number(perSymbol), n = Number(positions);
  if (!(t > 0) || !(p > 0) || !(n > 0)) return null;
  const need = Math.ceil((n * p * (10_000 + reserveBps)) / 10_000);
  if (t >= need) return null;
  const can = Math.min(n, Math.floor((t * 10_000) / (p * (10_000 + reserveBps))));
  return `${n}종목을 모두 채우려면 총 투자금이 최소 ${need.toLocaleString("ko-KR")}원 필요해요`
    + `(현재 ${t.toLocaleString("ko-KR")}원 → 최대 ${can}종목).`;
}

