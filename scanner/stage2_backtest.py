"""
6-month backtest of the Stage 2 setup (Yahoo daily data).

Signal (evaluated on each day's close, using only data up to that day):
  Stage 2 filter + thrust >= 30% + pullback >= 12% + inside bar / doji.
Entry : buy-stop above the signal bar's high, valid for ENTRY_WINDOW sessions;
        cancelled if price trades below the signal bar's low first.
        Fill = max(open, entry) on the trigger day.
SL    : signal bar's low.
Exits : before target -> stopped out = full exit.
        1:4 target hit -> book 1/3 (bull-market rule).
        Then 10 EMA trail: a close below 10 EMA raises SL to that close; when SL
        is hit, exit 1/3 of the remaining position, then trail the rest with the
        20 EMA the same way; SL hit -> exit all.
        If SL and target are both inside one bar, SL is assumed first.
Caveats: today's NSE index constituents (survivorship bias), no costs/slippage,
Yahoo adjusted prices, positions still open are marked to the last close.

Usage: python stage2_backtest.py [--universe nifty200] [--months 6]
"""
import argparse, json
from datetime import datetime
import numpy as np
import pandas as pd
import stage2_scanner as s2

ENTRY_WINDOW = 3


def simulate(d, sig_i, entry, sl):
    """d: full df (DatetimeIndex tz-naive). Returns trade dict or None (never triggered)."""
    close = d["close"]
    e10 = close.ewm(span=10, adjust=False).mean()
    e20 = close.ewm(span=20, adjust=False).mean()
    n = len(d)
    fill_i = None
    for j in range(sig_i + 1, min(sig_i + 1 + ENTRY_WINDOW, n)):
        r = d.iloc[j]
        if r["low"] < sl and r["high"] < entry:
            return None  # broke the low before triggering
        if r["high"] > entry:
            fill_i, fill = j, max(float(r["open"]), entry)
            break
    if fill_i is None:
        return None
    risk = fill - sl
    if risk <= 0:
        return None
    target = fill + s2.RR_TARGET * risk
    qty, pnl_r = 1.0, 0.0           # pnl in R-multiples of initial risk, on 1 unit
    cur_sl, phase, booked = sl, "init", False
    # fill-day: stopped same day if low<sl (assume SL first only if open>entry is not the case)
    j = fill_i
    first = True
    while True:
        r = d.iloc[j]
        o, h, l, c = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])
        # stop check
        if l <= cur_sl and not (first and False):
            px = min(o, cur_sl) if not first else cur_sl
            if phase == "init":
                pnl_r += qty * (px - fill) / risk
                return _mk(d, sig_i, fill_i, j, fill, sl, pnl_r, "SL")
            if phase == "A":
                sell = qty / 3.0
                pnl_r += sell * (px - fill) / risk
                qty -= sell
                phase, cur_sl = "B", min(cur_sl, px)
                # continue; rest trails 20 EMA
                cur_sl = float(d["low"].iloc[j]) if False else cur_sl
            else:  # phase B
                pnl_r += qty * (px - fill) / risk
                return _mk(d, sig_i, fill_i, j, fill, sl, pnl_r, "20EMA-trail")
        if not booked and h >= target and l > cur_sl:
            sell = 1 / 3
            pnl_r += sell * (target - fill) / risk
            qty -= sell
            booked, phase, cur_sl = True, "A", max(cur_sl, sl)
        # end-of-day trail updates
        if phase == "A" and c < e10.iloc[j]:
            cur_sl = max(cur_sl, c)
        if phase == "B" and c < e20.iloc[j]:
            cur_sl = max(cur_sl, c)
        first = False
        j += 1
        if j >= n:
            last = float(close.iloc[-1])
            pnl_r += qty * (last - fill) / risk
            return _mk(d, sig_i, fill_i, n - 1, fill, sl, pnl_r, "OPEN (MTM)")


def _mk(d, sig_i, fi, xi, fill, sl, pnl_r, why):
    return {"signal_date": d.index[sig_i].date().isoformat(), "entry_date": d.index[fi].date().isoformat(),
            "exit_date": d.index[xi].date().isoformat(), "entry": round(fill, 2), "sl": round(sl, 2),
            "risk_pct": round((fill - sl) / fill * 100, 2), "R": round(pnl_r, 2),
            "ret_pct_on_position": round(pnl_r * (fill - sl) / fill * 100, 2),
            "hold_days": xi - fi, "exit_reason": why}


def run(universe, months, source=None):
    symbols, _, label = s2.build_universe(universe)
    client, used = s2.data_client("stage2", source)
    print(f"Data source: {used}")
    data = s2.fetch_daily(symbols, period="2y", scanner="stage2", source=used, client=client)
    trades = []
    for sym, d in data.items():
        d = d.copy(); d.index = pd.to_datetime(d.index).tz_localize(None)
        start = d.index[-1] - pd.DateOffset(months=months)
        idxs = [i for i, t in enumerate(d.index) if t >= start and i < len(d) - 1]
        busy_until = -1
        for i in idxs:
            if i <= busy_until:
                continue
            try:
                r = s2.analyze(sym, d.iloc[:i + 1])
            except Exception:
                continue
            if not r or not r["setup"]:
                continue
            t = simulate(d, i, r["entry"], r["sl"])
            if t:
                t["symbol"] = sym
                trades.append(t)
                busy_until = d.index.get_loc(pd.Timestamp(t["exit_date"]))
            else:
                busy_until = i + ENTRY_WINDOW
    return trades, label, len(data), len(symbols)


def summarize(tr, label, scanned, size, months):
    df = pd.DataFrame(tr)
    if df.empty:
        return {"trades": 0}
    win = df[df.R > 0]; loss = df[df.R <= 0]
    pf = win.R.sum() / abs(loss.R.sum()) if len(loss) and loss.R.sum() != 0 else None
    df["month"] = df.entry_date.str[:7]
    return {"universe": label + " ex-Nifty50", "months": months, "scanned": scanned, "universe_size": size,
            "trades": len(df), "winners": len(win), "losers": len(loss),
            "win_rate_pct": round(len(win) / len(df) * 100, 1),
            "avg_R": round(df.R.mean(), 2), "total_R": round(df.R.sum(), 2),
            "avg_win_R": round(win.R.mean(), 2) if len(win) else 0, "avg_loss_R": round(loss.R.mean(), 2) if len(loss) else 0,
            "profit_factor": None if pf is None else round(pf, 2),
            "best_R": round(df.R.max(), 2), "worst_R": round(df.R.min(), 2),
            "avg_hold_days": round(df.hold_days.mean(), 1),
            "avg_risk_pct": round(df.risk_pct.mean(), 2),
            "avg_ret_pct_on_position": round(df.ret_pct_on_position.mean(), 2),
            "still_open": int((df.exit_reason == "OPEN (MTM)").sum()),
            "by_exit": df.exit_reason.value_counts().to_dict(),
            "by_month_R": df.groupby("month").R.sum().round(2).to_dict(),
            "by_month_trades": df.groupby("month").R.count().to_dict()}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--universe", default="nifty200", choices=list(s2.INDEX_URLS))
    ap.add_argument("--months", type=int, default=6)
    from data_source import add_source_argument
    add_source_argument(ap)
    a = ap.parse_args()
    tr, label, scanned, size = run(a.universe, a.months, a.source)
    s2.RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    pd.DataFrame(tr).sort_values("entry_date").to_csv(s2.RESULTS_DIR / f"stage2_backtest_{stamp}.csv", index=False)
    summ = summarize(tr, label, scanned, size, a.months)
    (s2.RESULTS_DIR / f"stage2_backtest_{stamp}.json").write_text(json.dumps(summ, indent=2))
    print(json.dumps(summ, indent=2))
