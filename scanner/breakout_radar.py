"""
Breakout Radar — 8th dashboard tab.

Built after comparing this dashboard against a commercial F&O screener
("Stock Hunter Breakouts"). That tool showed four things this app didn't
have yet, all against the F&O (derivatives-eligible) universe:

  1. A relative-rotation-style quadrant tag per stock (their labels looked
     like ST/BD/FD/WK) — two independent reads on relative strength vs
     Nifty 50: its LEVEL (is the stock's RS ratio above or below its own
     trend) and its MOMENTUM (is that ratio rising or falling right now).
     Reverse-engineered from the vendor's own CSS class names
     (`early_spark` / `high_gear` / `cold_floor` / `peak_fade`), not from
     any published formula — see compute_rs_quadrant()'s docstring for the
     exact (documented, tunable) definition used here.
  2. A same-day PDH/PDL breach flag with the breach time.
  3. Opening-range-breakout status across FIVE windows at once
     (5/15/30/45/60 min) instead of just one.
  4. A "Money Flow" pair (RVOL + a directional volume-flow ratio, named
     OVS here as a proxy — the vendor never published its formula either).

This is a poll/request-response scanner (not a streaming tick engine), same shape as sector_scanner.py / trending_scanner.py / nday_scanner.py:
click Run Scan (or let it auto-refresh while the tab is open) and it
snapshots current data. PDH/PDL breach time, multi-timeframe ORB, and Money
Flow all need TODAY's intraday candles, so those fields are only meaningful
during/after market hours — outside market hours they come back as None/
"no_intraday_data" and only the RS quadrant (which only needs daily data)
still populates.

Universe defaults to "fno" (config.BREAKOUT_RADAR_UNIVERSE) to match what
was actually being compared against (208 F&O names), not the full NSE
universe — same reasoning as the Intraday Monitor's shortlist cap: a
5-minute-candle fetch per symbol per scan does not scale to 2000+ symbols
on Kite's rate limit.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Optional

import pandas as pd
from tqdm import tqdm

import config
import gbb_setups
import indicators as ind
import market_hours
import sector_constituents
import smart_money_strategy as sms
import universe as universe_mod

# quadrant_code -> (quadrant_name, vendor-style short badge)
# Mapping rationale (see compute_rs_quadrant docstring): RS level x RS
# momentum, matching the four-quadrant rotation a classic RRG chart uses
# (Leading / Improving / Weakening / Lagging), badge letters chosen to
# mirror the ST/BD/FD/WK style seen on the reference screener.
QUADRANT_INFO = {
    "high_gear":  {"badge": "ST", "name": "Leading (RS rising, above trend)"},
    "early_spark": {"badge": "BD", "name": "Improving (RS rising, below trend)"},
    "peak_fade":  {"badge": "FD", "name": "Weakening (RS falling, above trend)"},
    "cold_floor": {"badge": "WK", "name": "Lagging (RS falling, below trend)"},
}


def find_index_instrument(index_instruments: pd.DataFrame, target: str) -> Optional[dict]:
    """Same substring-match approach as sector_scanner.match_sector_indices,
    but for a single index (Nifty 50, used as the RS benchmark). Prefers an
    exact tradingsymbol match, then the shortest name containing `target`
    (avoids e.g. 'NIFTY 50' accidentally matching 'NIFTY 500' first)."""
    if index_instruments is None or index_instruments.empty:
        return None
    target_u = target.upper()
    exact = index_instruments[index_instruments["tradingsymbol"].str.upper() == target_u]
    if not exact.empty:
        row = exact.iloc[0]
        return {"instrument_token": row["instrument_token"], "tradingsymbol": row["tradingsymbol"]}

    names_upper = index_instruments["name"].str.upper().fillna("")
    tsyms_upper = index_instruments["tradingsymbol"].str.upper().fillna("")
    mask = names_upper.str.contains(target_u, regex=False) | tsyms_upper.str.contains(target_u, regex=False)
    candidates = index_instruments[mask]
    if candidates.empty:
        return None
    row = candidates.iloc[(candidates["tradingsymbol"].str.len()).argsort()].iloc[0]
    return {"instrument_token": row["instrument_token"], "tradingsymbol": row["tradingsymbol"]}


def compute_rs_quadrant(stock_daily: pd.DataFrame, nifty_daily: pd.DataFrame) -> Optional[dict]:
    """Relative-strength quadrant, RRG-style.

    RS ratio = stock close / Nifty 50 close, aligned by date (inner join —
    only dates both series actually traded).

    LEVEL: is today's RS ratio above or below its own
    config.BREAKOUT_RADAR_RS_TREND_EMA-period EMA? (above = relatively
    strong right now, below = relatively weak).

    MOMENTUM: % change of the RS ratio itself over the last
    config.BREAKOUT_RADAR_RS_MOMENTUM_LOOKBACK trading days (rising = the
    stock is gaining ground on the index, falling = losing ground),
    independent of whether the stock's own price is up or down that day.

    The two combine into the same four-quadrant rotation a Relative
    Rotation Graph uses:
        level UP   + momentum UP   -> "high_gear"   (Leading)
        level DOWN + momentum UP   -> "early_spark" (Improving)
        level UP   + momentum DOWN -> "peak_fade"   (Weakening)
        level DOWN + momentum DOWN -> "cold_floor"  (Lagging)

    Also returns today's simple relative-strength number
    (stock's 1-day % change minus Nifty's 1-day % change) — this is the
    per-scan sortable "vs Nifty" figure; quadrant/rank use it for context,
    not as the quadrant classification itself (that's level+momentum
    above, a multi-day read, not a single day's excess return)."""
    if stock_daily is None or stock_daily.empty or nifty_daily is None or nifty_daily.empty:
        return None

    merged = pd.merge(
        stock_daily[["date", "close"]].rename(columns={"close": "stock_close"}),
        nifty_daily[["date", "close"]].rename(columns={"close": "nifty_close"}),
        on="date", how="inner",
    ).sort_values("date").reset_index(drop=True)

    min_len = config.BREAKOUT_RADAR_RS_TREND_EMA + config.BREAKOUT_RADAR_RS_MOMENTUM_LOOKBACK + 2
    if len(merged) < min_len:
        return None

    merged["rs"] = merged["stock_close"] / merged["nifty_close"]
    merged["rs_ema"] = ind.ema(merged["rs"], config.BREAKOUT_RADAR_RS_TREND_EMA)

    last = merged.iloc[-1]
    lookback_row = merged.iloc[-1 - config.BREAKOUT_RADAR_RS_MOMENTUM_LOOKBACK]

    if pd.isna(last["rs_ema"]) or lookback_row["rs"] == 0:
        return None

    level_up = bool(last["rs"] > last["rs_ema"])
    rs_momentum_pct = float((last["rs"] - lookback_row["rs"]) / lookback_row["rs"] * 100)
    momentum_up = rs_momentum_pct > 0

    if level_up and momentum_up:
        quadrant = "high_gear"
    elif not level_up and momentum_up:
        quadrant = "early_spark"
    elif level_up and not momentum_up:
        quadrant = "peak_fade"
    else:
        quadrant = "cold_floor"

    prev = merged.iloc[-2] if len(merged) >= 2 else None
    rs_vs_nifty_pct = None
    if prev is not None and prev["stock_close"] and prev["nifty_close"]:
        stock_pct = (last["stock_close"] - prev["stock_close"]) / prev["stock_close"] * 100
        nifty_pct = (last["nifty_close"] - prev["nifty_close"]) / prev["nifty_close"] * 100
        rs_vs_nifty_pct = round(float(stock_pct - nifty_pct), 2)

    info = QUADRANT_INFO[quadrant]
    return {
        "quadrant": quadrant,
        "quadrant_badge": info["badge"],
        "quadrant_name": info["name"],
        "rs_level_above_trend": level_up,
        "rs_momentum_pct": round(rs_momentum_pct, 2),
        "rs_vs_nifty_pct": rs_vs_nifty_pct,
    }


_EMPTY_OHLCV = ["date", "open", "high", "low", "close", "volume"]


def _intraday_with_warmup(kite_client, token, symbol, today: date):
    """ONE 5-min fetch per symbol, returning (today_only, with_warmup).

    with_warmup starts config.BREAKOUT_RADAR_EMA_WARMUP_DAYS calendar days
    back so EMA 9/21/50 are already settled at 09:15 (EMA50 on today's bars
    alone wouldn't be usable until ~13:25). today_only is the same frame
    sliced to today — what PDH/PDL, ORB and Money Flow always used. Both are
    empty (not an error) before today's first candle forms."""
    session_open = datetime.combine(today, datetime.min.time()).replace(hour=9, minute=15)
    to_dt = datetime.now()
    if to_dt <= session_open:
        empty = pd.DataFrame(columns=_EMPTY_OHLCV)
        return empty, empty
    from_dt = datetime.combine(
        today - timedelta(days=config.BREAKOUT_RADAR_EMA_WARMUP_DAYS), datetime.min.time()
    )
    full = kite_client.get_history(
        token, symbol, config.BREAKOUT_RADAR_INTRADAY_INTERVAL, from_dt, to_dt
    )
    if full is None or full.empty:
        empty = pd.DataFrame(columns=_EMPTY_OHLCV)
        return empty, empty
    full = full.sort_values("date").reset_index(drop=True)
    today_only = full[full["date"] >= session_open].reset_index(drop=True)
    return today_only, full


def _bars_since(mask: pd.Series) -> Optional[int]:
    """Bars since `mask` was last True (0 = the latest bar), None if never."""
    hits = mask.to_numpy().nonzero()[0]
    return int(len(mask) - 1 - hits[-1]) if len(hits) else None


def _sgn(x: float) -> int:
    return 1 if x > 0 else (-1 if x < 0 else 0)


def _confirmed_bars(full: pd.DataFrame, bar_minutes: int = 5) -> pd.DataFrame:
    """Drop a still-forming last candle (the GBB script only acts on
    confirmed bars: `ready = barstate.isconfirmed`)."""
    if full is None or full.empty:
        return full
    last_start = pd.to_datetime(full["date"].iloc[-1])
    if last_start + timedelta(minutes=bar_minutes) > datetime.now():
        return full.iloc[:-1].reset_index(drop=True)
    return full


def _fmt_time(ts, today: date) -> str:
    ts = pd.to_datetime(ts)
    return ts.strftime("%H:%M") if ts.date() == today else ts.strftime("%d %b %H:%M")


def compute_intraday_momentum(full: pd.DataFrame, today_only: pd.DataFrame) -> dict:
    """Intraday momentum on 5-min candles, built on the user's reference
    TradingView script "Setup Scanner [GBB]" (ported in gbb_setups.py with
    its own definitions and default inputs) plus VWAP/EMA 9/21/50 context.

    Five components, each in -1..+1 (+ = bullish), weighted by
    config.BREAKOUT_RADAR_IM_WEIGHTS into a signed -100..+100 `im_score`:

      gbb_setups  GBB signals that fired today in the last
                  GBB_FRESH_BARS confirmed bars, each worth its
                  config.BREAKOUT_RADAR_GBB_SETUP_WEIGHTS weight times a
                  recency factor (1.0 on the latest bar, fading to 0.5 at
                  the edge of the window), long +, short -, clipped to +-1.
                  When the ported GBB trade engine holds an open trade,
                  its direction counts at least +-0.5 (+-1 once TP1 hit),
                  so a working setup isn't forgotten after 30 minutes.
      vwap        side of session VWAP (HLC3, ta.vwap) + how well today's
                  closes held that side (share above minus below).
      ema_trend   GBB's own trend test (EMA21 vs EMA50 and EMA50 vs
                  EMA50[3]) 0.6 + close vs EMA9 0.2 + EMA9 vs EMA21 0.2.
      crossover   last EMA9/21 cross: full weight if within
                  EMA_CROSS_RECENT_BARS, half weight if older.
      volume      GBB's volOk test (bar volume vs SMA20 x volMult) on the
                  last confirmed bar: the excess over 1x (capped at 2x),
                  in the direction the other components point.

    Direction: >= IM_DIRECTION_MIN bullish, <= -MIN bearish. "Strong"
    additionally needs |score| >= IM_STRONG_MIN, the GBB EMA trend and
    price on the matching side of VWAP.

    Trade plan: the GBB engine's open trade (or, if none, the latest
    signal today) with the script's levels: stop = entry -+ 1.2 x ATR(14),
    TP1/TP2/TP3 = 1R/2R/3R, and its status (open / TP1 / TP2 / TP3 / stop
    / expired)."""
    out = {
        "im_score": None, "im_direction": None, "im_strong": False,
        "vwap": None, "vwap_side": None, "vwap_dist_pct": None, "vwap_extended": False,
        "ema9": None, "ema21": None, "ema50": None, "ema_stack": None,
        "ema_cross": None, "ema_cross_time": None, "ema_cross_bars_ago": None,
        "im_vol_ratio": None, "im_components": None,
        "gbb_states": None, "gbb_signals": [], "gbb_long": False, "gbb_short": False,
        "gbb_trade": None,
    }
    full = _confirmed_bars(full)
    if full is None or full.empty or today_only is None or today_only.empty or len(full) < 55:
        return out
    today = pd.to_datetime(today_only["date"].iloc[0]).date()
    df = full.reset_index(drop=True)
    is_today = pd.to_datetime(df["date"]).dt.date == today
    n_today = int(is_today.sum())
    if n_today < 2:
        return out

    w = config.BREAKOUT_RADAR_IM_WEIGHTS
    gbb = gbb_setups.run_gbb(df, getattr(config, "BREAKOUT_RADAR_GBB", None))
    close = df["close"]
    e9, e21, e50 = ind.ema(close, 9), ind.ema(close, 21), ind.ema(close, 50)
    atr_s = ind.atr(df["high"], df["low"], close, 14)
    vol = df["volume"].astype(float)
    vol_sma = vol.rolling(20).mean()

    t = df[is_today]
    vwap = ind.session_vwap(t)
    px = float(close.iloc[-1])
    atr_v = float(atr_s.iloc[-1]) if pd.notna(atr_s.iloc[-1]) else None
    vw = float(vwap.iloc[-1]) if pd.notna(vwap.iloc[-1]) else None
    E9, E21, E50 = float(e9.iloc[-1]), float(e21.iloc[-1]), float(e50.iloc[-1])
    last = len(df) - 1

    # --- GBB setups ---------------------------------------------------------
    fresh = config.BREAKOUT_RADAR_GBB_FRESH_BARS
    sw = config.BREAKOUT_RADAR_GBB_SETUP_WEIGHTS
    gbb_c = 0.0
    recent = []
    for s in gbb["signals"]:
        age = last - s["bar"]
        if pd.to_datetime(s["time"]).date() != today:
            continue
        recent.append(s)
        if age < fresh:
            gbb_c += s["dir"] * sw.get(s["setup"], 1.0) * (1.0 - 0.5 * age / max(1, fresh - 1))
    tr = gbb["open_trade"]
    if tr is not None:
        d, floor = tr["dir"], (1.0 if tr["stage"] >= 1 else 0.5)
        if d * gbb_c >= 0:
            gbb_c = d * max(floor, abs(gbb_c))   # open trade keeps at least its floor
        else:
            gbb_c += d * floor                   # fresh opposite signals net against it
    gbb_c = _clip(gbb_c)

    out["gbb_states"] = gbb["states"]
    # "GBB long/short active": a fresh signal, or the engine's trade still open.
    out["gbb_long"] = bool((tr is not None and tr["dir"] == 1) or any(
        s["dir"] == 1 and last - s["bar"] < fresh for s in recent))
    out["gbb_short"] = bool((tr is not None and tr["dir"] == -1) or any(
        s["dir"] == -1 and last - s["bar"] < fresh for s in recent))
    gp = {**gbb_setups.GBB_DEFAULTS, **(getattr(config, "BREAKOUT_RADAR_GBB", None) or {})}
    out["gbb_signals"] = [{
        "setup": s["setup"], "dir": "long" if s["dir"] == 1 else "short",
        "time": _fmt_time(s["time"], today), "bars_ago": last - s["bar"],
        "close": round(s["close"], 2),
        # the script's plan from THIS signal's bar: stop 1.2 ATR, 1R/2R/3R
        "entry": round(s["close"], 2),
        "stop": round(s["close"] - s["dir"] * s["atr"] * gp["stop_atr"], 2),
        "t1": round(s["close"] + s["dir"] * s["atr"] * gp["stop_atr"] * gp["r1"], 2),
        "t2": round(s["close"] + s["dir"] * s["atr"] * gp["stop_atr"] * gp["r2"], 2),
        "t3": round(s["close"] + s["dir"] * s["atr"] * gp["stop_atr"] * gp["r3"], 2),
    } for s in recent[-6:]]
    trade = tr or (next((x for x in reversed(gbb["trades"])
                         if pd.to_datetime(x["open_time"]).date() == today), None))
    if trade is not None:
        out["gbb_trade"] = {
            "setup": trade["setup"], "dir": "long" if trade["dir"] == 1 else "short",
            "time": _fmt_time(trade["open_time"], today),
            "entry": round(trade["entry"], 2), "stop": round(trade["stop"], 2),
            "t1": round(trade["t1"], 2), "t2": round(trade["t2"], 2), "t3": round(trade["t3"], 2),
            "status": trade["status"], "open": trade.get("closed_at") is None,
        }

    # --- VWAP context ---------------------------------------------------------
    vwap_c = 0.0
    if vw:
        side = _sgn(px - vw)
        c_t = t["close"]
        hold = (int((c_t > vwap).sum()) - int((c_t < vwap).sum())) / max(1, n_today)
        vwap_c = 0.5 * side + 0.5 * hold
        out["vwap"] = round(vw, 2)
        out["vwap_side"] = "above" if side > 0 else ("below" if side < 0 else "at")
        out["vwap_dist_pct"] = round((px - vw) / vw * 100, 2)
        if atr_v:
            out["vwap_extended"] = bool(abs(px - vw) > config.BREAKOUT_RADAR_VWAP_EXTENDED_ATR * atr_v)

    # --- EMA trend (GBB definition) -------------------------------------------
    gbb_up = E21 > E50 and E50 > float(e50.iloc[-4])
    gbb_dn = E21 < E50 and E50 < float(e50.iloc[-4])
    ema_c = 0.6 * (1 if gbb_up else (-1 if gbb_dn else 0)) + 0.2 * _sgn(px - E9) + 0.2 * _sgn(E9 - E21)
    out.update({"ema9": round(E9, 2), "ema21": round(E21, 2), "ema50": round(E50, 2)})
    out["ema_stack"] = "bullish" if gbb_up else ("bearish" if gbb_dn else "mixed")

    # --- EMA 9/21 crossover -----------------------------------------------------
    diff = e9 - e21
    up_ago = _bars_since((diff > 0) & (diff.shift(1) <= 0))
    dn_ago = _bars_since((diff < 0) & (diff.shift(1) >= 0))
    cross_c = 0.0
    cross_dir = cross_ago = None
    if up_ago is not None and (dn_ago is None or up_ago < dn_ago):
        cross_dir, cross_ago = "bullish", up_ago
    elif dn_ago is not None:
        cross_dir, cross_ago = "bearish", dn_ago
    if cross_dir:
        sign = 1 if cross_dir == "bullish" else -1
        cross_c = sign * (1.0 if cross_ago <= config.BREAKOUT_RADAR_EMA_CROSS_RECENT_BARS else 0.5)
        out["ema_cross"], out["ema_cross_bars_ago"] = cross_dir, cross_ago
        out["ema_cross_time"] = _fmt_time(df["date"].iloc[last - cross_ago], today)
    elif _sgn(E9 - E21):
        cross_c = 0.5 * _sgn(E9 - E21)

    # --- Volume (GBB volOk) -----------------------------------------------------
    vol_ratio = float(vol.iloc[-1] / vol_sma.iloc[-1]) if pd.notna(vol_sma.iloc[-1]) and vol_sma.iloc[-1] > 0 else None
    directional = (w["gbb_setups"] * gbb_c + w["vwap"] * vwap_c
                   + w["ema_trend"] * ema_c + w["crossover"] * cross_c)
    vol_c = 0.0
    if vol_ratio is not None:
        out["im_vol_ratio"] = round(vol_ratio, 2)
        vol_c = _sgn(directional) * _clip(vol_ratio - 1.0, 0.0, 1.0)

    score = int(round(_clip(directional + w["volume"] * vol_c) * 100))
    out["im_score"] = score
    out["im_components"] = {
        "gbb_setups": round(gbb_c, 2), "vwap": round(vwap_c, 2), "ema_trend": round(ema_c, 2),
        "crossover": round(cross_c, 2), "volume": round(vol_c, 2),
    }
    if score >= config.BREAKOUT_RADAR_IM_DIRECTION_MIN:
        out["im_direction"] = "bullish"
    elif score <= -config.BREAKOUT_RADAR_IM_DIRECTION_MIN:
        out["im_direction"] = "bearish"
    else:
        out["im_direction"] = "neutral"
    out["im_strong"] = bool(
        abs(score) >= config.BREAKOUT_RADAR_IM_STRONG_MIN
        and out["ema_stack"] == out["im_direction"]
        and out["vwap_side"] == ("above" if out["im_direction"] == "bullish" else "below")
    )
    return out


def compute_pdh_pdl(stock_daily: pd.DataFrame, intraday: pd.DataFrame, today: date) -> dict:
    """Previous trading day's high/low, plus the first 5-min bar (if any)
    where today's price crossed each — same "PDH 09:20 / PDL 11:20" idea
    as the reference screener."""
    out = {"pdh": None, "pdl": None, "pdh_breach_time": None, "pdl_breach_time": None}
    if stock_daily is None or stock_daily.empty:
        return out

    is_today_row = bool(len(stock_daily) and stock_daily.iloc[-1]["date"].date() == today)
    prev_row = stock_daily.iloc[-2] if is_today_row and len(stock_daily) >= 2 else stock_daily.iloc[-1]
    out["pdh"] = round(float(prev_row["high"]), 2)
    out["pdl"] = round(float(prev_row["low"]), 2)

    if intraday is None or intraday.empty:
        return out

    up_breach = intraday[intraday["high"] >= out["pdh"]]
    down_breach = intraday[intraday["low"] <= out["pdl"]]
    if not up_breach.empty:
        out["pdh_breach_time"] = pd.to_datetime(up_breach.iloc[0]["date"]).strftime("%H:%M")
    if not down_breach.empty:
        out["pdl_breach_time"] = pd.to_datetime(down_breach.iloc[0]["date"]).strftime("%H:%M")
    return out


def compute_multi_orb(intraday: pd.DataFrame, windows=None) -> dict:
    """Opening-range-breakout status for every window in `windows` at once,
    from the same 5-min candle series (each window's opening range is
    simply its first window/5 bars). Direction is whichever side (up/down)
    was crossed first after the opening range, matching a single ORB
    engine's semantics — a symbol can't be both."""
    windows = windows or config.BREAKOUT_RADAR_ORB_WINDOWS
    out = {}
    if intraday is None or intraday.empty:
        for w in windows:
            out[str(w)] = {"status": "no_intraday_data"}
        return out

    bar_minutes = 5  # config.BREAKOUT_RADAR_INTRADAY_INTERVAL is "5minute"
    for w in windows:
        n_bars = max(1, w // bar_minutes)
        if len(intraday) <= n_bars:
            out[str(w)] = {"status": "not_yet"}
            continue
        opening = intraday.iloc[:n_bars]
        after = intraday.iloc[n_bars:]
        orb_high = float(opening["high"].max())
        orb_low = float(opening["low"].min())

        up_hits = after[after["close"] > orb_high]
        down_hits = after[after["close"] < orb_low]
        up_time = up_hits.iloc[0]["date"] if not up_hits.empty else None
        down_time = down_hits.iloc[0]["date"] if not down_hits.empty else None

        if up_time is not None and (down_time is None or up_time <= down_time):
            direction, when = "up", up_time
        elif down_time is not None:
            direction, when = "down", down_time
        else:
            direction, when = None, None

        out[str(w)] = {
            "status": "breakout" if direction else "inside_range",
            "direction": direction,
            "breakout_time": pd.to_datetime(when).strftime("%H:%M") if when is not None else None,
            "orb_high": round(orb_high, 2),
            "orb_low": round(orb_low, 2),
        }
    return out


def compute_money_flow(intraday: pd.DataFrame, avg_daily_volume: Optional[float]) -> dict:
    """RVOL: today's volume-so-far vs the average full-day volume, scaled
    by how much of the session has elapsed (so 10:00am isn't unfairly
    compared to a full day's average). OVS ("volume swing" — no published
    reference formula from the vendor being compared against, this is our
    own proxy): ratio of volume traded on up-close 5-min bars to volume on
    down-close bars today, i.e. how lopsided today's volume has been
    towards buying vs selling pressure."""
    out = {"volume_today": None, "rvol": None, "ovs": None}
    if intraday is None or intraday.empty:
        return out

    volume_today = float(intraday["volume"].sum())
    out["volume_today"] = int(volume_today)

    up_vol = float(intraday.loc[intraday["close"] >= intraday["open"], "volume"].sum())
    down_vol = float(intraday.loc[intraday["close"] < intraday["open"], "volume"].sum())
    if down_vol > 0:
        out["ovs"] = round(up_vol / down_vol, 2)
    elif up_vol > 0:
        out["ovs"] = None  # all one-sided with zero opposing volume — not a meaningful ratio

    now = datetime.now()
    session_start = now.replace(hour=9, minute=15, second=0, microsecond=0)
    elapsed_min = max(0.0, min((now - session_start).total_seconds() / 60.0, 375.0))
    fraction = elapsed_min / 375.0
    if avg_daily_volume and fraction > 0.02:
        out["rvol"] = round(volume_today / (avg_daily_volume * fraction), 2)
    return out


def compute_mtf_trend_and_plan(kite_client, token, symbol: str, today: date) -> dict:
    """Multi-timeframe trend read: 15m, 30m, 1h, each EMA20+VWAP trend
    (same sms._trend_series used by the live Smart Money strategy), ±1/0.
    "Strong" means all three agree — only then do we hand back a trade
    plan at all (per the requirement: list every stock's trend, but only
    act on the ones strong across 15m/30m/1h).

    30m/1h are resampled from the SAME 15m fetch (sms._resample_ohlcv) —
    one intraday fetch per symbol, not three — matching how weekly is
    already resampled from daily elsewhere in this codebase.

    When strong, the trade plan (entry/stop/target) is the exact same ATR
    math the live Smart Money BUY/SELL gates use
    (config.SMART_MONEY_SL_ATR_MULT / TP_ATR_MULT), computed on the 15m
    frame: entry = latest 15m close, stop/target = entry ∓ ATR(14)*mult.

    Also returns structure_buy/structure_sell — a confirmed bullish/bearish
    BOS or CHoCH in the recent lookback, computed off this SAME 15m fetch
    (sms._pivot_levels / sms._structure_flags, same definitions the live
    Smart Money gates use) — no extra API call. This is independent of
    strong_trend (computed even when the three timeframes disagree) since
    it feeds compute_strength_confidence() below for every row, not just
    the strong-trend ones."""
    out = {
        "trend_15m": 0, "trend_30m": 0, "trend_60m": 0,
        "strong_trend": False, "trend_direction": None,
        "smart_entry": None, "smart_stop": None, "smart_target": None,
        "structure_buy": False, "structure_sell": False,
    }
    from_dt = datetime.combine(today - timedelta(days=config.BREAKOUT_RADAR_MTF_LOOKBACK_DAYS), datetime.min.time())
    to_dt = datetime.now()
    df15 = kite_client.get_history(token, symbol, config.BREAKOUT_RADAR_MTF_INTERVAL, from_dt, to_dt)
    if df15 is None or df15.empty or len(df15) < 30:
        return out

    df30 = sms._resample_ohlcv(df15, "30min")
    df60 = sms._resample_ohlcv(df15, "60min")

    trend_15 = sms._trend_series(df15)
    trend_30 = sms._trend_series(df30)
    trend_60 = sms._trend_series(df60)
    out["trend_15m"] = int(trend_15.iloc[-1]) if len(trend_15) else 0
    out["trend_30m"] = int(trend_30.iloc[-1]) if len(trend_30) else 0
    out["trend_60m"] = int(trend_60.iloc[-1]) if len(trend_60) else 0

    last_high, last_low = sms._pivot_levels(df15["high"], df15["low"], config.SMART_MONEY_PIVOT_LENGTH)
    choch_buy, choch_sell, bos_buy, bos_sell = sms._structure_flags(df15, last_high, last_low)
    structure_lookback = config.SMART_MONEY_STRUCTURE_LOOKBACK
    out["structure_buy"] = bool((choch_buy | bos_buy).iloc[-structure_lookback:].any())
    out["structure_sell"] = bool((choch_sell | bos_sell).iloc[-structure_lookback:].any())

    votes = {out["trend_15m"], out["trend_30m"], out["trend_60m"]}
    if votes == {1}:
        out["strong_trend"] = True
        out["trend_direction"] = "bullish"
    elif votes == {-1}:
        out["strong_trend"] = True
        out["trend_direction"] = "bearish"
    if not out["strong_trend"]:
        return out

    atr_s = ind.atr(df15["high"], df15["low"], df15["close"], 14)
    atr_val = float(atr_s.iloc[-1]) if pd.notna(atr_s.iloc[-1]) else None
    entry = float(df15["close"].iloc[-1])
    if atr_val and atr_val > 0:
        sl_mult = config.SMART_MONEY_SL_ATR_MULT
        tp_mult = config.SMART_MONEY_TP_ATR_MULT
        if out["trend_direction"] == "bullish":
            stop = entry - sl_mult * atr_val
            target = entry + tp_mult * atr_val
        else:
            stop = entry + sl_mult * atr_val
            target = entry - tp_mult * atr_val
        out["smart_entry"] = round(entry, 2)
        out["smart_stop"] = round(stop, 2)
        out["smart_target"] = round(target, 2)
    return out


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def compute_strength_confidence(
    mtf: dict, pct_change_1d: Optional[float], ovs: Optional[float],
    im: Optional[dict] = None,
) -> dict:
    """A Strength (-100..+100) and Confidence (0-100%) read per stock, in
    the same spirit as the "Smart Money Structure" TradingView indicator's
    panel the user compared this against — this is OUR OWN formula, not a
    port of that Pine script's exact math (we don't have its source, only
    its displayed numbers), built entirely from data this scan already has
    in hand (no extra API calls beyond what compute_mtf_trend_and_plan and
    compute_money_flow already fetch):

      trend       (weight config.BREAKOUT_RADAR_STRENGTH_WEIGHTS['trend']):
                  15m/30m/1h trend votes (-1/0/+1), higher timeframes
                  weighted more (1x / 1.5x / 2x) — the same EMA20+VWAP read
                  the live Smart Money strategy itself uses.
      momentum    (weight ['momentum']): today's % change, scaled so a
                  config.BREAKOUT_RADAR_MOMENTUM_CAP_PCT move maxes it out.
      volume_flow (weight ['volume_flow']): OVS (today's up-close vs
                  down-close 5-min volume ratio) squashed via
                  (ovs-1)/(ovs+1) so a lopsided tape pushes this toward ±1
                  without an extreme ratio blowing the scale up.
      structure   (weight ['structure']): a confirmed bullish/bearish BOS
                  or CHoCH in the recent lookback, +1 / -1 / 0.
      intraday    (weight ['intraday']): the 5-min GBB setups + VWAP + EMA 9/21/50
                  momentum score from compute_intraday_momentum(), /100.

    Strength = 100 * the weighted sum of those five components (each
    already in -1..1). Sign = direction, magnitude = conviction.

    Confidence measures AGREEMENT, not magnitude: of the up-to-8 individual
    votes (15m, 30m, 1h trend + momentum + volume_flow + structure + VWAP
    side + EMA 9/21/50 stack, each reduced to -1/0/+1), what fraction of the ones that actually took a
    side agree with Strength's overall sign — scaled down further when few
    of the 6 took a side at all, so one lone agreeing signal doesn't read
    as high confidence. Floors at 50% when Strength itself is flat (0) or
    nothing took a side.

    This is a transparent scoring tool, not a buy/sell recommendation —
    it's meant to help rank an already-filtered list, same as Strength/
    Confidence on the Pine panel are a ranking aid, not an order."""
    weights = config.BREAKOUT_RADAR_STRENGTH_WEIGHTS
    cap = config.BREAKOUT_RADAR_MOMENTUM_CAP_PCT

    t15, t30, t60 = mtf.get("trend_15m", 0), mtf.get("trend_30m", 0), mtf.get("trend_60m", 0)
    trend_component = _clip((t15 * 1 + t30 * 1.5 + t60 * 2) / (1 + 1.5 + 2))

    momentum_component = _clip(pct_change_1d / cap) if (pct_change_1d is not None and cap) else 0.0

    volume_component = _clip((ovs - 1) / (ovs + 1)) if (ovs is not None and ovs >= 0) else 0.0

    structure_component = 1.0 if mtf.get("structure_buy") else (-1.0 if mtf.get("structure_sell") else 0.0)

    im = im or {}
    intraday_component = _clip(im["im_score"] / 100.0) if im.get("im_score") is not None else 0.0
    vwap_vote = {"above": 1, "below": -1}.get(im.get("vwap_side"), 0)
    stack_vote = {"bullish": 1, "bearish": -1}.get(im.get("ema_stack"), 0)

    strength_raw = (
        weights["trend"] * trend_component
        + weights["momentum"] * momentum_component
        + weights["volume_flow"] * volume_component
        + weights["structure"] * structure_component
        + weights.get("intraday", 0.0) * intraday_component
    )
    strength = round(_clip(strength_raw) * 100, 0)
    overall_sign = 1 if strength > 0 else (-1 if strength < 0 else 0)

    def _sign(x, deadzone=0.05):
        return 1 if x > deadzone else (-1 if x < -deadzone else 0)

    votes = [
        _sign(t15), _sign(t30), _sign(t60),
        _sign(momentum_component), _sign(volume_component), _sign(structure_component),
        vwap_vote, stack_vote,
    ]
    active = [v for v in votes if v != 0]
    if overall_sign == 0 or not active:
        confidence = 50.0
    else:
        agree_frac = sum(1 for v in active if v == overall_sign) / len(active)
        coverage_frac = len(active) / len(votes)
        confidence = round(50 + 50 * agree_frac * coverage_frac, 1)

    return {
        "strength": strength,
        "strength_direction": "bullish" if strength > 0 else ("bearish" if strength < 0 else "neutral"),
        "confidence_pct": confidence,
    }


def send_radar_alerts(results: list, mode: str) -> int:
    """Telegram alerts for the Breakout Radar page ONLY. Called at the end of
    every scan (so the background rescan loop alerts with the tab closed).
    Market hours only, only for config.BREAKOUT_RADAR_UNIVERSE, each (stock,
    setup, direction) once per day via the persistent alert_dedup file.
    Returns the number of messages sent."""
    if not config.BREAKOUT_RADAR_SEND_TELEGRAM or not market_hours.is_market_open():
        return 0
    try:
        if mode != universe_mod.normalize_nifty_mode(config.BREAKOUT_RADAR_UNIVERSE or "fno"):
            return 0
    except Exception:
        return 0
    import alert_dedup
    import telegram_alerts

    day = date.today().isoformat()
    setups = set(config.BREAKOUT_RADAR_ALERT_SETUPS)
    max_age = config.BREAKOUT_RADAR_ALERT_MAX_BARS_AGO
    todo = []
    for r in results:
        d = r.get("im_direction")
        for sg in r.get("gbb_signals") or []:
            if sg["setup"] not in setups or sg["bars_ago"] > max_age:
                continue
            want = "bullish" if sg["dir"] == "long" else "bearish"
            if d is not None and d not in (want, "neutral"):
                continue    # intraday VWAP/EMA read fights the signal
            todo.append((abs(r.get("im_score") or 0), f"radar:{day}:{r['symbol']}:{sg['setup']}:{sg['dir']}", r, sg, "setup"))
        if config.BREAKOUT_RADAR_ALERT_ON_STRONG and r.get("im_strong") and d in ("bullish", "bearish"):
            todo.append((abs(r.get("im_score") or 0), f"radar:{day}:{r['symbol']}:strong:{d}", r, None, "strong"))
    todo.sort(key=lambda t: -t[0])
    sent = 0
    for _, key, r, sg, kind in todo:
        if sent >= config.BREAKOUT_RADAR_ALERT_MAX_PER_SCAN:
            break
        if alert_dedup.already_alerted(key):
            continue
        try:
            ok = telegram_alerts.send_telegram_message(
                telegram_alerts.format_breakout_radar_alert(r, sg, kind), bypass_pause=True)
        except Exception as e:
            print(f"  [warn] breakout-radar telegram alert failed for {r['symbol']}: {e}")
            ok = False
        if ok:                      # a failed send stays un-deduped and retries next scan
            alert_dedup.mark_alerted(key)
            sent += 1
    if sent:
        print(f"Breakout Radar: sent {sent} Telegram alert(s)")
    return sent


def _rank_top_picks(results: list, max_picks: int) -> list:
    """The "Top Picks" shortlist: Strong-Trend-only (15m/30m/1h all agree)
    is a hard gate first — same discipline as "only act on names aligned
    across every timeframe you look at" — then ranked by conviction
    (|Strength| first, Confidence as the tiebreaker), then de-duplicated
    one-per-sector (via sector_constituents.build_symbol_sector_map) so two
    names riding the same sector-wide move don't both take a slot — e.g.
    GAIL and OIL both showing up is one trade (oil & gas), not two.

    This is a ranking/filtering tool to narrow a long list down to what's
    actually worth looking at, not a recommendation to buy or sell
    anything — position sizing, liquidity and timing are still on the
    trader."""
    # Intraday veto: a 15m/30m/1h trend the 5-min VWAP/EMA read is actively
    # fighting (bullish trend, bearish intraday momentum or vice versa) is
    # dropped; a neutral intraday read is allowed through.
    opposite = {"bullish": "bearish", "bearish": "bullish"}
    candidates = [r for r in results if r.get("strong_trend") and r.get("strength") is not None
                  and r.get("im_direction") != opposite.get(r.get("trend_direction"))]
    candidates.sort(key=lambda r: (abs(r["strength"]), bool(r.get("im_strong")),
                                   r.get("confidence_pct", 0)), reverse=True)

    picks = []
    seen_sectors = set()
    for r in candidates:
        sector = r.get("sector")
        if sector and sector in seen_sectors:
            continue
        picks.append(r)
        if sector:
            seen_sectors.add(sector)
        if len(picks) >= max_picks:
            break
    return picks


def _nearest_expiry(opts: pd.DataFrame):
    """Nearest expiry that hasn't passed yet. Returns None (never an expired
    contract) when the dump has nothing upcoming — the old fallback to the
    LAST expiry silently picked an already-expired month (e.g. NOV in DEC)
    whenever the cached NFO dump was stale."""
    today_ts = pd.Timestamp.now().normalize()
    expiries = sorted(pd.to_datetime(opts["expiry"]).unique())
    upcoming = [e for e in expiries if e >= today_ts]
    return upcoming[0] if upcoming else None


_INDEX_OPTION_NAMES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX"}


def _monthly_stock_expiry(day: pd.Timestamp) -> pd.Timestamp:
    """NSE stock F&O monthly expiry: last Tuesday of the month (since Sept
    2025), the next month's once this month's has passed. Exchange holidays
    can move it a day earlier; the contract name (YYMON) is unaffected."""
    def last_tuesday(y, m):
        last = (pd.Timestamp(year=y, month=m, day=1) + pd.offsets.MonthEnd(0)).normalize()
        return last - pd.Timedelta(days=(last.weekday() - 1) % 7)
    e = last_tuesday(day.year, day.month)
    if e < day.normalize():
        nxt = day.normalize() + pd.offsets.MonthBegin(1)
        e = last_tuesday(nxt.year, nxt.month)
    return e


def _roll_forward_stock_options(opts: pd.DataFrame, today_ts: pd.Timestamp) -> Optional[pd.DataFrame]:
    """Estimated current-month stock option contracts from an out-of-date
    NFO dump (lot size + strike step per stock carried over, strike grid
    widened so a stock that moved still gets its ATM strike). Rows are
    marked synthetic=True: fine for the label, never quoted on Kite."""
    try:
        o = opts[~opts["name"].isin(_INDEX_OPTION_NAMES)]
        if o.empty:
            return None
        exp = _monthly_stock_expiry(today_ts)
        mon = exp.strftime("%y") + exp.strftime("%b").upper()
        rows = []
        for name, g in o.groupby("name"):
            g = g[g["expiry"] == g["expiry"].max()]
            ks = sorted(set(float(k) for k in g["strike"] if pd.notna(k) and k > 0))
            if len(ks) < 2:
                continue
            diffs = pd.Series(ks).diff().dropna()
            step = float(diffs[diffs > 0].mode().iloc[0]) if (diffs > 0).any() else None
            if not step:
                continue
            lot = g["lot_size"].dropna().iloc[-1] if "lot_size" in g and g["lot_size"].notna().any() else None
            lo, hi = max(step, ks[0] - 40 * step), ks[-1] + 40 * step
            n = int(round((hi - lo) / step))
            for i in range(n + 1):
                k = round(lo + i * step, 2)
                ks_txt = f"{k:g}"
                for t in ("CE", "PE"):
                    rows.append({"instrument_token": None, "tradingsymbol": f"{name}{mon}{ks_txt}{t}",
                                 "name": name, "expiry": exp, "strike": k, "lot_size": lot,
                                 "instrument_type": t, "segment": "NFO-OPT", "synthetic": True})
        return pd.DataFrame(rows) if rows else None
    except Exception as e:
        print(f"  [warn] breakout-radar: could not roll NFO contracts forward ({e})")
        return None


def load_nfo_options(kite_client) -> Optional[pd.DataFrame]:
    """NFO option rows, loaded once per scan. If the cached instrument dump
    has no unexpired stock option left (stale cache file), force a fresh
    download from Kite so the label shows the current month's contract."""
    try:
        nfo = kite_client.get_nfo_instruments()
        today_ts = pd.Timestamp.now().normalize()

        def _has_current_stock_opts(df):
            o = df[df["segment"] == "NFO-OPT"]
            # Index names (NIFTY/BANKNIFTY...) carry far-dated expiries; look at
            # stock options only so a stale dump is still caught.
            o = o[~o["name"].isin(["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"])]
            return (not o.empty) and (pd.to_datetime(o["expiry"]) >= today_ts).any()

        if not _has_current_stock_opts(nfo) and hasattr(kite_client, "kite"):
            print("  [info] breakout-radar: cached NFO dump has no unexpired stock options — refreshing from Kite")
            try:
                nfo = kite_client.get_nfo_instruments(force_refresh=True)
            except Exception as e:
                print(f"  [warn] breakout-radar: NFO refresh from Kite failed ({e})")
        opts = nfo[nfo["segment"] == "NFO-OPT"].copy()
        opts["expiry"] = pd.to_datetime(opts["expiry"])
        if not _has_current_stock_opts(nfo):
            # Yahoo source (or Kite refresh failed): no current dump to read,
            # so roll the last known contracts forward to this month's expiry.
            rolled = _roll_forward_stock_options(opts, today_ts)
            if rolled is not None and not rolled.empty:
                print(f"  [info] breakout-radar: NFO dump is out of date — option labels estimated for "
                      f"{rolled['expiry'].iloc[0]:%d %b %Y} expiry (log in to Kite to refresh the contract list)")
                return rolled
        return opts
    except Exception as e:
        print(f"  [warn] breakout-radar: NFO instruments unavailable ({e}) — no option labels this scan")
        return None


def suggest_option_strike(kite_client, symbol: str, ref_price: float, direction: str,
                          nfo_opts: Optional[pd.DataFrame] = None, fetch_ltp: bool = True) -> Optional[dict]:
    """Nearest-expiry CE (bullish) or PE (bearish) strike closest to
    ref_price — the concrete "which contract, what strike" answer shown in
    the Trade Plan column. nfo_opts is the per-scan options frame from
    load_nfo_options(); fetch_ltp=False lets the caller batch every
    contract's LTP into one quote call instead of one call per stock."""
    if ref_price is None:
        return None
    try:
        if nfo_opts is None:
            nfo_opts = load_nfo_options(kite_client)
            if nfo_opts is None:
                return None
        opts = nfo_opts[nfo_opts["name"] == symbol]
        if opts.empty:
            return None
        expiry = _nearest_expiry(opts)
        if expiry is None:
            return None
        opts = opts[opts["expiry"] == expiry]

        side_type = "CE" if direction == "bullish" else "PE"
        side_opts = opts[opts["instrument_type"] == side_type]
        if side_opts.empty:
            return None
        nearest_idx = (side_opts["strike"] - ref_price).abs().idxmin()
        pick = side_opts.loc[nearest_idx]

        tradingsymbol = pick["tradingsymbol"]
        strike = float(pick["strike"])
        result = {
            "type": side_type,
            "strike": strike,
            "tradingsymbol": tradingsymbol,
            # Short label, e.g. "26DEC1280CE" (symbol prefix dropped).
            "contract": tradingsymbol[len(symbol):] if tradingsymbol.startswith(symbol) else tradingsymbol,
            "expiry": expiry.strftime("%Y-%m-%d"),
            "lot_size": int(pick["lot_size"]) if pd.notna(pick.get("lot_size")) else None,
            "ltp": None,
            # True when the contract was rolled forward from an old dump
            # (Yahoo source): the name is right, but it isn't quoted.
            "estimated": bool(pick.get("synthetic") == True) if "synthetic" in pick else False,
        }
        if fetch_ltp and not result["estimated"] and hasattr(kite_client, "kite"):
            try:
                kite_client.limiter.wait()
                q = kite_client.kite.quote([f"NFO:{tradingsymbol}"])
                result["ltp"] = list(q.values())[0].get("last_price")
            except Exception as e:
                print(f"  [warn] option quote failed for {tradingsymbol}: {e}")
        return result
    except Exception as e:
        print(f"  [warn] suggest_option_strike failed for {symbol}: {e}")
        return None


def _fill_option_ltps(kite_client, results: list) -> None:
    """One batched quote call (Kite allows up to 500 instruments per call)
    for every row's suggested option, instead of one call per stock."""
    if not hasattr(kite_client, "kite"):
        return      # Yahoo source: no option quotes; the label still shows
    keys = sorted({f"NFO:{r['option_suggestion']['tradingsymbol']}"
                   for r in results if r.get("option_suggestion") and not r["option_suggestion"].get("estimated")})
    ltps = {}
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        try:
            kite_client.limiter.wait()
            q = kite_client.kite.quote(chunk)
            for k, v in q.items():
                ltps[k] = v.get("last_price")
        except Exception as e:
            print(f"  [warn] option quotes failed for {len(chunk)} contract(s): {e}")
    for r in results:
        opt = r.get("option_suggestion")
        if opt:
            opt["ltp"] = ltps.get(f"NFO:{opt['tradingsymbol']}")


def scan_breakout_radar(kite_client, universe_df=None, universe_mode: Optional[str] = None) -> dict:
    try:
        mode = universe_mod.normalize_nifty_mode(
            universe_mode or config.BREAKOUT_RADAR_UNIVERSE or "fno"
        )
    except ValueError:
        mode = "fno"

    try:
        scan_df = universe_mod.build_nifty_index_universe(kite_client, mode)
    except Exception as e:
        print(f"  [warn] breakout-radar universe {mode} failed ({e}) — falling back")
        scan_df = universe_df

    label = universe_mod.nifty_mode_label(mode)
    empty_payload = {
        "generated_at": datetime.now().isoformat(),
        "universe_mode": mode,
        "universe_label": label,
        "universe_size": 0,
        "scanned": 0,
        "num_results": 0,
        "results": [],
        "quadrant_counts": {},
        "sentiment_counts": {"bullish": 0, "bearish": 0, "flat": 0},
        "strong_trend_counts": {"bullish": 0, "bearish": 0},
        "intraday_counts": {"bullish": 0, "bearish": 0, "strong_bullish": 0, "strong_bearish": 0,
                            "gbb_long": 0, "gbb_short": 0},
        "top_picks": [],
        "top_picks_symbols": [],
    }
    if scan_df is None or scan_df.empty:
        return empty_payload

    today = date.today()
    from_date = today - timedelta(days=config.BREAKOUT_RADAR_LOOKBACK_DAYS)

    index_instruments = kite_client.get_nse_index_instruments()
    nifty_info = find_index_instrument(index_instruments, "NIFTY 50")
    if nifty_info is None:
        print("  [warn] breakout-radar: couldn't find NIFTY 50 index instrument — "
              "RS quadrant will be unavailable this scan.")
        nifty_daily = pd.DataFrame(columns=["date", "close"])
    else:
        nifty_daily = kite_client.get_daily_history(
            nifty_info["instrument_token"], nifty_info["tradingsymbol"], from_date, today
        )

    try:
        symbol_sector_map = sector_constituents.build_symbol_sector_map()
    except Exception as e:
        print(f"  [warn] breakout-radar: sector map unavailable ({e}) — Top Picks will "
              f"skip the sector-dedupe step this scan.")
        symbol_sector_map = {}

    nfo_opts = load_nfo_options(kite_client)

    results = []
    scanned = 0
    print(f"Breakout Radar: scanning {label} ({len(scan_df)} symbols)...")

    for _, row in tqdm(scan_df.iterrows(), total=len(scan_df), desc=f"Breakout Radar ({label})"):
        symbol = row["tradingsymbol"]
        token = row["instrument_token"]
        scanned += 1
        try:
            daily = kite_client.get_daily_history(token, symbol, from_date, today)
            if daily.empty or len(daily) < 30:
                continue

            last = daily.iloc[-1]
            prev = daily.iloc[-2] if len(daily) >= 2 else None
            pct_change_1d = (
                round(float((last["close"] - prev["close"]) / prev["close"] * 100), 2)
                if prev is not None and prev["close"] else None
            )

            rs = compute_rs_quadrant(daily, nifty_daily) or {}

            intraday, intraday_full = _intraday_with_warmup(kite_client, token, symbol, today)
            im = compute_intraday_momentum(intraday_full, intraday)
            pdh_pdl = compute_pdh_pdl(daily, intraday, today)
            orb = compute_multi_orb(intraday)

            avg_daily_volume = None
            hist_vol = daily.iloc[:-1] if daily.iloc[-1]["date"].date() == today else daily
            if len(hist_vol) >= 5:
                avg_daily_volume = float(
                    hist_vol["volume"].tail(config.BREAKOUT_RADAR_RVOL_LOOKBACK).mean()
                )
            money_flow = compute_money_flow(intraday, avg_daily_volume)

            sentiment = "flat"
            if pct_change_1d is not None:
                sentiment = "bullish" if pct_change_1d > 0 else ("bearish" if pct_change_1d < 0 else "flat")

            mtf = compute_mtf_trend_and_plan(kite_client, token, symbol, today)
            # Option contract for EVERY stock (not just Strong-Trend rows):
            # strong-trend rows strike off the smart-money entry in the trend's
            # direction; the rest strike off today's close in the intraday
            # VWAP/EMA direction when it has one, else CE if the day is
            # up/flat and PE if it's down.
            if mtf.get("strong_trend") and mtf.get("smart_entry") is not None:
                opt_ref, opt_dir = mtf["smart_entry"], mtf["trend_direction"]
            else:
                opt_ref = float(last["close"])
                if im.get("im_direction") in ("bullish", "bearish"):
                    opt_dir = im["im_direction"]
                else:
                    opt_dir = "bearish" if sentiment == "bearish" else "bullish"
            option_suggestion = None
            if nfo_opts is not None:
                option_suggestion = suggest_option_strike(
                    kite_client, symbol, opt_ref, opt_dir, nfo_opts=nfo_opts, fetch_ltp=False
                )
            strength_info = compute_strength_confidence(mtf, pct_change_1d, money_flow.get("ovs"), im)

            results.append({
                "symbol": symbol,
                "sector": symbol_sector_map.get(symbol),
                "close": round(float(last["close"]), 2),
                "pct_change_1d": pct_change_1d,
                "sentiment": sentiment,
                "volume": int(last["volume"]) if pd.notna(last["volume"]) else None,
                **rs,
                **pdh_pdl,
                "orb": orb,
                **money_flow,
                **mtf,
                **strength_info,
                **im,
                "option_suggestion": option_suggestion,
            })
        except Exception as e:
            print(f"  [warn] breakout-radar skipped {symbol}: {e}")
            continue

    _fill_option_ltps(kite_client, results)

    # Rank by today's simple relative-strength number (best excess return
    # over Nifty = rank 1) — matches the reference screener's per-stock
    # "VS NIFTY / RANK" column. Rows with no RS number (not enough history
    # yet) sort last and get no rank.
    ranked = [r for r in results if r.get("rs_vs_nifty_pct") is not None]
    ranked.sort(key=lambda r: r["rs_vs_nifty_pct"], reverse=True)
    for i, r in enumerate(ranked, start=1):
        r["rs_rank"] = i
    for r in results:
        r.setdefault("rs_rank", None)

    results.sort(key=lambda r: (r["rs_rank"] is None, r["rs_rank"]))

    quadrant_counts: dict = {}
    sentiment_counts = {"bullish": 0, "bearish": 0, "flat": 0}
    strong_trend_counts = {"bullish": 0, "bearish": 0}
    intraday_counts = {"bullish": 0, "bearish": 0, "strong_bullish": 0, "strong_bearish": 0,
                       "gbb_long": 0, "gbb_short": 0}
    for r in results:
        intraday_counts["gbb_long"] += int(bool(r.get("gbb_long")))
        intraday_counts["gbb_short"] += int(bool(r.get("gbb_short")))
        d = r.get("im_direction")
        if d in ("bullish", "bearish"):
            intraday_counts[d] += 1
            if r.get("im_strong"):
                intraday_counts["strong_" + d] += 1
        q = r.get("quadrant")
        if q:
            quadrant_counts[q] = quadrant_counts.get(q, 0) + 1
        sentiment_counts[r.get("sentiment", "flat")] = sentiment_counts.get(r.get("sentiment", "flat"), 0) + 1
        if r.get("strong_trend"):
            strong_trend_counts[r["trend_direction"]] = strong_trend_counts.get(r["trend_direction"], 0) + 1

    top_picks = _rank_top_picks(results, config.BREAKOUT_RADAR_TOP_PICKS_MAX)

    try:
        send_radar_alerts(results, mode)
    except Exception as e:
        print(f"  [warn] breakout-radar alerts skipped: {e}")

    print(f"Breakout Radar: {len(results)} of {scanned} scanned ({label}) — "
          f"{sentiment_counts['bullish']} bullish / {sentiment_counts['bearish']} bearish — "
          f"{strong_trend_counts['bullish']} strong bullish (15m/30m/1h) / "
          f"{strong_trend_counts['bearish']} strong bearish — "
          f"{intraday_counts['bullish']} intraday bullish / {intraday_counts['bearish']} intraday bearish — "
          f"GBB fresh {intraday_counts['gbb_long']} long / {intraday_counts['gbb_short']} short — "
          f"{len(top_picks)} top pick(s): {', '.join(r['symbol'] for r in top_picks) or 'none'}")

    return {
        "generated_at": datetime.now().isoformat(),
        "universe_mode": mode,
        "universe_label": label,
        "universe_size": len(scan_df),
        "scanned": scanned,
        "num_results": len(results),
        "results": results,
        "quadrant_counts": quadrant_counts,
        "sentiment_counts": sentiment_counts,
        "strong_trend_counts": strong_trend_counts,
        "intraday_counts": intraday_counts,
        "orb_windows": config.BREAKOUT_RADAR_ORB_WINDOWS,
        "top_picks": top_picks,
        "top_picks_symbols": [r["symbol"] for r in top_picks],
        "top_picks_max": config.BREAKOUT_RADAR_TOP_PICKS_MAX,
    }
