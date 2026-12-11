"""
Wick Sequence Breakout (WSB) — historical backtest.

Mirrors darvax_backtest.py's shape: enumerate EVERY historical confirmed
breakout per symbol (not just the live scanner's most-recent one),
simulate each as a trade, report win rate / R-multiples / drawdown the
same way DarvaX's and Episodic Pivot's backtest tabs do.

Reuses wick_sequence.scan_wick_sequence() VERBATIM for formation/breakout
detection — no new detection rules invented here.

Exit rule (disclosed simplification, matching the Pine original's OWN
tracked-hit logic, not an invented one): the source script tracks exactly
one "hit" test — stop-loss vs `tpslExtreme`, which defaults to the
FURTHEST shown target (TP3, since showTp3Level defaults true in the Pine
inputs). TP1/TP2 are drawn as reference lines only; the script itself never
treats reaching them as an exit event. This backtest does the same: a
trade's outcome is STOP / TP3 / TIME_STOP, with TP1 and TP2 reported in
the trade log purely for reference (e.g. to see how often a trade reached
TP1 or TP2 along the way), controlled by config.WSB_BACKTEST_EXIT_TARGET
if you want to re-target TP1/TP2 instead.

15-min intraday history doesn't fit Kite's per-call window limits once you
ask for months of it, so this fetches in 25-day chunks (same chunk size
signal_engine's get_ohlcv_history uses for the same reason) and caches the
concatenated result per symbol to its own parquet file — separate from
kite_client.get_history's short-lived intraday cache, since this one needs
to persist across backtest runs, not just within a single day's scans.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd
from dateutil.relativedelta import relativedelta
from tqdm import tqdm

import config
import universe as universe_mod
from wick_sequence import scan_wick_sequence

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
RESULTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), config.RESULTS_DIR)
TRADES_CSV_PATH = os.path.join(RESULTS_DIR, "wick_sequence_backtest_trades.csv")

_CHUNK_DAYS = 25


def _wsb_cache_file(symbol: str) -> str:
    safe_interval = config.WSB_INTERVAL.replace(" ", "_")
    return os.path.join(CACHE_DIR, f"wsb_{safe_interval}_{symbol}.parquet")


def fetch_wsb_history(kite_client, token, symbol: str, from_dt: datetime, to_dt: datetime,
                       refresh: bool = False) -> pd.DataFrame:
    """Chunked, cached 15-min history for one symbol covering [from_dt, to_dt].
    Only fetches the missing tail on repeat runs (same "immutable past,
    re-fetch only what's still live/missing" idea kite_client.get_daily_history
    already uses for daily bars)."""
    cache_file = _wsb_cache_file(symbol)
    cached = None
    if not refresh and os.path.exists(cache_file):
        try:
            cached = pd.read_parquet(cache_file)
            cached["date"] = pd.to_datetime(cached["date"])
        except Exception:
            cached = None

    fetch_from = from_dt
    if cached is not None and not cached.empty:
        have_from = cached["date"].min()
        have_to = cached["date"].max()
        if have_from <= from_dt and (datetime.now() - have_to) < timedelta(hours=6):
            mask = (cached["date"] >= from_dt) & (cached["date"] <= to_dt)
            return cached.loc[mask].reset_index(drop=True)
        fetch_from = have_to - timedelta(days=1) if have_to > from_dt else from_dt

    # Goes through kite_client.get_history() chunk by chunk — not the raw
    # kite.historical_data() call — so this works against whichever data
    # backend app.py wired up (data_source.py's Kite or Yahoo client), and
    # so we don't depend on kite_client-specific internals. Deliberately
    # does NOT rely on get_history's own short-lived intraday cache (it
    # overwrites one shared file per symbol+interval rather than
    # accumulating, which would destroy earlier chunks here) — this
    # function keeps its own accumulating cache instead (see cache_file
    # above), using get_history purely as the fetch call.
    chunks = []
    cursor = fetch_from
    while cursor < to_dt:
        chunk_end = min(cursor + timedelta(days=_CHUNK_DAYS), to_dt)
        try:
            batch_df = kite_client.get_history(token, symbol, config.WSB_INTERVAL, cursor, chunk_end)
        except Exception as e:
            print(f"  [warn] WSB history chunk failed for {symbol} ({cursor.date()}..{chunk_end.date()}): {e}")
            batch_df = None
        if batch_df is not None and not batch_df.empty:
            chunks.append(batch_df)
        cursor = chunk_end + timedelta(minutes=1)

    fresh = pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame(
        columns=["date", "open", "high", "low", "close", "volume"])
    if not fresh.empty:
        fresh["date"] = pd.to_datetime(fresh["date"]).dt.tz_localize(None)
        fresh = fresh[["date", "open", "high", "low", "close", "volume"]]

    if cached is not None and not cached.empty:
        combined = pd.concat([cached, fresh], ignore_index=True) if not fresh.empty else cached
    else:
        combined = fresh

    if combined.empty:
        return combined

    combined = combined.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = cache_file + f".tmp.{os.getpid()}"
        combined.to_parquet(tmp)
        os.replace(tmp, cache_file)
    except Exception as e:
        print(f"  [warn] failed writing WSB cache for {symbol}: {e}")

    mask = (combined["date"] >= from_dt) & (combined["date"] <= to_dt)
    return combined.loc[mask].reset_index(drop=True)


def _exit_target_field(exit_target: str) -> str:
    return {"tp1": "target1", "tp2": "target2", "tp3": "target3"}.get(exit_target, "target3")


def simulate_exit(df: pd.DataFrame, breakout_idx: int, direction: str, stop: float, target: float) -> dict:
    """Walk forward bar-by-bar from the bar AFTER the breakout (already
    filled at the breakout bar's own close). Stop checked before target
    each bar (conservative same-bar-ambiguity convention, same as
    darvax_backtest.py's simulate_exit). Time stop at
    config.WSB_MAX_WAIT_BARS*3 bars (generous vs the formation's own
    max_wait_bars, since a filled trade deserves more room to work than an
    unresolved formation waiting for its first breakout)."""
    n = len(df)
    max_hold = config.WSB_MAX_WAIT_BARS * 3
    last_j = min(n - 1, breakout_idx + max_hold)
    for j in range(breakout_idx + 1, last_j + 1):
        row = df.iloc[j]
        low = float(row["low"])
        high = float(row["high"])
        bars_held = j - breakout_idx
        if direction == "BUY":
            if low <= stop:
                return {"exit_date": str(row["date"]), "exit_price": round(stop, 2),
                        "exit_reason": "STOP", "bars_held": bars_held}
            if high >= target:
                return {"exit_date": str(row["date"]), "exit_price": round(target, 2),
                        "exit_reason": "TARGET", "bars_held": bars_held}
        else:
            if high >= stop:
                return {"exit_date": str(row["date"]), "exit_price": round(stop, 2),
                        "exit_reason": "STOP", "bars_held": bars_held}
            if low <= target:
                return {"exit_date": str(row["date"]), "exit_price": round(target, 2),
                        "exit_reason": "TARGET", "bars_held": bars_held}
    row = df.iloc[last_j]
    reason = "TIME_STOP" if (last_j - breakout_idx) >= max_hold else "END_OF_DATA"
    return {"exit_date": str(row["date"]), "exit_price": round(float(row["close"]), 2),
            "exit_reason": reason, "bars_held": last_j - breakout_idx}


def find_all_wsb_trades(symbol: str, intraday: pd.DataFrame) -> list:
    """Every confirmed WSB breakout in this symbol's fetched history,
    simulated against the exit target config.WSB_BACKTEST_EXIT_TARGET
    picks (TP3 by default — see module docstring for why)."""
    if intraday is None or intraday.empty or len(intraday) < config.WSB_WINDOW_SIZE + 2:
        return []

    df = intraday.reset_index(drop=True)
    result = scan_wick_sequence(df)
    target_field = _exit_target_field(config.WSB_BACKTEST_EXIT_TARGET)

    trades = []
    for sig in result["signals"]:
        breakout_idx = sig["breakout_idx"]
        entry = sig["entry_price"]
        stop = sig["stop_loss"]
        target = sig[target_field]
        risk = abs(entry - stop)
        if risk <= 0:
            continue
        stop_pct = round(risk / entry * 100, 2)
        reward = abs(target - entry)
        rr = round(reward / risk, 2)

        exit_info = simulate_exit(df, breakout_idx, sig["direction"], stop, target)
        sign = 1 if sig["direction"] == "BUY" else -1
        pnl_pct = round(sign * (exit_info["exit_price"] - entry) / entry * 100, 2)

        trades.append({
            "symbol": symbol,
            "direction": sig["direction"],
            "mixed_formation": sig["mixed_formation"],
            "breakout_date": str(df["date"].iloc[breakout_idx]),
            "box_top": sig["box_top"],
            "box_bottom": sig["box_bottom"],
            "box_height_pct": sig["box_height_pct"],
            "bull_volume_pct": sig["bull_volume_pct"],
            "entry_price": entry,
            "stop_loss": stop,
            "stop_pct": stop_pct,
            "target1": sig["target1"],
            "target2": sig["target2"],
            "target3": sig["target3"],
            "risk_reward": rr,
            **exit_info,
            "pnl_pct": pnl_pct,
        })
    return trades


def run_backtest(kite_client, universe_mode: Optional[str] = None,
                  verbose: bool = True, save_csv: bool = True) -> pd.DataFrame:
    """Full historical scan + simulation across the universe. Used by both
    the CLI (`python wick_sequence_backtest.py`, which builds kite_client
    via data_source.get_data_client like every other standalone script
    here) and the dashboard's "Run Backtest" button
    (app.py's /api/wick-sequence/backtest, which passes app.py's own
    already-connected _client — same pattern smart_money_backtest.py's
    run_stock_for_day_backtest uses)."""
    months = config.WSB_BACKTEST_MONTHS
    bt_end = datetime.now()
    bt_start = bt_end - relativedelta(months=months)
    fetch_from = bt_end - timedelta(days=config.WSB_BACKTEST_LOOKBACK_DAYS)

    try:
        mode = universe_mod.normalize_nifty_mode(universe_mode or config.WSB_UNIVERSE or "fno")
    except ValueError:
        mode = "fno"
    scan_df = universe_mod.build_nifty_index_universe(kite_client, mode)
    label = universe_mod.nifty_mode_label(mode)

    if verbose:
        print(f"WSB backtest window (trade ENTRY dates): {bt_start.date()} to {bt_end.date()}, "
              f"universe={label} ({len(scan_df)} symbols)")

    all_trades = []
    scanned = 0
    for _, row in tqdm(scan_df.iterrows(), total=len(scan_df), desc=f"WSB backtest ({label})"):
        symbol = row["tradingsymbol"]
        token = row["instrument_token"]
        scanned += 1
        try:
            intraday = fetch_wsb_history(kite_client, token, symbol, fetch_from, bt_end)
            if intraday.empty or len(intraday) < config.WSB_WINDOW_SIZE + 2:
                continue
            trades = find_all_wsb_trades(symbol, intraday)
        except Exception as e:
            if verbose:
                print(f"  [warn] {symbol}: WSB backtest failed ({e})")
            continue

        for t in trades:
            entry_dt = pd.to_datetime(t["breakout_date"])
            if not (bt_start <= entry_dt <= bt_end):
                continue
            all_trades.append(t)

    if verbose:
        print(f"Scanned {scanned} symbols, found {len(all_trades)} trades entered within the backtest window")

    out_df = pd.DataFrame(all_trades)
    if not out_df.empty:
        before = len(out_df)
        out_df = out_df.sort_values("breakout_date").drop_duplicates(
            subset=["symbol", "breakout_date", "entry_price", "direction"], keep="last",
        ).reset_index(drop=True)
        if verbose:
            print(f"De-duplicated {before - len(out_df)} duplicate trade(s) -> {len(out_df)} unique trades")

    if save_csv:
        os.makedirs(RESULTS_DIR, exist_ok=True)
        out_df.to_csv(TRADES_CSV_PATH, index=False)
        if verbose:
            print(f"Saved trade log -> {TRADES_CSV_PATH}")

    return out_df


def main():
    import data_source
    _, client, source = data_source.get_data_client(scanner="wsb")
    print(f"[info] WSB backtest using {data_source.source_label(source)}")
    run_backtest(client, verbose=True, save_csv=True)


if __name__ == "__main__":
    main()
