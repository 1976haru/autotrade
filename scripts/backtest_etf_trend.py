"""ETF 추세추종 백테스트 (연구용, 주문 0건) — results/etf_trend/ 에 저장.

규칙·기간·채택 기준은 결과를 보기 전에 고정했다(results/etf_trend/PREREGISTRATION.md).
체결 = 신호 다음 거래일 종가, 비용 편도 0.10%, 국내주식 ETF 외 매매이익 15.4% 과세(손익통산 없음).
수정종가를 쓰므로 분배금은 세전 재투자로 가정한다(약간 낙관적).

사용: backend/.venv-313/Scripts/python scripts/backtest_etf_trend.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.lowfreq.etf_trend import (  # noqa: E402
    CASH_ASSET, RISK_ASSETS, month_end_signal, target_weights)

TAX_FREE = {"069500"}
PERIODS = {"IS": ("2012-11-01", "2018-12-31"), "OOS": ("2019-01-01", None)}


def download(symbols: list[str], suffix: str = ".KS") -> pd.DataFrame:
    import yfinance as yf
    out = {}
    for s in symbols:
        x = yf.download(s + suffix, period="max", interval="1d", progress=False, auto_adjust=False)
        x.columns = [c[0] if isinstance(c, tuple) else c for c in x.columns]
        out[s] = x["Adj Close"]
    return pd.DataFrame(out)


def month_ends(index: pd.DatetimeIndex) -> list[pd.Timestamp]:
    """*끝난* 달의 마지막 거래일만 — 진행 중인 마지막 달은 제외."""
    last = pd.Series(index, index).groupby(index.to_period("M")).last()
    return list(last.iloc[:-1])


def weights_at(px: pd.DataFrame, d: pd.Timestamp, rule: str) -> pd.Series:
    n = px.shape[1]
    hist = px.loc[:d]
    if rule == "BH":
        return pd.Series(1 / n, px.columns)
    if rule in ("A", "C"):          # 앱의 실제 신호 함수를 그대로 사용
        asof = (d + pd.offsets.MonthBegin(1)).date()
        sig = [month_end_signal(s, s, [(t.strftime("%Y%m%d"), float(v)) for t, v in hist[s].items()],
                                asof=asof) for s in px.columns]
        w = pd.Series(target_weights(sig)).reindex(px.columns)
        if rule == "C" and w.sum() > 0:
            vol = (hist.pct_change().tail(60) @ w).std() * 252 ** 0.5
            w = w * min(1.0, 0.10 / vol) if vol > 0 else w
        return w
    mom = sum(hist.iloc[-1] / hist.iloc[-1 - k] - 1 for k in (21, 63, 126, 252)) / 4
    above = hist.iloc[-1] > hist.tail(200).mean()
    w = pd.Series(0.0, px.columns)
    for s in mom.nlargest(2).index:
        w[s] = 0.5 if above[s] else 0.0
    return w


def signals(px: pd.DataFrame, rule: str, delay: int = 1) -> dict[pd.Timestamp, pd.Series]:
    out = {}
    for d in month_ends(px.index):
        i = px.index.get_loc(d)
        if i >= 252 and i + delay < len(px):
            out[px.index[i + delay]] = weights_at(px, d, rule)
    return out


def simulate(px: pd.DataFrame, cash: pd.Series, sig: dict, start: str, end: str | None,
             cost: float = 0.001, tax: float = 0.154, tax_free=frozenset(TAX_FREE)
             ) -> tuple[pd.Series, float]:
    ret, cret = px.pct_change().fillna(0.0), cash.pct_change().fillna(0.0)
    hold = pd.Series(0.0, px.columns)
    basis = hold.copy()
    money, traded, started, eq = 1.0, 0.0, False, {}
    for d in px.loc[start:end].index:
        hold = hold * (1 + ret.loc[d])
        money *= 1 + cret.loc[d]
        target = sig.get(d)
        if target is None and not started:
            past = [k for k in sig if k <= d]
            target = sig[max(past)] if past else None
        if target is not None:
            started = True
            want = target * (hold.sum() + money)
            for s in px.columns:
                x = want[s] - hold[s]
                if abs(x) < 1e-9:
                    continue
                traded += abs(x) / (hold.sum() + money)
                money -= x + abs(x) * cost
                if x < 0:
                    part = -x / hold[s]
                    gain = (hold[s] - basis[s]) * part
                    if gain > 0 and s not in tax_free:
                        money -= gain * tax
                    basis[s] *= 1 - part
                else:
                    basis[s] += x
                hold[s] += x
        eq[d] = hold.sum() + money
    q = pd.Series(eq)
    return q, traded / max(1e-9, (q.index[-1] - q.index[0]).days / 365.25)


def stats(q: pd.Series, cash: pd.Series) -> dict:
    years = (q.index[-1] - q.index[0]).days / 365.25
    cagr = float((q.iloc[-1] / q.iloc[0]) ** (1 / years) - 1)
    mdd = float((q / q.cummax() - 1).min())
    m = q.resample("ME").last().pct_change().dropna()
    ex = (m - cash.reindex(q.index).ffill().resample("ME").last().pct_change()).dropna()
    t = float(ex.mean() / ex.std() * len(ex) ** 0.5)
    return {"cagr_pct": round(cagr * 100, 1), "mdd_pct": round(mdd * 100, 1),
            "calmar": round(cagr / -mdd, 2) if mdd < 0 else None,
            "excess_t": round(t, 2), "worst_month_pct": round(float(m.min()) * 100, 1)}


def main() -> int:
    raw = download([*RISK_ASSETS, CASH_ASSET[0]])
    px = raw[list(RISK_ASSETS)].dropna()
    cash = raw[CASH_ASSET[0]].reindex(px.index).ffill().bfill()
    names = {"BH": "5종 동일비중 보유", "A": "추세추종(채택)", "B": "모멘텀 상위2", "C": "추세추종+변동성10%"}
    res: dict = {"data_end": str(px.index[-1].date()), "periods": {}, "sensitivity_oos_A": {}}
    sig = {r: signals(px, r) for r in names}
    for p, (a, b) in PERIODS.items():
        res["periods"][p] = {}
        for r in names:
            q, turn = simulate(px, cash, sig[r], a, b)
            res["periods"][p][r] = {**stats(q, cash), "turnover_per_year": round(turn, 1)}
        res["periods"][p]["KODEX200"] = stats(px["069500"].loc[a:b], cash)
        c = cash.loc[a:b]
        res["periods"][p]["cash_cagr_pct"] = round(float(
            (c.iloc[-1] / c.iloc[0]) ** (365.25 / (c.index[-1] - c.index[0]).days) - 1) * 100, 1)
    a, b = PERIODS["OOS"]
    for label, s, kw in (("체결 5일 지연", signals(px, "A", 5), {}),
                         ("비용 3배", sig["A"], {"cost": 0.003})):
        res["sensitivity_oos_A"][label] = stats(simulate(px, cash, s, a, b, **kw)[0], cash)
    for drop in RISK_ASSETS:
        p2 = px.drop(columns=drop)
        res["sensitivity_oos_A"][f"{RISK_ASSETS[drop]} 제외"] = stats(
            simulate(p2, cash, signals(p2, "A"), a, b)[0], cash)
    is_, oos = res["periods"]["IS"], res["periods"]["OOS"]
    pick = max(("A", "B", "C"), key=lambda r: is_[r]["calmar"])
    res["selected_on_is"] = pick
    res["adoption"] = {
        "beats_cash": oos[pick]["cagr_pct"] > oos["cash_cagr_pct"],
        "excess_t_over_1_65": oos[pick]["excess_t"] > 1.65,
        "calmar_not_worse_than_hold": oos[pick]["calmar"] >= oos["BH"]["calmar"]}
    out = ROOT / "results" / "etf_trend"
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    L = ["# 국내상장 ETF 추세추종 — 백테스트", "",
         "> 연구용. 과거 성과이며 수익을 보장하지 않습니다. 비용 편도 0.10%, 매매이익 과세 15.4% 반영.",
         f"> 데이터 끝: {res['data_end']} · 앞 구간(IS)으로 고른 규칙: {names[pick]}", ""]
    for p, title in (("IS", "앞 구간 2012-11~2018-12"), ("OOS", "뒤 구간 2019-01~ (고르는 데 쓰지 않음)")):
        L += [f"## {title}", "", "| 방식 | 연수익률 | 최대낙폭 | 수익/낙폭 | 초과수익 t | 최악의 달 |", "|---|---|---|---|---|---|"]
        for r, n in {**names, "KODEX200": "KODEX 200 보유"}.items():
            s = res["periods"][p][r]
            L.append(f"| {n} | {s['cagr_pct']}% | {s['mdd_pct']}% | {s['calmar']} | {s['excess_t']} | {s['worst_month_pct']}% |")
        L += ["", f"단기채권(현금): 연 {res['periods'][p]['cash_cagr_pct']}%", ""]
    L += ["## 뒤 구간 민감도 (추세추종)", "", "| 조건 | 연수익률 | 최대낙폭 | 수익/낙폭 | t |", "|---|---|---|---|---|"]
    L += [f"| {k} | {s['cagr_pct']}% | {s['mdd_pct']}% | {s['calmar']} | {s['excess_t']} |"
          for k, s in res["sensitivity_oos_A"].items()]
    L += ["", f"채택 기준 충족: {res['adoption']}", "",
          "한계: 자산 5종을 미국·금 강세를 아는 상태에서 골랐다(사후 선택 편향). 단순 보유보다 연수익률은 낮고, "
          "장점은 낙폭 축소다. 분배금 세금은 빠져 있다.", ""]
    (out / "summary.md").write_text("\n".join(L), encoding="utf-8")
    print("\n".join(L))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
