"""관찰 후 진입(observe_then_enter) vs 기존(legacy) 진입 — 5분봉 replay 백테스트 (연구용).

- 신호: 실제 봇과 같은 Agent Council(`run_agent_council`, min_confidence_floor=0.6)을 5분봉마다 재생.
  legacy  = 09:05~14:30, Council BUY 즉시(종목코드 순).
  observe = 09:50~14:30, Council(갭 관찰 60분 포함) BUY → entry_filters G0/G1/G3/G4/G6 통과분만,
            rank_score 순. G2(수급)·G5(테마)는 과거 데이터가 없어 제외(off).
- 공통: 동시 보유 최대 10, 일일 매수 최대 10, 종목당 하루 1회, 5분봉 1개당 최대 10건(30초 틱×10 근사).
  청산 = Council exit_plan 손절/익절(없으면 2%/3.5%) 5분봉 stop-first, 15:15 강제청산.
  비용 = 왕복 0.33% 고정 차감. 진입가 = 신호 봉 종가(체결 지연·호가 미반영 → 낙관적).
- 출력: results/entry_mode_backtest/{result.json,summary.md}. 실주문·KIS 호출 0건.

사용:  python scripts/backtest_entry_mode.py [--data-dir data/market/robust_intraday_5m]
       [--relax]  (기준 미달 시 완화 시나리오 표 — 기본값은 바꾸지 않는다)
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import statistics
import sys
import time as _time
from datetime import datetime, time, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))

from app.agents.agent_council import CouncilAction, run_agent_council  # noqa: E402
from app.backtest.intrabar_execution import CostModel, simulate_intrabar_execution  # noqa: E402
from app.backtest.strategy_council_backtest import (  # noqa: E402
    _build_input, _group_by_day, load_ohlcv_from_csv)
from app.kis_paper.entry_config import EntryConfig  # noqa: E402
from app.kis_paper.entry_filters import (  # noqa: E402
    EntryCandidate, EntryContext, evaluate_entry, value_percentiles)

ROUND_TRIP_COST = 0.0033
MAX_POS, MAX_BUYS_DAY, MAX_BUYS_BAR = 10, 10, 10
SESSION_OPEN, SESSION_CLOSE = time(9, 0), time(15, 30)
LEGACY_START, BUY_END, EOD = time(9, 5), time(14, 30), time(15, 15)
NAMES = {  # 카탈로그에 없는 ETF 이름 (G6 판정용)
    "122630": "KODEX 레버리지", "114800": "KODEX 인버스", "252670": "KODEX 200선물인버스2X",
    "069500": "KODEX 200", "229200": "KODEX 코스닥150", "102110": "TIGER 200",
}
_ZERO_COST = CostModel(commission_bps=0.0, slippage_bps=0.0, tax_bps=0.0)   # 비용은 0.33% 고정 차감


def _name(sym: str) -> str:
    if sym in NAMES:
        return NAMES[sym]
    try:
        from app.kis_paper.entry_runtime import symbol_name
        return symbol_name(sym) or sym
    except Exception:  # noqa: BLE001
        return sym


def load(data_dir: Path) -> dict[str, dict[str, list]]:
    """{day: {sym: bars}}"""
    out: dict[str, dict[str, list]] = {}
    for p in sorted(data_dir.glob("*.csv")):
        sym = p.stem.split("_")[0]
        for day_bars in _group_by_day(load_ohlcv_from_csv(str(p), default_symbol=sym)):
            if len(day_bars) < 40:      # 반쪽짜리 날 제외
                continue
            out.setdefault(day_bars[0].timestamp.date().isoformat(), {})[sym] = day_bars
    return dict(sorted(out.items()))


def _council(mi, minutes: float | None):
    if minutes is not None:
        mi = dataclasses.replace(mi, minutes_since_open=minutes, gap_observe_minutes=60.0)
    return run_agent_council(mi, min_confidence_floor=0.6)


def precompute(days: dict[str, dict[str, list]]) -> dict:
    """종목·봉별 Council 결과(legacy / observe) + 진입 후보 재료."""
    prev_close: dict[str, float] = {}
    day_value_hist: dict[str, list[float]] = {}
    pre: dict[str, dict] = {}
    for day, by_sym in days.items():
        pre[day] = {}
        for sym, bars in by_sym.items():
            hist = day_value_hist.setdefault(sym, [])
            avg20 = statistics.fmean(hist[-20:]) if len(hist) >= 5 else None
            pc = prev_close.get(sym)
            cum_v = cum_tpv = cum_val = 0.0
            low = float("inf")
            rows = []
            for i, b in enumerate(bars):
                cum_v += b.volume
                cum_tpv += (b.high + b.low + b.close) / 3 * b.volume
                cum_val += b.close * b.volume
                low = min(low, b.low)
                t = b.timestamp.time()
                if not (LEGACY_START <= t < BUY_END):
                    continue
                mi = _build_input(bars, i, opening_range_bars=6, recent_closes_window=5, prev_close=pc)
                minutes = (b.timestamp - b.timestamp.replace(hour=9, minute=0, second=0)).total_seconds() / 60
                obs = _council(mi, minutes)
                gap_hold = any(getattr(v, "reason_code", "") == "GAP_OBSERVING" for v in obs.votes)
                leg = _council(mi, None) if gap_hold else obs
                if leg.final_action != CouncilAction.BUY and obs.final_action != CouncilAction.BUY:
                    continue
                rows.append({
                    "i": i, "ts": b.timestamp,
                    "legacy_buy": leg.final_action == CouncilAction.BUY,
                    "observe_buy": obs.final_action == CouncilAction.BUY,
                    "exit_plan": (obs if obs.final_action == CouncilAction.BUY else leg).exit_plan,
                    "cand": EntryCandidate(
                        symbol=sym, price=b.close, name=_name(sym), open_price=bars[0].open,
                        prev_close=pc, low=low, vwap=(cum_tpv / cum_v) if cum_v else None,
                        trading_value=cum_val, avg_daily_value_20d=avg20),
                })
            pre[day][sym] = {"bars": bars, "rows": {r["ts"]: r for r in rows},
                             "value_by_ts": _value_curve(bars)}
            prev_close[sym] = bars[-1].close
            hist.append(sum(b.close * b.volume for b in bars))
    return pre


def _value_curve(bars) -> dict:
    out, cum = {}, 0.0
    for b in bars:
        cum += b.close * b.volume
        out[b.timestamp] = cum
    return out


def _exit(entry, plan, ts, bars):
    sp = float((plan or {}).get("stop_loss_pct") or 2.0) / 100
    tp = float((plan or {}).get("take_profit_pct") or 3.5) / 100
    eod = ts.replace(hour=EOD.hour, minute=EOD.minute, second=0)
    res = simulate_intrabar_execution(
        side="BUY", entry_time=ts, entry_price=entry, stop_price=entry * (1 - sp),
        target_price=entry * (1 + tp), max_hold_minutes=400, bars_5m=bars, cost=_ZERO_COST,
        eod_time=eod)
    exit_ts = datetime.fromisoformat(res.exit_time) if isinstance(res.exit_time, str) else (res.exit_time or eod)
    return res.exit_price, str(res.exit_reason), exit_ts


def simulate(pre: dict, mode: str, cfg: EntryConfig | None = None) -> dict:
    trades, rejects = [], {}
    days_with_buy = 0
    for day, by_sym in pre.items():
        all_ts = sorted({ts for s in by_sym.values() for ts in s["rows"]})
        open_until: dict[str, datetime] = {}
        bought: set[str] = set()
        n_buys = 0
        for ts in all_ts:
            if mode == "observe" and ts.time() < datetime.strptime(cfg.entry_open_time, "%H:%M").time():
                continue
            open_until = {s: u for s, u in open_until.items() if u > ts}
            cands = []
            for sym, s in by_sym.items():
                r = s["rows"].get(ts)
                if r is None or sym in bought or sym in open_until:
                    continue
                if mode == "legacy" and r["legacy_buy"]:
                    cands.append((0.0, sym, r))
                elif mode == "observe" and r["observe_buy"]:
                    cands.append((None, sym, r))
            if not cands:
                continue
            if mode == "observe":
                vals = {sym: s["value_by_ts"].get(ts) for sym, s in by_sym.items()}
                ctx = EntryContext(now_kst=ts, session_open=SESSION_OPEN, session_close=SESSION_CLOSE,
                                   entry_open=datetime.strptime(cfg.entry_open_time, "%H:%M").time(),
                                   value_percentile=value_percentiles(vals),
                                   program_available="UNAVAILABLE", flow_status="UNAVAILABLE")
                kept = []
                for _x, sym, r in cands:
                    v = evaluate_entry(r["cand"], ctx, cfg)
                    if v.passed:
                        kept.append((-v.rank_score, sym, r))
                    else:
                        rejects[v.reason_code] = rejects.get(v.reason_code, 0) + 1
                cands = kept
            cands.sort(key=lambda x: (x[0], x[1]))
            for _k, sym, r in cands[:MAX_BUYS_BAR]:
                if len(open_until) >= MAX_POS or n_buys >= MAX_BUYS_DAY:
                    break
                bars = by_sym[sym]["bars"]
                entry = r["cand"].price
                px, reason, exit_ts = _exit(entry, r["exit_plan"], ts, bars)
                trades.append({"day": day, "symbol": sym, "entry_ts": ts.isoformat(), "entry": entry,
                               "exit": px, "exit_reason": reason,
                               "net": px / entry - 1 - ROUND_TRIP_COST})
                open_until[sym] = exit_ts
                bought.add(sym)
                n_buys += 1
        days_with_buy += int(n_buys > 0)
    return summarize(trades, len(pre), rejects)


def summarize(trades, n_days, rejects=None) -> dict:
    nets = [t["net"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    by_day: dict[str, float] = {}
    for t in trades:
        by_day[t["day"]] = by_day.get(t["day"], 0.0) + t["net"]
    equity, peak, mdd = 0.0, 0.0, 0.0
    for d in sorted(by_day):
        equity += by_day[d]
        peak = max(peak, equity)
        mdd = min(mdd, equity - peak)
    return {
        "trades": len(nets), "days": n_days,
        "buys_per_day": round(len(nets) / n_days, 3) if n_days else 0.0,
        "win_rate": round(len(wins) / len(nets), 4) if nets else None,
        "avg_net_pct": round(statistics.fmean(nets) * 100, 4) if nets else None,
        "sum_net_pct": round(sum(nets) * 100, 2),
        "profit_factor": round(sum(wins) / -sum(losses), 3) if losses and sum(losses) < 0 else None,
        "max_drawdown_pct_points": round(mdd * 100, 2),
        "rejections": dict(sorted((rejects or {}).items(), key=lambda kv: -kv[1])),
    }


RELAX = [
    ("기본 (09:50 · 거래대금 10억 · 갭 60분 · 추격 3%)", {}),
    ("추격 3% → 4%", {"entry_max_vwap_extension": 0.04}),
    ("거래대금 10억 → 5억", {"entry_min_trading_value_krw": 500_000_000}),
    ("갭 관찰 60분 → 40분", {"entry_gap_observe_min": 40}),
    ("세 가지 모두 완화", {"entry_max_vwap_extension": 0.04, "entry_min_trading_value_krw": 500_000_000,
                     "entry_gap_observe_min": 40}),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=str(_ROOT / "data" / "market" / "robust_intraday_5m"))
    ap.add_argument("--out", default=str(_ROOT / "results" / "entry_mode_backtest"))
    ap.add_argument("--relax", action="store_true", help="기준 미달 여부와 무관하게 완화 표 계산")
    a = ap.parse_args()
    t0 = _time.time()
    days = load(Path(a.data_dir))
    pre = precompute(days)
    base_cfg = EntryConfig(entry_flow_mode="off", entry_theme_mode="off")
    legacy = simulate(pre, "legacy")
    observe = simulate(pre, "observe", base_cfg)
    ratio = (observe["trades"] / legacy["trades"]) if legacy["trades"] else None
    relax_rows = []
    if a.relax or (ratio is not None and ratio < 0.6):
        for label, over in RELAX:
            r = simulate(pre, "observe", dataclasses.replace(base_cfg, **over))
            relax_rows.append({"scenario": label, **{k: r[k] for k in (
                "trades", "buys_per_day", "win_rate", "avg_net_pct", "sum_net_pct", "profit_factor")},
                "vs_legacy_trades": round(r["trades"] / legacy["trades"], 3) if legacy["trades"] else None})
    syms = sorted({s for d in days.values() for s in d})
    result = {
        "data_dir": a.data_dir, "symbols": len(syms), "days": len(days),
        "first_day": next(iter(days), None), "last_day": next(reversed(days), None),
        "assumptions": {
            "round_trip_cost": ROUND_TRIP_COST, "max_positions": MAX_POS, "max_buys_per_day": MAX_BUYS_DAY,
            "entry_fill": "signal bar close (optimistic)", "exit": "council exit_plan stop-first, 15:15 EOD",
            "excluded_gates": ["G2 flow (no history)", "G5 theme (no history)"],
        },
        "legacy": legacy, "observe_then_enter": observe,
        "observe_vs_legacy_trades": round(ratio, 3) if ratio is not None else None,
        "below_60pct": ratio is not None and ratio < 0.6,
        "relaxation": relax_rows,
        "elapsed_sec": round(_time.time() - t0, 1),
        "research_only": True, "is_live_authorization": False,
    }
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "summary.md").write_text(_md(result), encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("symbols", "days", "observe_vs_legacy_trades", "elapsed_sec")}))
    return 0


def _fmt(v, suf=""):
    return "—" if v is None else f"{v}{suf}"


def _md(r: dict) -> str:
    L = ["# 관찰 후 진입 vs 기존 진입 — 5분봉 replay 백테스트", "",
         "> 연구용 백테스트이며 실전매매 권고가 아닙니다. 진입가를 신호 봉 종가로 잡아 실제보다 낙관적이고,",
         "> 수급(G2)·테마(G5) 조건은 과거 데이터가 없어 빠져 있습니다. 수익을 보장하지 않습니다.", "",
         f"데이터: {r['symbols']}종목 · {r['days']}거래일 ({r['first_day']} ~ {r['last_day']}) · "
         f"왕복비용 {r['assumptions']['round_trip_cost']*100:.2f}%", "",
         "| 모드 | 매수 수 | 하루 평균 | 승률 | 건당 순수익 | 누적(%p) | PF | 최대낙폭(%p) |",
         "|---|---|---|---|---|---|---|---|"]
    for k, lbl in (("legacy", "기존(legacy)"), ("observe_then_enter", "관찰 후 진입")):
        s = r[k]
        L.append(f"| {lbl} | {s['trades']} | {s['buys_per_day']} | "
                 f"{_fmt(None if s['win_rate'] is None else round(s['win_rate']*100, 1), '%')} | "
                 f"{_fmt(s['avg_net_pct'], '%')} | {s['sum_net_pct']} | {_fmt(s['profit_factor'])} | "
                 f"{s['max_drawdown_pct_points']} |")
    L += ["", f"관찰 후 진입 매수 수 / 기존 = **{_fmt(r['observe_vs_legacy_trades'])}** "
          f"({'60% 미만 — 아래 완화 표 참고' if r['below_60pct'] else '60% 이상'})", "",
          "관찰 후 진입 탈락 사유(평가 횟수): " + (", ".join(
              f"{k} {v}" for k, v in r["observe_then_enter"]["rejections"].items()) or "없음"), ""]
    if r["relaxation"]:
        L += ["## 완화 시나리오 (표만 — 기본값은 바꾸지 않음)", "",
              "| 시나리오 | 매수 수 | 하루 평균 | 기존 대비 | 승률 | 건당 순수익 | PF |", "|---|---|---|---|---|---|---|"]
        for x in r["relaxation"]:
            L.append(f"| {x['scenario']} | {x['trades']} | {x['buys_per_day']} | {_fmt(x['vs_legacy_trades'])} | "
                     f"{_fmt(None if x['win_rate'] is None else round(x['win_rate']*100, 1), '%')} | "
                     f"{_fmt(x['avg_net_pct'], '%')} | {_fmt(x['profit_factor'])} |")
    L += ["", "## 채택 기준 (모의 실행 비교에 적용)", "",
          "관찰 후 진입을 계속 쓸지는 이 백테스트가 아니라 모의 실행 비교(`/api/auto-paper/entry-mode-comparison`)로 정한다.",
          "모의 20거래일 이상·실제 30건 이상에서 다음 5개를 모두 만족하면 유지, 하나라도 불만족이면 legacy 복귀 또는 파라미터 재검토:",
          "", "1. 표본 충분 (20거래일·30건 이상)", "2. 건당 순수익(왕복 0.33% 차감) > 0",
          "3. 건당 순수익이 legacy 그림자보다 높음", "4. 최대낙폭이 legacy 그림자보다 나쁘지 않음",
          "5. 매수 수가 legacy 그림자의 60% 이상", "", "자동 전환은 없다 — 판단은 사용자가 한다.", ""]
    return "\n".join(L)


if __name__ == "__main__":
    raise SystemExit(main())
