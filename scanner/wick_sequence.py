"""
Wick Sequence Breakout (WSB) — detector module.

Ported from a public TradingView Pine Script v6 indicator, "Wick Sequence
Breakout" by Uncle_the_shooter (MPL-2.0) — see the conversation that
reviewed that script for the full logic breakdown and known weaknesses
this port is aware of (most importantly: the bull/bear volume split is a
close-location proxy, not real order flow, and its blind spot is largest
on exactly the wick candles this scanner hunts for).

Core idea: a cluster of wick-rejection (or small-range/high-volume
"absorption") candles within a recent window marks a zone. A breakout out
of that zone's high/low range only becomes a signal if the breakout
direction agrees with which side — bull or bear — carried more of the
window's volume, using the same close-location volume-split approximation
the Pine original uses (no real tick-level buy/sell data available from
Kite either).

This module needs REAL traded volume per bar, which is why it runs over
equities/F&O stocks only — NOT an index like NIFTY/SENSEX, whose Kite
"volume" field isn't real traded volume (nobody trades the index itself).
That's also why this lives in scanner/, not signal_engine/.

Design choice versus the Pine original: no counter-trend filter exists in
the source script at all. Here, scan_symbol() additionally reports
whether the breakout direction agrees with the SAME 15m/30m/1h MTF trend
read breakout_radar.py already computes (reused, not reinvented) — pass it
in via `mtf_direction` if you have it; a signal that disagrees with the
prevailing trend is flagged `trend_aligned: False` rather than suppressed,
so you still see it, just with the context to weight it lower.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import quote

import numpy as np
import pandas as pd

import config
import indicators as ind
from charts import tradingview_chart_url

_DEFAULT_PARAMS = {
    "window_size": config.WSB_WINDOW_SIZE,
    "min_wick_bars": config.WSB_MIN_WICK_BARS,
    "min_upper_bear": config.WSB_MIN_UPPER_WICK_BEAR,
    "max_lower_bear": config.WSB_MAX_LOWER_WICK_BEAR,
    "min_lower_bull": config.WSB_MIN_LOWER_WICK_BULL,
    "max_upper_bull": config.WSB_MAX_UPPER_WICK_BULL,
    "max_wait_bars": config.WSB_MAX_WAIT_BARS,
    "use_close_breakout": config.WSB_USE_CLOSE_BREAKOUT,
    "use_min_range": config.WSB_USE_MIN_RANGE_FILTER,
    "min_atr_mult": config.WSB_MIN_ATR_MULT,
    "atr_len": config.WSB_ATR_LEN,
    "use_absorption": config.WSB_USE_ABSORPTION,
    "vol_avg_len": config.WSB_VOL_AVG_LEN,
    "abs_vol_mult": config.WSB_ABS_VOL_MULT,
    "abs_max_atr": config.WSB_ABS_MAX_ATR,
    "abs_close_pct": config.WSB_ABS_CLOSE_PCT,
    "use_mixed": config.WSB_USE_MIXED,
    "max_concurrent": config.WSB_MAX_CONCURRENT_FORMATIONS,
    "tp_atr_period": config.WSB_TP_ATR_PERIOD,
    "use_atr_sl": config.WSB_USE_ATR_SL,
    "sl_atr_mult": config.WSB_SL_ATR_MULT,
    "sl_percent": config.WSB_SL_PERCENT,
    "rr_tp1": config.WSB_RR_TP1,
    "rr_tp2": config.WSB_RR_TP2,
    "rr_tp3": config.WSB_RR_TP3,
}


@dataclass
class _Formation:
    left_idx: int
    top: float
    bottom: float
    form_idx: int
    mixed: bool
    bull_vol: float = 0.0
    bear_vol: float = 0.0


def _candle_geometry(df: pd.DataFrame) -> pd.DataFrame:
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    openp = df["open"].astype(float)
    close = df["close"].astype(float)
    rng = (high - low)

    body_top = pd.concat([openp, close], axis=1).max(axis=1)
    body_bot = pd.concat([openp, close], axis=1).min(axis=1)
    safe_rng = rng.replace(0, np.nan)

    return pd.DataFrame({
        "range": rng,
        "upper_wick_pct": ((high - body_top) / safe_rng * 100.0).fillna(0.0),
        "lower_wick_pct": ((body_bot - low) / safe_rng * 100.0).fillna(0.0),
        "close_pos": ((close - low) / safe_rng * 100.0).fillna(50.0),
    }, index=df.index)


def classify_candles(df: pd.DataFrame, params: Optional[dict] = None) -> pd.DataFrame:
    """Augments df with is_bear_cand / is_bull_cand (wick OR absorption,
    same weighting the Pine original gives them) and the per-bar bull_vol /
    bear_vol split used by the formation state machine below."""
    p = {**_DEFAULT_PARAMS, **(params or {})}
    geo = _candle_geometry(df)
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    volume = df["volume"].astype(float)

    atr_val = ind.atr(high, low, close, p["atr_len"])
    avg_vol = volume.rolling(p["vol_avg_len"], min_periods=1).mean()

    range_ok = (~p["use_min_range"]) | (geo["range"] >= atr_val * p["min_atr_mult"])

    bear_wick_shape = (geo["upper_wick_pct"] >= p["min_upper_bear"]) & (geo["lower_wick_pct"] <= p["max_lower_bear"])
    bull_wick_shape = (geo["lower_wick_pct"] >= p["min_lower_bull"]) & (geo["upper_wick_pct"] <= p["max_upper_bull"])

    is_bear_wick = range_ok & bear_wick_shape
    is_bull_wick = range_ok & bull_wick_shape

    high_vol_abs = p["use_absorption"] and (avg_vol > 0) & (volume >= avg_vol * p["abs_vol_mult"])
    is_absorption = high_vol_abs & (geo["range"] > 0) & (geo["range"] <= atr_val * p["abs_max_atr"]) \
        & (~is_bear_wick) & (~is_bull_wick)
    is_bull_abs = is_absorption & (bull_wick_shape | ((~bear_wick_shape) & (geo["close_pos"] >= p["abs_close_pct"])))
    is_bear_abs = is_absorption & (bear_wick_shape | ((~bull_wick_shape) & (geo["close_pos"] <= 100.0 - p["abs_close_pct"])))

    out = df.copy()
    out["is_bear_cand"] = (is_bear_wick | is_bear_abs).fillna(False)
    out["is_bull_cand"] = (is_bull_wick | is_bull_abs).fillna(False)

    safe_rng = geo["range"].replace(0, np.nan)
    out["bull_vol"] = (volume * (close - low) / safe_rng).fillna(0.0)
    out["bear_vol"] = (volume * (high - close) / safe_rng).fillna(0.0)
    return out


def _rolling_count(flags: np.ndarray, window: int) -> np.ndarray:
    return pd.Series(flags.astype(int)).rolling(window, min_periods=1).sum().to_numpy()


def _rising_edge(flags: np.ndarray) -> np.ndarray:
    prev = np.r_[False, flags[:-1]]
    return flags & ~prev


def _build_signal(df: pd.DataFrame, f: _Formation, i: int, direction: str, p: dict) -> dict:
    close = float(df["close"].iloc[i])
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    atr_s = ind.atr(high, low, df["close"].astype(float), p["tp_atr_period"])
    atr_val = float(atr_s.iloc[i]) if pd.notna(atr_s.iloc[i]) else None

    sign = 1 if direction == "BUY" else -1
    if p["use_atr_sl"] and atr_val:
        risk = atr_val * p["sl_atr_mult"]
    else:
        risk = close * (p["sl_percent"] / 100.0)
    stop = close - sign * risk
    tp1 = close + sign * risk * p["rr_tp1"]
    tp2 = close + sign * risk * p["rr_tp2"]
    tp3 = close + sign * risk * p["rr_tp3"]

    total_vol = float(f.bull_vol + f.bear_vol)
    bull_pct = round(float(f.bull_vol) / total_vol * 100.0, 1) if total_vol > 0 else 50.0

    try:
        breakout_date = str(df["date"].iloc[i])
    except (KeyError, IndexError):
        breakout_date = None

    return {
        "direction": direction,
        "mixed_formation": f.mixed,
        "formation_start_idx": f.left_idx,
        "formation_idx": f.form_idx,
        "breakout_idx": i,
        "breakout_date": breakout_date,
        "box_top": round(f.top, 2),
        "box_bottom": round(f.bottom, 2),
        "box_height_pct": round((f.top - f.bottom) / f.bottom * 100.0, 2) if f.bottom else None,
        "bull_volume_pct": bull_pct,
        "bear_volume_pct": round(100.0 - bull_pct, 1),
        "entry_price": round(close, 2),
        "stop_loss": round(stop, 2),
        "target1": round(tp1, 2),
        "target2": round(tp2, 2),
        "target3": round(tp3, 2),
        "risk_reward_tp3": p["rr_tp3"],
    }


def scan_wick_sequence(df: pd.DataFrame, params: Optional[dict] = None) -> dict:
    """Replays the formation state machine over the whole series, in the
    exact bar order the Pine original uses (a formation can be created and
    breakout-checked on the same bar). Returns:
      {"signals": [confirmed breakouts, direction agrees with box volume],
       "pending": [formations still open/unresolved as of the last bar]}
    Invalidated (wrong-direction breakout) and expired (no breakout within
    max_wait_bars) formations produce no signal, same treatment Darvax's
    find_darvas_boxes gives an unresolved box — only resolved, volume-
    confirmed breakouts are worth surfacing."""
    p = {**_DEFAULT_PARAMS, **(params or {})}
    if df is None or len(df) < p["window_size"] + 2:
        return {"signals": [], "pending": []}

    df = df.reset_index(drop=True)
    cls = classify_candles(df, p)
    n = len(cls)

    high = cls["high"].astype(float).to_numpy()
    low = cls["low"].astype(float).to_numpy()
    close = cls["close"].astype(float).to_numpy()
    bull_vol_bar = cls["bull_vol"].to_numpy()
    bear_vol_bar = cls["bear_vol"].to_numpy()
    is_bear = cls["is_bear_cand"].to_numpy()
    is_bull = cls["is_bull_cand"].to_numpy()

    bear_cnt = _rolling_count(is_bear, p["window_size"])
    bull_cnt = _rolling_count(is_bull, p["window_size"])
    any_cnt = _rolling_count(is_bear | is_bull, p["window_size"])

    bear_raw = bear_cnt >= p["min_wick_bars"]
    bull_raw = bull_cnt >= p["min_wick_bars"]
    bear_pattern = bear_raw & ~bull_raw
    bull_pattern = bull_raw & ~bear_raw
    mixed_pattern = (p["use_mixed"] & (any_cnt >= p["min_wick_bars"]) & ~bear_pattern & ~bull_pattern) \
        if p["use_mixed"] else np.zeros(n, dtype=bool)

    bear_formed = _rising_edge(bear_pattern)
    bull_formed = _rising_edge(bull_pattern)
    mixed_formed = _rising_edge(mixed_pattern)

    rolling_high = pd.Series(high).rolling(p["window_size"], min_periods=1).max().to_numpy()
    rolling_low = pd.Series(low).rolling(p["window_size"], min_periods=1).min().to_numpy()

    forms: list[_Formation] = []
    signals: list[dict] = []

    for i in range(n):
        # --- possibly start a new formation on this bar (Pine's ordering:
        # creation happens before this same bar's breakout check) ---
        recent_active = any((f.form_idx > i - p["window_size"]) for f in forms)
        create_new = (bear_formed[i] or bull_formed[i] or (mixed_formed[i] and not recent_active)) \
            and len(forms) < p["max_concurrent"]
        if create_new:
            left_idx = max(0, i - p["window_size"] + 1)
            nf = _Formation(
                left_idx=left_idx, top=float(rolling_high[i]), bottom=float(rolling_low[i]),
                form_idx=i, mixed=not (bear_formed[i] or bull_formed[i]),
            )
            for j in range(left_idx, i + 1):
                if high[j] > nf.bottom and low[j] < nf.top:
                    nf.bull_vol += bull_vol_bar[j]
                    nf.bear_vol += bear_vol_bar[j]
            forms.append(nf)

        # --- update + breakout-check every active formation ---
        for f in list(forms):
            ref_hi = close[i] if p["use_close_breakout"] else high[i]
            ref_lo = close[i] if p["use_close_breakout"] else low[i]
            breakout_up = ref_hi > f.top
            breakout_down = ref_lo < f.bottom

            if i > f.form_idx and not (breakout_up or breakout_down):
                if high[i] > f.bottom and low[i] < f.top:
                    f.bull_vol += bull_vol_bar[i]
                    f.bear_vol += bear_vol_bar[i]

            if breakout_up or breakout_down:
                bull_dom = f.bull_vol >= f.bear_vol
                bear_dom = f.bear_vol > f.bull_vol
                valid_up = breakout_up and bull_dom
                valid_down = breakout_down and bear_dom
                if valid_up or valid_down:
                    direction = "BUY" if valid_up else "SELL"
                    signals.append(_build_signal(df, f, i, direction, p))
                forms.remove(f)
                continue

            if p["max_wait_bars"] > 0 and (i - f.form_idx) > p["max_wait_bars"]:
                forms.remove(f)
                continue

    pending = [{
        "formation_idx": f.form_idx,
        "mixed_formation": f.mixed,
        "box_top": round(f.top, 2),
        "box_bottom": round(f.bottom, 2),
        "bars_waiting": n - 1 - f.form_idx,
    } for f in forms]

    return {"signals": signals, "pending": pending}


def local_chart_url(symbol: str) -> str:
    return tradingview_chart_url(str(symbol).upper(), interval=config.WSB_INTERVAL.replace("minute", ""))


def evaluate_symbol(symbol: str, intraday: pd.DataFrame, mtf_direction: Optional[str] = None,
                     recent_bars: int = 20) -> Optional[dict]:
    """Live-scan view for one symbol: the most recent confirmed breakout
    (if it happened within `recent_bars`) takes priority; otherwise the
    most recent still-open formation is reported as WATCHING. Returns None
    if neither exists — nothing worth surfacing for this symbol today.

    mtf_direction: pass breakout_radar.compute_mtf_trend_and_plan()'s
    out["trend_direction"] ("bullish"/"bearish"/None) if you have it —
    reused, not reinvented, to flag whether a breakout agrees with the
    SAME 15m/30m/1h trend read the rest of the dashboard already uses.
    This module has no trend filter of its own (neither did the Pine
    original), so agreement/disagreement is surfaced, not suppressed."""
    result = scan_wick_sequence(intraday)
    n = len(intraday)

    sig = None
    if result["signals"]:
        last = result["signals"][-1]
        if (n - 1 - last["breakout_idx"]) <= recent_bars:
            sig = dict(last)
            sig["status"] = "BREAKOUT"

    if sig is None and result["pending"]:
        last_p = result["pending"][-1]
        sig = dict(last_p)
        sig["status"] = "WATCHING"
        sig["direction"] = None

    if sig is None:
        return None

    sig["symbol"] = symbol
    sig["chart_url"] = local_chart_url(symbol)
    if sig.get("direction") and mtf_direction:
        mtf_side = "BUY" if mtf_direction == "bullish" else ("SELL" if mtf_direction == "bearish" else None)
        sig["trend_aligned"] = (mtf_side == sig["direction"]) if mtf_side else None
    else:
        sig["trend_aligned"] = None
    return sig


def scan_wsb(kite_client, universe_df=None, universe_mode: Optional[str] = None) -> dict:
    """Live scan across the F&O/Nifty universe — one WSB status per
    symbol (BREAKOUT within the last few bars, or WATCHING a still-open
    formation). Mirrors darvax.scan_darvax's shape/signature."""
    import universe as universe_mod
    import breakout_radar

    try:
        mode = universe_mod.normalize_nifty_mode(universe_mode or config.WSB_UNIVERSE or "fno")
    except ValueError:
        mode = "fno"

    try:
        scan_df = universe_mod.build_nifty_index_universe(kite_client, mode)
    except Exception as e:
        print(f"  [warn] WSB universe {mode} failed ({e}) — falling back")
        scan_df = universe_df

    label = universe_mod.nifty_mode_label(mode)
    generated_at = datetime.now().isoformat()
    if scan_df is None or scan_df.empty:
        return {
            "generated_at": generated_at, "universe_mode": mode, "universe_label": label,
            "universe_size": 0, "scanned": 0, "num_results": 0, "results": [],
        }

    today = datetime.now()
    from_dt = today - timedelta(days=config.WSB_LOOKBACK_DAYS)
    results = []
    scanned = 0
    print(f"WSB (Wick Sequence Breakout): scanning {label} ({len(scan_df)} symbols)...")

    for _, row in scan_df.iterrows():
        symbol = row["tradingsymbol"]
        token = row["instrument_token"]
        scanned += 1
        try:
            intraday = kite_client.get_history(token, symbol, config.WSB_INTERVAL, from_dt, today)
            if intraday is None or intraday.empty or len(intraday) < config.WSB_WINDOW_SIZE + 2:
                continue
            mtf_direction = None
            try:
                mtf = breakout_radar.compute_mtf_trend_and_plan(kite_client, token, symbol, today.date())
                mtf_direction = mtf.get("trend_direction")
            except Exception:
                pass
            hit = evaluate_symbol(symbol, intraday, mtf_direction=mtf_direction)
            if hit:
                results.append(hit)
        except Exception as e:
            print(f"  [warn] WSB skipped {symbol}: {e}")
            continue

    status_rank = {"WATCHING": 0, "BREAKOUT": 1}
    results.sort(key=lambda r: (-status_rank.get(r.get("status"), 0), r.get("bars_waiting") or 0))

    return {
        "generated_at": generated_at,
        "universe_mode": mode,
        "universe_label": label,
        "universe_size": int(len(scan_df)),
        "scanned": scanned,
        "num_results": len(results),
        "results": results,
    }
