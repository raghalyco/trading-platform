"""
Python port of the "Setup Scanner [GBB] v1.1" TradingView indicator (Pine v6)
the user supplied as the reference for Breakout Radar's intraday logic.

Six setups, ported bar by bar with the script's own definitions and default
inputs (see GBB_DEFAULTS, overridable via config.BREAKOUT_RADAR_GBB):

  VWAP  VWAP reclaim   close crosses session VWAP (HLC3) after >= vwapAway
                       bars on the other side, volume >= SMA20 x volMult.
                       Forming: still on the far side after vwapAway bars,
                       closing toward VWAP and within 0.4 ATR of it.
  EMA   EMA pullback   trend = EMA21 vs EMA50 with EMA50 vs EMA50[3]; low
                       (high) touched EMA21 within emaWindow bars; close
                       beyond EMA9 on a bull (bear) bar that also closes
                       beyond the prior bar's high (low); volOk.
                       Forming: trend + touching EMA21 + close still on the
                       wrong side of EMA9.
  B&R   Break & retest confirmed swing pivot (pvLen/pvLen) broken on close,
                       then within brtWindow bars price comes back to within
                       brtTol x ATR of the level and closes beyond it on a
                       bar in the break's direction. Forming: inside a live
                       retest window.
  SWEEP Liquidity sweep wick takes out the lowest low (highest high) of the
                       prior sweepLen bars, body closes back inside on a
                       bull (bear) bar whose close sits in the upper (lower)
                       half of the bar; volOk. Forming: the extreme was
                       taken without the close-back.
  DIV   RSI divergence pivot low (high) lower (higher) than the previous
                       pivot within divGap bars while RSI(14) at the pivot
                       is higher (lower). Confirms pvLen bars late.
  ORB   Opening range  first orMin minutes of the session (NSE 09:15-15:30
                       here, instead of the script's New York default); one
                       break per session on a close beyond the range.
                       Forming: range done, not broken yet.

The trade engine is ported too: entry = signal close, stop = stopAtr x
ATR(14), TP1/TP2/TP3 = r1/r2/r3 x risk; max 1 open trade, opposite-direction
entries blocked while one is open, give up after maxBars; stop is checked
before targets on the same bar, as in the script.

Only CONFIRMED bars are evaluated (the script's `ready` needs
barstate.isconfirmed), so the caller should drop a still-forming last bar.

Known differences: Pine's ta.atr/ta.rsi seed their RMA with an SMA, ours
(indicators.py) use a plain EWM — identical once the warmup has run. Pivot
ties are treated as non-pivots.
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np
import pandas as pd

import indicators as ind

SETUPS = ["VWAP", "EMA", "B&R", "SWEEP", "DIV", "ORB"]
SETUP_NAMES = {
    "VWAP": "VWAP reclaim", "EMA": "EMA pullback", "B&R": "Break and retest",
    "SWEEP": "Liquidity sweep", "DIV": "RSI divergence", "ORB": "Opening range",
}

GBB_DEFAULTS = {
    "atr_len": 14, "vol_mult": 1.0, "pv_len": 5,
    "stop_atr": 1.2, "r1": 1.0, "r2": 2.0, "r3": 3.0,
    "max_open": 1, "max_bars": 60, "reentry": 0, "one_way": True,
    "vwap_away": 6, "ema_window": 3, "brt_tol": 0.3, "brt_window": 20,
    "sweep_len": 20, "div_gap": 60,
    "or_minutes": 15, "session_start": "09:15", "session_end": "15:30",
}


def _pivots(arr: np.ndarray, n: int, high: bool) -> np.ndarray:
    """ta.pivothigh/pivotlow(src, n, n): value reported on the CONFIRMING bar
    (pivot bar + n), NaN elsewhere."""
    out = np.full(len(arr), np.nan)
    for i in range(2 * n, len(arr)):
        c = i - n
        v = arr[c]
        win = np.concatenate([arr[c - n:c], arr[c + 1:i + 1]])
        if high and np.all(v > win):
            out[i] = v
        elif not high and np.all(v < win):
            out[i] = v
    return out


def run_gbb(df: pd.DataFrame, params: Optional[dict] = None) -> dict:
    """Run every setup + the trade engine over `df` (5-min OHLCV, several
    sessions, confirmed bars only). Returns the last bar's per-setup state,
    every signal that fired, every simulated trade and the open one."""
    p = {**GBB_DEFAULTS, **(params or {})}
    df = df.reset_index(drop=True)
    n = len(df)
    empty = {"states": {s: "dormant" for s in SETUPS}, "signals": [], "trades": [], "open_trade": None}
    if n < 3:
        return empty

    o = df["open"].to_numpy(float)
    h = df["high"].to_numpy(float)
    l = df["low"].to_numpy(float)
    c = df["close"].to_numpy(float)
    v = df["volume"].to_numpy(float)
    ts = pd.to_datetime(df["date"])

    atr = ind.atr(df["high"], df["low"], df["close"], p["atr_len"]).to_numpy(float)
    e9 = ind.ema(df["close"], 9).to_numpy(float)
    e21 = ind.ema(df["close"], 21).to_numpy(float)
    e50 = ind.ema(df["close"], 50).to_numpy(float)
    rsi = ind.rsi(df["close"], 14).to_numpy(float)
    vol_ma = df["volume"].astype(float).rolling(20).mean().to_numpy(float)
    vwap = ind.session_vwap(df).to_numpy(float)
    ph = _pivots(h, p["pv_len"], True)
    pl = _pivots(l, p["pv_len"], False)

    sess_start = pd.to_datetime(p["session_start"]).time()
    sess_end = pd.to_datetime(p["session_end"]).time()
    in_sess = np.array([sess_start <= t.time() < sess_end for t in ts])
    dates = np.array([t.date() for t in ts])

    def vol_ok(i):
        return p["vol_mult"] <= 0 or np.isnan(v[i]) or np.isnan(vol_ma[i]) or v[i] >= vol_ma[i] * p["vol_mult"]

    # persistent ("var") state
    below_run = above_run = 0
    brt = {"hi_lvl": np.nan, "hi_brk": False, "hi_bar": None, "hi_pend": np.nan,
           "lo_lvl": np.nan, "lo_brk": False, "lo_bar": None, "lo_pend": np.nan}
    last_pl = {"p": np.nan, "r": np.nan, "b": None}
    last_ph = {"p": np.nan, "r": np.nan, "b": None}
    or_h = or_l = np.nan
    or_done = or_fired = False
    or_start = None

    trades: list = []
    signals: list = []
    last_close_bar = -99999
    states = {s: "dormant" for s in SETUPS}

    def busy(brk, bar, i):
        return brk and bar is not None and i - bar <= p["brt_window"]

    for i in range(n):
        ready = not np.isnan(atr[i]) and atr[i] > 0
        bull, bear = c[i] > o[i], c[i] < o[i]
        A = atr[i] if ready else np.nan

        # ---- VWAP reclaim ----
        prev_below, prev_above = below_run, above_run
        vw_valid = not np.isnan(vwap[i])
        cross_up = i > 0 and vw_valid and not np.isnan(vwap[i - 1]) and c[i] > vwap[i] and c[i - 1] <= vwap[i - 1]
        cross_dn = i > 0 and vw_valid and not np.isnan(vwap[i - 1]) and c[i] < vwap[i] and c[i - 1] >= vwap[i - 1]
        if vw_valid:
            below_run = below_run + 1 if c[i] < vwap[i] else 0
            above_run = above_run + 1 if c[i] > vwap[i] else 0
        vw_L = vw_valid and ready and cross_up and prev_below >= p["vwap_away"] and vol_ok(i)
        vw_S = vw_valid and ready and cross_dn and prev_above >= p["vwap_away"] and vol_ok(i)
        vw_F = vw_valid and not vw_L and not vw_S and i > 0 and (
            (below_run >= p["vwap_away"] and c[i] > c[i - 1] and vwap[i] - c[i] < A * 0.4) or
            (above_run >= p["vwap_away"] and c[i] < c[i - 1] and c[i] - vwap[i] < A * 0.4))

        # ---- EMA pullback ----
        trend_up = i >= 3 and e21[i] > e50[i] and e50[i] > e50[i - 3]
        trend_dn = i >= 3 and e21[i] < e50[i] and e50[i] < e50[i - 3]
        lo_w = max(0, i - p["ema_window"])
        touched_up = bool(np.any(l[lo_w:i + 1] <= e21[lo_w:i + 1]))
        touched_dn = bool(np.any(h[lo_w:i + 1] >= e21[lo_w:i + 1]))
        ema_L = ready and i > 0 and trend_up and touched_up and c[i] > e9[i] and bull and c[i] > h[i - 1] and vol_ok(i)
        ema_S = ready and i > 0 and trend_dn and touched_dn and c[i] < e9[i] and bear and c[i] < l[i - 1] and vol_ok(i)
        ema_F = not ema_L and not ema_S and (
            (trend_up and l[i] <= e21[i] and c[i] < e9[i]) or (trend_dn and h[i] >= e21[i] and c[i] > e9[i]))

        # ---- Break and retest ----
        if not np.isnan(ph[i]):
            if busy(brt["hi_brk"], brt["hi_bar"], i):
                brt["hi_pend"] = ph[i]
            else:
                brt.update(hi_lvl=ph[i], hi_brk=False, hi_pend=np.nan)
        if not np.isnan(pl[i]):
            if busy(brt["lo_brk"], brt["lo_bar"], i):
                brt["lo_pend"] = pl[i]
            else:
                brt.update(lo_lvl=pl[i], lo_brk=False, lo_pend=np.nan)
        if not np.isnan(brt["hi_lvl"]) and not brt["hi_brk"] and c[i] > brt["hi_lvl"]:
            brt.update(hi_brk=True, hi_bar=i)
        if not np.isnan(brt["lo_lvl"]) and not brt["lo_brk"] and c[i] < brt["lo_lvl"]:
            brt.update(lo_brk=True, lo_bar=i)
        live_L = busy(brt["hi_brk"], brt["hi_bar"], i) and i > brt["hi_bar"]
        live_S = busy(brt["lo_brk"], brt["lo_bar"], i) and i > brt["lo_bar"]
        brt_L = live_L and ready and l[i] <= brt["hi_lvl"] + A * p["brt_tol"] and c[i] > brt["hi_lvl"] and bull
        brt_S = live_S and ready and h[i] >= brt["lo_lvl"] - A * p["brt_tol"] and c[i] < brt["lo_lvl"] and bear
        brt_L_lvl, brt_S_lvl = brt["hi_lvl"], brt["lo_lvl"]
        if brt_L:
            brt["hi_brk"] = False
        if brt_S:
            brt["lo_brk"] = False
        if not busy(brt["hi_brk"], brt["hi_bar"], i) and not np.isnan(brt["hi_pend"]):
            brt.update(hi_lvl=brt["hi_pend"], hi_brk=False, hi_pend=np.nan)
        if not busy(brt["lo_brk"], brt["lo_bar"], i) and not np.isnan(brt["lo_pend"]):
            brt.update(lo_lvl=brt["lo_pend"], lo_brk=False, lo_pend=np.nan)
        brt_F = (live_L or live_S) and not brt_L and not brt_S

        # ---- Liquidity sweep ----
        sl = p["sweep_len"]
        sw_lo = l[i - sl:i].min() if i >= sl else np.nan
        sw_hi = h[i - sl:i].max() if i >= sl else np.nan
        sw_L = ready and not np.isnan(sw_lo) and l[i] < sw_lo and c[i] > sw_lo and bull and (c[i] - l[i]) > (h[i] - c[i]) and vol_ok(i)
        sw_S = ready and not np.isnan(sw_hi) and h[i] > sw_hi and c[i] < sw_hi and bear and (h[i] - c[i]) > (c[i] - l[i]) and vol_ok(i)
        sw_F = not sw_L and not sw_S and ((not np.isnan(sw_lo) and l[i] < sw_lo) or (not np.isnan(sw_hi) and h[i] > sw_hi))

        # ---- RSI divergence ----
        div_L = div_S = False
        pv = p["pv_len"]
        if not np.isnan(pl[i]):
            cur_r = rsi[i - pv]
            if not np.isnan(last_pl["p"]) and last_pl["b"] is not None and i - last_pl["b"] <= p["div_gap"]:
                div_L = pl[i] < last_pl["p"] and cur_r > last_pl["r"]
            last_pl.update(p=pl[i], r=cur_r, b=i)
        if not np.isnan(ph[i]):
            cur_r = rsi[i - pv]
            if not np.isnan(last_ph["p"]) and last_ph["b"] is not None and i - last_ph["b"] <= p["div_gap"]:
                div_S = ph[i] > last_ph["p"] and cur_r < last_ph["r"]
            last_ph.update(p=ph[i], r=cur_r, b=i)
        div_L, div_S = ready and bool(div_L), ready and bool(div_S)

        # ---- Opening range break ----
        new_sess = in_sess[i] and (i == 0 or not in_sess[i - 1] or dates[i] != dates[i - 1])
        if new_sess:
            or_h, or_l, or_done, or_fired, or_start = h[i], l[i], False, False, ts[i]
        elif in_sess[i] and not or_done:
            if or_start is not None and (ts[i] - or_start).total_seconds() >= p["or_minutes"] * 60:
                or_done = True
            else:
                or_h = max(h[i], or_h) if not np.isnan(or_h) else h[i]
                or_l = min(l[i], or_l) if not np.isnan(or_l) else l[i]
        orb_L = ready and in_sess[i] and or_done and not or_fired and not np.isnan(or_h) and c[i] > or_h
        orb_S = ready and in_sess[i] and or_done and not or_fired and not np.isnan(or_l) and c[i] < or_l
        if orb_L or orb_S:
            or_fired = True
        orb_F = in_sess[i] and or_done and not or_fired

        sig = {
            "VWAP": (vw_L, vw_S, vw_F), "EMA": (ema_L, ema_S, ema_F), "B&R": (brt_L, brt_S, brt_F),
            "SWEEP": (sw_L, sw_S, sw_F), "DIV": (div_L, div_S, False), "ORB": (orb_L, orb_S, orb_F),
        }
        levels = {"B&R": (brt_L_lvl if brt_L else brt_S_lvl), "ORB": (or_h if orb_L else or_l),
                  "SWEEP": (sw_lo if sw_L else sw_hi), "VWAP": vwap[i]}

        # ---- trade engine: manage open trades first (as in the script) ----
        closed_now = False
        if ready:
            for t in trades:
                if t["status"] not in ("open", "TP1", "TP2"):
                    continue
                d = t["dir"]
                hit_stop = l[i] <= t["stop"] if d == 1 else h[i] >= t["stop"]
                hit = [h[i] >= t[k] if d == 1 else l[i] <= t[k] for k in ("t1", "t2", "t3")]
                if hit_stop:
                    t["status"], t["closed_at"] = "stop", ts[i]
                else:
                    if hit[0] and t["stage"] < 1:
                        t["stage"], t["status"] = 1, "TP1"
                    if hit[1] and t["stage"] < 2:
                        t["stage"], t["status"] = 2, "TP2"
                    if hit[2]:
                        t["status"], t["closed_at"] = "TP3", ts[i]
                    elif i - t["open_bar"] >= p["max_bars"]:
                        t["status"], t["closed_at"] = ("expired" if t["stage"] == 0 else t["status"] + " expired"), ts[i]
                if t.get("closed_at") is not None and not t.get("_counted"):
                    t["_counted"] = closed_now = True
        if closed_now:
            last_close_bar = i

        # ---- states + new signals ----
        if ready:
            open_tr = [t for t in trades if t.get("closed_at") is None]
            od = open_tr[-1]["dir"] if open_tr else 0
            for sid in SETUPS:
                L, S, F = sig[sid]
                if i == n - 1:
                    states[sid] = "LONG" if L else ("SHORT" if S else ("forming" if F else "dormant"))
                if not (L or S):
                    continue
                d = 1 if L else -1
                signals.append({"setup": sid, "dir": d, "bar": i, "time": ts[i], "close": float(c[i]), "atr": float(A),
                                "level": None if levels.get(sid) is None or np.isnan(levels[sid]) else float(levels[sid])})
                open_count = len([t for t in trades if t.get("closed_at") is None])
                room = open_count < p["max_open"]
                cool = i - last_close_bar >= p["reentry"]
                dir_ok = (not p["one_way"]) or od == 0 or (L and od == 1) or (S and od == -1)
                if room and cool and dir_ok:
                    risk = A * p["stop_atr"]
                    trades.append({
                        "setup": sid, "dir": d, "open_bar": i, "open_time": ts[i], "entry": float(c[i]),
                        "stop": float(c[i] - d * risk), "t1": float(c[i] + d * risk * p["r1"]),
                        "t2": float(c[i] + d * risk * p["r2"]), "t3": float(c[i] + d * risk * p["r3"]),
                        "stage": 0, "status": "open", "closed_at": None,
                    })
        elif i == n - 1:
            states = {s: "dormant" for s in SETUPS}

    open_trade = next((t for t in reversed(trades) if t.get("closed_at") is None), None)
    return {"states": states, "signals": signals, "trades": trades, "open_trade": open_trade, "n_bars": n}
