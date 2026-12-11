"""
Turns the Wick Sequence Breakout (WSB) backtest trade log
(wick_sequence_backtest.py) into the summary numbers shown on the
dashboard's "WSB Backtest" section: win rate, avg win/loss, realized R:R,
total return, max drawdown, monthly breakdown, best/worst stocks — same
report shape as darvax_backtest_report.py, computed fresh from whatever
trade log is on disk (or a freshly-run one), never hardcoded.

Position sizing note: "Total Return" / "Max Drawdown" use a fixed 1% of
capital risked per trade, summed WITHOUT compounding — same reasoning as
darvax_backtest_report.py / ep_backtest_report.py: multiple positions can
be open concurrently (WSB especially, since WSB_MAX_CONCURRENT_FORMATIONS
tracks more than one setup per symbol and this report spans the whole
F&O/Nifty universe), so a compounding single-account curve would overstate
returns by assuming impossible full reinvestment across simultaneous
positions.

BUY and SELL trades are reported together (pnl_pct is already direction-
normalized by wick_sequence_backtest.py's simulate_exit/find_all_wsb_trades),
with a separate BUY-vs-SELL breakdown alongside the monthly one, since a
system that works well going long but poorly going short (or vice versa)
is worth knowing about — the Pine original's own volume-dominance gate
has no reason to prefer one direction over the other, so a real split
here would be worth investigating, not expected by design.
"""
import os

import pandas as pd

import wick_sequence_backtest

BREAKEVEN_RISK_PCT = 1.0  # % of capital risked per trade for the equity-curve metrics


def _variant_stats(df: pd.DataFrame) -> dict:
    wins = df[df["pnl_pct"] > 0]
    losses = df[df["pnl_pct"] <= 0]
    n = len(df)
    win_rate = round(len(wins) / n * 100, 1) if n else 0.0
    avg_win = round(wins["pnl_pct"].mean(), 2) if len(wins) else 0.0
    avg_loss = round(losses["pnl_pct"].mean(), 2) if len(losses) else 0.0
    win_loss_ratio = round(abs(avg_win / avg_loss), 2) if avg_loss else None

    r_mult = df["pnl_pct"] / df["stop_pct"]
    avg_r_multiple = round(r_mult.mean(), 3) if n else 0.0
    breakeven_wr = round(abs(avg_loss) / (avg_win + abs(avg_loss)) * 100, 2) if (avg_win + abs(avg_loss)) else None

    running = (r_mult * BREAKEVEN_RISK_PCT).cumsum() if n else pd.Series([], dtype=float)
    total_return_pct = round(float(running.iloc[-1]), 2) if n else 0.0
    if n:
        peak = running.cummax()
        max_dd_pts = round(float((peak - running).max()), 2)
    else:
        max_dd_pts = 0.0

    exit_counts = df["exit_reason"].value_counts().to_dict() if n else {}

    return {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": win_rate,
        "avg_win_pct": avg_win,
        "avg_loss_pct": avg_loss,
        "win_loss_ratio": win_loss_ratio,
        "avg_r_multiple": avg_r_multiple,
        "avg_planned_rr": round(df["risk_reward"].mean(), 2) if n else 0.0,
        "breakeven_win_rate_pct": breakeven_wr,
        "total_return_pct": total_return_pct,
        "max_drawdown_pts": max_dd_pts,
        "exit_reason_counts": exit_counts,
    }


def compute_summary(df: pd.DataFrame) -> dict:
    empty_cols = ["pnl_pct", "stop_pct", "risk_reward", "exit_reason", "direction"]
    if df is None or df.empty:
        return {
            "trades": 0, "unique_symbols": 0, "entry_date_min": None, "entry_date_max": None,
            "overall": _variant_stats(pd.DataFrame(columns=empty_cols)),
            "by_direction": {}, "monthly": [], "best_stocks": [], "worst_stocks": [],
            "max_concurrent_positions": 0,
        }

    df = df.copy()
    df["breakout_date"] = pd.to_datetime(df["breakout_date"])
    df["exit_date"] = pd.to_datetime(df["exit_date"])
    df = df.sort_values("breakout_date").reset_index(drop=True)

    overall = _variant_stats(df)
    by_direction = {
        d: _variant_stats(df[df["direction"] == d])
        for d in sorted(df["direction"].unique())
    }

    # Max concurrent open positions (sizing/diversification context) —
    # approximates bars_held as a day-equivalent via exit_date, since
    # trades can close same-day on 15-min bars.
    events = []
    for _, r in df.iterrows():
        events.append((r["breakout_date"], 1))
        events.append((r["exit_date"] + pd.Timedelta(minutes=1), -1))
    events.sort()
    cur = max_c = 0
    for _, delta in events:
        cur += delta
        max_c = max(max_c, cur)

    df["month"] = df["breakout_date"].dt.to_period("M").astype(str)
    monthly_g = df.groupby("month").agg(
        trades=("pnl_pct", "count"),
        win_rate_pct=("pnl_pct", lambda s: round((s > 0).mean() * 100, 1)),
        avg_pnl_pct=("pnl_pct", lambda s: round(s.mean(), 2)),
        total_pnl_pct=("pnl_pct", lambda s: round(s.sum(), 2)),
    ).reset_index()
    monthly = monthly_g.to_dict(orient="records")

    by_symbol = df.groupby("symbol").agg(
        trades=("pnl_pct", "count"),
        total_pnl_pct=("pnl_pct", lambda s: round(s.sum(), 2)),
        avg_pnl_pct=("pnl_pct", lambda s: round(s.mean(), 2)),
        win_rate_pct=("pnl_pct", lambda s: round((s > 0).mean() * 100, 1)),
    ).reset_index().sort_values("total_pnl_pct", ascending=False)
    best_stocks = by_symbol.head(10).to_dict(orient="records")
    worst_stocks = by_symbol.tail(10).sort_values("total_pnl_pct").to_dict(orient="records")

    return {
        "trades": len(df),
        "unique_symbols": int(df["symbol"].nunique()),
        "entry_date_min": str(df["breakout_date"].min()),
        "entry_date_max": str(df["breakout_date"].max()),
        "max_concurrent_positions": max_c,
        "overall": overall,
        "by_direction": by_direction,
        "monthly": monthly,
        "best_stocks": best_stocks,
        "worst_stocks": worst_stocks,
    }


def load_trades(kite_client=None, refresh: bool = False) -> pd.DataFrame:
    """Loads the cached trade log CSV, or runs the backtest fresh if asked
    (or if no cached log exists yet — in which case kite_client is
    required, same as the first call always needing a live connection)."""
    if refresh or not os.path.exists(wick_sequence_backtest.TRADES_CSV_PATH):
        if kite_client is None:
            raise RuntimeError(
                "No cached WSB backtest trade log on disk yet, and no kite_client "
                "was given to run one fresh — pass a connected client (app.py's "
                "_client, or data_source.get_data_client() from the CLI)."
            )
        return wick_sequence_backtest.run_backtest(kite_client, verbose=False, save_csv=True)
    return pd.read_csv(wick_sequence_backtest.TRADES_CSV_PATH)


def get_report(kite_client=None, refresh: bool = False) -> dict:
    from datetime import datetime
    df = load_trades(kite_client=kite_client, refresh=refresh)
    summary = compute_summary(df)
    summary["generated_at"] = datetime.now().isoformat()
    summary["backtest_months"] = wick_sequence_backtest.config.WSB_BACKTEST_MONTHS
    summary["universe_label"] = wick_sequence_backtest.config.WSB_UNIVERSE
    summary["interval"] = wick_sequence_backtest.config.WSB_INTERVAL
    summary["exit_target"] = wick_sequence_backtest.config.WSB_BACKTEST_EXIT_TARGET
    summary["trades_detail"] = df.to_dict(orient="records") if df is not None and not df.empty else []
    return summary
