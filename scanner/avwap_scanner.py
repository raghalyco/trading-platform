"""
AVWAP "Mini-Coil" breakout scanner (Yahoo Finance or Kite daily data - see data_source.py).

Pattern (from the SONA / GESHIP / BHEL reference charts):
  1. A prior advance (>= MIN_UPTREND_PCT, low -> anchor high)
  2. An Anchored VWAP drawn from either
       - the swing high of the last ~50 sessions, or
       - the high-volume thrust bar (green bar, volume >= THRUST_VOL_X x its prior 20-day average)
     The scan tries both and keeps whichever one the coil respects.
  3. Mini-coil: the last CONTRACT_DAYS sessions are tight (<= CONTRACT_MAX_RANGE_PCT), AVWAP is flat across
     the coil (|change| <= AVWAP_FLAT_PCT), >= COIL_ABOVE_FRAC of the coil closes sit on/above AVWAP and none
     closes more than AVWAP_TOL below it. A wick or one shakeout below AVWAP is fine; earlier trading below
     AVWAP before the coil is fine too (GESHIP / BHEL both dipped first).
  4. Trigger: range >= EXPANSION_X x the coil's average range, close in the top half, close above the coil
     high, volume >= VOL_X x 20-day average, close above AVWAP.
Status: TRIGGER (fired within the last TRIGGER_DAYS sessions; the earliest one is reported) /
        WATCH (coiling above AVWAP, within 3% of the coil high).
Entry = trigger bar high (stop-buy), SL = lowest low of the coil window.
"""
import argparse, json
from datetime import datetime
import numpy as np
import pandas as pd
import stage2_scanner as s2

MIN_BARS = 40                # newly listed names (e.g. SONA) have short histories
MIN_UPTREND_PCT = 15.0       # low -> anchor high rise (BHEL-type bases are shallower than 30%)
ANCHOR_LOOKBACK = 50         # sessions to search for the anchor
UPTREND_LOOKBACK = 150       # sessions to measure the prior uptrend
MIN_BASE_DAYS = 8            # sessions between the anchor and the trigger
MAX_PULLBACK_PCT = 35.0
THRUST_VOL_X = 3.0           # volume-thrust anchor: volume >= 3x prior 20-day average
CONTRACT_DAYS = 7
CONTRACT_MAX_RANGE_PCT = 11.0   # high-low of the coil window, % of price
AVWAP_FLAT_PCT = 3.0         # |AVWAP change| across the coil
COIL_ABOVE_FRAC = 0.5        # share of coil closes at/above AVWAP (shakeout closes allowed)
AVWAP_TOL = 0.03             # no coil close more than 3% under AVWAP
EXPANSION_X = 1.2
VOL_X = 1.0
TRIGGER_DAYS = 3
MIN_TURNOVER = 5e7           # Rs 5 cr (20d avg)


def avwap_series(d, anchor_pos):
    tp = (d["high"] + d["low"] + d["close"]) / 3.0
    sub = d.iloc[anchor_pos:]
    return (tp.iloc[anchor_pos:] * sub["volume"]).cumsum() / sub["volume"].cumsum()


def _anchors(h):
    """Candidate AVWAP anchors: [(kind, position)], ignoring the last 3 bars."""
    n = len(h)
    lo, hi = max(0, n - ANCHOR_LOOKBACK - 5), n - 4
    if hi - lo < 5:
        return []
    out = [("Swing high", h.index.get_loc(h["high"].iloc[lo:hi].idxmax()))]
    v = h["volume"]
    prior = v.shift(1).rolling(20).mean()
    green = (h["close"] >= h["open"]) & (h["close"] >= h["low"] + 0.5 * (h["high"] - h["low"]))
    thrust = ((v >= THRUST_VOL_X * prior) & green).iloc[lo:hi]
    if thrust.any():
        pos = h.index.get_loc(v.iloc[lo:hi][thrust].idxmax())
        if pos != out[0][1]:
            out.append(("Volume thrust", pos))
    return out


def _check(h, a_pos, kind, t_is_last):
    n = len(h)
    close, vol = h["close"], h["volume"]
    c = float(close.iloc[-1])
    anchor_high = float(h["high"].iloc[a_pos])
    days_since = n - 1 - a_pos
    if days_since < MIN_BASE_DAYS or n - 1 - CONTRACT_DAYS < a_pos:
        return None
    pre = h.iloc[max(0, a_pos - UPTREND_LOOKBACK): a_pos + 1]
    uptrend = (anchor_high / float(pre["low"].min()) - 1) * 100
    if uptrend < MIN_UPTREND_PCT:
        return None
    base = h.iloc[a_pos:]
    pullback = (anchor_high - float(base["low"].min())) / anchor_high * 100
    if pullback > MAX_PULLBACK_PCT:
        return None

    av = avwap_series(h, a_pos)
    cw = h.iloc[n - 1 - CONTRACT_DAYS: n - 1]                 # coil window = 7 bars before today
    c_high, c_low = float(cw["high"].max()), float(cw["low"].min())
    c_rng = float((cw["high"] - cw["low"]).mean())
    win_range_pct = (c_high - c_low) / c_low * 100
    av_cw = av.loc[cw.index]
    contracted = win_range_pct <= CONTRACT_MAX_RANGE_PCT
    flat_pct = (float(av_cw.iloc[-1]) / float(av_cw.iloc[0]) - 1) * 100
    flat = abs(flat_pct) <= AVWAP_FLAT_PCT
    above_frac = float((cw["close"] >= av_cw).mean())
    no_breakdown = bool((cw["close"] >= av_cw * (1 - AVWAP_TOL)).all())
    hugging = bool(above_frac >= COIL_ABOVE_FRAC and no_breakdown)
    coil_ok = bool(contracted and flat and hugging)

    bar = h.iloc[-1]
    b_rng = float(bar["high"] - bar["low"])
    expansion = b_rng / c_rng if c_rng else 0
    top_half = bool(bar["close"] >= bar["low"] + 0.5 * b_rng)
    v20 = float(vol.iloc[-21:-1].mean())
    vol_x = float(bar["volume"]) / v20 if v20 else 0
    above_av_now = bool(c >= float(av.iloc[-1]))
    trigger = bool(coil_ok and expansion >= EXPANSION_X and top_half and c > c_high
                   and vol_x >= VOL_X and above_av_now)
    watch = bool(coil_ok and above_av_now and c >= c_high * 0.97 and not trigger and t_is_last)
    if not (trigger or watch):
        return None
    prior_rng = float((h.iloc[a_pos: n - 1 - CONTRACT_DAYS]["high"] - h.iloc[a_pos: n - 1 - CONTRACT_DAYS]["low"]).median()) \
        if n - 1 - CONTRACT_DAYS > a_pos else float("nan")
    r2 = lambda x: None if x is None or x != x else round(float(x), 2)
    return {"status": "TRIGGER" if trigger else "WATCH", "trigger_date": h.index[-1].date().isoformat(),
            "close": r2(c), "entry": r2(bar["high"]) if trigger else r2(c_high), "sl": r2(c_low), "sl_bar": r2(bar["low"]),
            "risk_pct": r2((float(bar["high"] if trigger else c_high) - c_low) / c * 100),
            "avwap": r2(av.iloc[-1]), "pct_vs_avwap": r2((c / float(av.iloc[-1]) - 1) * 100),
            "anchor_type": kind, "anchor_date": h.index[a_pos].date().isoformat(), "swing_high": r2(anchor_high),
            "uptrend_pct": r2(uptrend), "pullback_pct": r2(pullback), "base_days": int(days_since),
            "contraction_ratio": r2(c_rng / prior_rng if prior_rng == prior_rng and prior_rng else None),
            "window_range_pct": r2(win_range_pct), "coil_above_pct": r2(above_frac * 100),
            "avwap_flat_pct": r2(flat_pct), "expansion_x": r2(expansion), "volume_x": r2(vol_x),
            "base_high": r2(c_high), "base_low_window": r2(c_low)}


def evaluate(d, t):
    """Evaluate the setup as of bar index t (inclusive). Returns dict or None."""
    h = d.iloc[: t + 1]
    if len(h) < MIN_BARS:
        return None
    if float(h["volume"].tail(20).mean()) * float(h["close"].iloc[-1]) < MIN_TURNOVER:
        return None
    for kind, a_pos in _anchors(h):
        r = _check(h, a_pos, kind, t == len(d) - 1)
        if r:
            return r
    return None


def analyze(sym, d):
    d = d.copy(); d.index = pd.to_datetime(d.index).tz_localize(None)
    for back in range(TRIGGER_DAYS - 1, -1, -1):   # earliest trigger in the window = the real breakout day
        t = len(d) - 1 - back
        r = evaluate(d, t)
        if r:
            r["symbol"] = sym; r["sessions_ago"] = back
            r["last_close"] = round(float(d["close"].iloc[-1]), 2)
            r["since_trigger_pct"] = round((float(d["close"].iloc[-1]) / r["close"] - 1) * 100, 2)
            return r
    return None


def scan(universe_mode="nifty200", source=None, fresh_data=False):
    if universe_mode not in s2.INDEX_URLS:
        raise ValueError("bad universe")
    symbols = s2._load_constituents(universe_mode)
    client, used = s2.data_client("avwap", source)
    data = s2.fetch_daily(symbols, period="2y", scanner="avwap", source=used, client=client,
                          fresh_data=fresh_data)
    data_cache = s2.last_fetch_stats()
    rows = []
    for s, d in data.items():
        try:
            r = analyze(s, d)
        except Exception as e:
            print(f"[avwap] {s}: {type(e).__name__}: {e}"); continue
        if r:
            rows.append(r)
    rows.sort(key=lambda r: (0 if r["status"] == "TRIGGER" else 1, r.get("sessions_ago", 0), -r["volume_x"]))
    return {"generated_at": datetime.now().isoformat(), "source": {"kite": "Kite Connect"}.get(used, "Yahoo Finance"), "data_source": used,
            "universe": universe_mode, "universe_label": s2.LABELS[universe_mode],
            "universe_size": len(symbols), "scanned": len(data),
            "num_results": len(rows), "num_triggers": sum(r["status"] == "TRIGGER" for r in rows),
            "num_watch": sum(r["status"] == "WATCH" for r in rows), "data_cache": data_cache, "results": rows}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--universe", default="nifty200", choices=list(s2.INDEX_URLS))
    from data_source import add_source_argument
    add_source_argument(ap)
    ap.add_argument("--fresh-data", action="store_true", help="re-download prices instead of using the shared cache")
    a = ap.parse_args()
    p = scan(a.universe, a.source, fresh_data=a.fresh_data)
    s2.RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    (s2.RESULTS_DIR / f"avwap_{stamp}.json").write_text(json.dumps(p, indent=2))
    df = pd.DataFrame(p["results"])
    if len(df):
        df.to_csv(s2.RESULTS_DIR / f"avwap_{stamp}.csv", index=False)
        print(df[["symbol", "status", "anchor_type", "sessions_ago", "close", "entry", "sl", "risk_pct", "avwap", "uptrend_pct",
                  "pullback_pct", "base_days", "expansion_x", "volume_x"]].to_string(index=False))
    print(f"\n{p['universe_label']}: scanned {p['scanned']}/{p['universe_size']}, "
          f"{p['num_triggers']} triggers, {p['num_watch']} watch.")
