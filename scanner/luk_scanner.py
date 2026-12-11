"""
Martin Luk-style swing scanner (NSE daily data from Yahoo Finance or Kite - see data_source.py).
US Investing Championship stock-division winner 2025 (+969.8%). Rules below are taken from his interviews /
write-ups (secondary sources) and adapted to DAILY bars (he refines entries on 1m/5m charts, which Yahoo
daily data cannot do - so Entry = buy-stop above the signal bar high, SL = signal bar low).

Universe filters
  - ADR% (20d avg of high/low-1) >= MIN_ADR_PCT  (he uses >5% on US growth names; NSE needs a lower bar)
  - Relative-strength leader: composite 3m+6m return rank >= RS_MIN_PCTL (his "Leader scanner", weekly RS top ~2-30%)
  - Liquidity: 20d avg turnover >= Rs 5 cr
Trend: close > EMA9 > EMA21 > EMA50 with EMA21 rising  (pullbacks only need close > EMA21 > EMA50)
Setups
  PULLBACK  first pullback (>= 1 ADR off the 15d high) into the rising EMA21 or the swing-high AVWAP, then holds
  INSIDE    inside day / tight 5-day range with converging EMAs (breakout watch)
  BREAKOUT  close above a 1-2 week tight consolidation high, range expansion + volume
  EP        episodic pivot: gap-up >= 4% on >= 3x volume in the last 3 sessions
Risk: 0.5% of capital per trade, stop = signal-bar low (cap MAX_RISK_PCT), position <= 35% of capital,
      trim 10-15% at 3R, trail the rest on the daily EMA9 (EMA21/50 in strong trends).
Market filter: Nifty 50 above its 50 EMA (else reduce activity - flagged in the output, not excluded).
"""
import argparse, json
from datetime import datetime
import numpy as np
import pandas as pd
import stage2_scanner as s2

MIN_ADR_PCT = 3.5
RS_MIN_PCTL = 70
MIN_RET_3M = 10.0
MIN_TURNOVER = 5e7
MAX_RISK_PCT = 6.0
PULLBACK_ADR_X = 1.0         # min pullback depth from 15d high, in ADRs
TOUCH_ADR_X = 0.25           # how close the low must come to EMA21 / AVWAP, in ADRs
EP_GAP_PCT = 4.0
EP_VOL_X = 3.0
BO_EXPANSION_X = 1.3
BO_VOL_X = 1.2
CONSOL_BARS = 8
CONSOL_MAX_ADR_X = 2.5
RISK_PER_TRADE_PCT = 0.5
MAX_POSITION_PCT = 35.0


def _ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def _avwap(d, pos):
    tp = (d["high"] + d["low"] + d["close"]) / 3.0
    sub = d.iloc[pos:]
    return (tp.iloc[pos:] * sub["volume"]).cumsum() / sub["volume"].cumsum()


def metrics(d):
    """Cheap per-stock numbers used for the universe filters / RS ranking."""
    c = d["close"]
    n = len(c)
    ret3 = (c.iloc[-1] / c.iloc[-64] - 1) * 100 if n > 64 else np.nan
    ret6 = (c.iloc[-1] / c.iloc[-127] - 1) * 100 if n > 127 else ret3
    adr = float(((d["high"] / d["low"] - 1) * 100).tail(20).mean())
    turn = float((d["volume"].tail(20) * c.tail(20)).mean())
    return {"ret3m": ret3, "ret6m": ret6, "adr": adr, "turnover": turn,
            "rs_raw": (np.nanmean([ret3, ret6]) if not (ret3 != ret3 and ret6 != ret6) else np.nan)}


def analyze(sym, d, m, rs_pctl):
    if len(d) < 60:
        return None
    h, l, c, o, v = d["high"], d["low"], d["close"], d["open"], d["volume"]
    adr = m["adr"]
    e9, e21, e50 = _ema(c, 9), _ema(c, 21), _ema(c, 50)
    last = len(d) - 1
    cl, hi, lo = float(c.iloc[-1]), float(h.iloc[-1]), float(l.iloc[-1])
    v20 = float(v.iloc[-21:-1].mean())
    vol_x = float(v.iloc[-1]) / v20 if v20 else 0.0
    stack = bool(cl > e9.iloc[-1] > e21.iloc[-1] > e50.iloc[-1] and e21.iloc[-1] > e21.iloc[-6])
    trend_ok = bool(cl > e21.iloc[-1] > e50.iloc[-1] and e21.iloc[-1] > e21.iloc[-6])
    found = []   # (setup, status, entry, sl, extra)

    # ---- EP: gap up on volume within the last 3 sessions -----------------------------------------
    for k in range(0, 3):
        i = last - k
        pc = float(c.iloc[i - 1]); gap = (float(o.iloc[i]) / pc - 1) * 100
        pv = float(v.iloc[i - 21:i - 1].mean()) or 1.0
        if gap >= EP_GAP_PCT and float(v.iloc[i]) / pv >= EP_VOL_X and float(c.iloc[i]) >= float(o.iloc[i]) \
                and cl > e50.iloc[-1] and cl >= float(l.iloc[i]):
            ent, sl = float(h.iloc[i]), float(l.iloc[i])
            if min(float(l.iloc[i:])) >= sl:
                found.append(("EP", "TRIGGER" if k == 0 else "EP-HELD", ent, sl,
                              {"ep_gap_pct": round(gap, 1), "ep_age": k, "ep_vol_x": round(float(v.iloc[i]) / pv, 1)}))
            break

    # ---- BREAKOUT: close above a tight 1-2 week consolidation --------------------------------------
    if stack and last > CONSOL_BARS + 2:
        cons = d.iloc[last - CONSOL_BARS: last]
        c_hi, c_lo = float(cons["high"].max()), float(cons["low"].min())
        c_rng_pct = (c_hi / c_lo - 1) * 100
        avg_rng = float((cons["high"] - cons["low"]).mean())
        expansion = (hi - lo) / avg_rng if avg_rng else 0
        top_half = cl >= lo + 0.5 * (hi - lo)
        if c_rng_pct <= CONSOL_MAX_ADR_X * adr and cl > c_hi and expansion >= BO_EXPANSION_X \
                and vol_x >= BO_VOL_X and top_half:
            found.append(("BREAKOUT", "TRIGGER", hi, lo,
                          {"expansion_x": round(expansion, 2), "consol_range_pct": round(c_rng_pct, 1)}))

    # ---- PULLBACK to rising EMA21 / swing-high AVWAP -----------------------------------------------
    if trend_ok and last > 70:
        seg = d.iloc[last - 60: last - 3]
        a_pos = d.index.get_loc(seg["high"].idxmax())
        av = _avwap(d, a_pos)
        tol = TOUCH_ADR_X * adr / 100.0
        hh15 = float(h.iloc[-16:].max())
        best = None
        for k in (0, 1):                                     # touch bar = today or yesterday
            i = last - k
            lowk = float(l.iloc[i])
            z21 = lowk <= float(e21.iloc[i]) * (1 + tol)
            zav = lowk <= float(av.iloc[i - a_pos]) * (1 + tol) and float(c.iloc[i]) >= float(av.iloc[i - a_pos]) * 0.99
            depth = (hh15 - float(l.iloc[i - 1: i + 1].min())) / hh15 * 100
            if (z21 or zav) and depth >= PULLBACK_ADR_X * adr and float(c.iloc[i]) >= float(e21.iloc[i]) * 0.995 \
                    and cl <= float(e21.iloc[-1]) * (1 + 1.5 * adr / 100):
                best = (k, i, z21, zav, depth); break
        if best:
            k, i, z21, zav, depth = best
            sl = float(l.iloc[max(0, i - 1): last + 1].min())
            fired = k == 1 and cl > float(h.iloc[i])
            found.append(("PULLBACK", "TRIGGER" if fired else "SETUP", float(h.iloc[i]) if not fired else hi, sl,
                          {"pb_depth_pct": round(depth, 1), "touch": ("EMA21" if z21 else "") + (" + " if z21 and zav else "") + ("AVWAP" if zav else ""),
                           "avwap": round(float(av.iloc[-1]), 2)}))

    # ---- INSIDE DAY / tight range with converging EMAs ---------------------------------------------
    if stack and last > 12:
        inside = hi <= float(h.iloc[-2]) and lo >= float(l.iloc[-2])
        r5 = (float(h.iloc[-5:].max()) / float(l.iloc[-5:].min()) - 1) * 100
        spread = (max(e9.iloc[-1], e21.iloc[-1], e50.iloc[-1]) / min(e9.iloc[-1], e21.iloc[-1], e50.iloc[-1]) - 1) * 100
        near_high = cl >= 0.9 * float(h.iloc[-21:].max())
        if inside and r5 <= 1.5 * adr and near_high and cl >= e9.iloc[-1]:
            found.append(("INSIDE", "SETUP", hi, lo, {"range5_pct": round(r5, 1), "ema_spread_pct": round(float(spread), 1)}))

    if not found:
        return None
    order = {"BREAKOUT": 0, "EP": 1, "PULLBACK": 2, "INSIDE": 3}
    found.sort(key=lambda x: (0 if x[1] == "TRIGGER" else 1, order[x[0]]))
    setup, status, entry, sl, extra = found[0]
    risk = (entry - sl) / entry * 100
    cap = MAX_RISK_PCT + (2 if setup == "EP" else 0)
    if entry <= sl or risk > cap:
        return None
    r2 = lambda x: round(float(x), 2)
    out = {"symbol": sym, "setup": " + ".join(sorted({f[0] for f in found}, key=lambda s: order[s])), "primary": setup,
           "status": status, "close": r2(cl), "entry": r2(entry), "sl": r2(sl), "risk_pct": r2(risk),
           "target_3r": r2(entry + 3 * (entry - sl)), "trail_ema9": r2(e9.iloc[-1]),
           "adr_pct": r2(adr), "risk_adr": r2(risk / adr if adr else 0), "rs_pctl": int(round(rs_pctl)),
           "ret3m": r2(m["ret3m"]), "ret6m": r2(m["ret6m"]), "ema21": r2(e21.iloc[-1]), "ema50": r2(e50.iloc[-1]),
           "vol_x": r2(vol_x), "pct_from_ema21": r2((cl / e21.iloc[-1] - 1) * 100),
           "last_bar": d.index[-1].date().isoformat(), "stack": stack}
    out.update(extra)
    return out


def market_state(source=None):
    try:
        n, _ = s2.fetch_symbol_daily("NIFTY 50", period="1y", scanner="luk", source=source)
        c = n["close"].squeeze().dropna()
        e50 = _ema(c, 50)
        return {"ok": bool(c.iloc[-1] > e50.iloc[-1]), "nifty": round(float(c.iloc[-1]), 1),
                "ema50": round(float(e50.iloc[-1]), 1), "pct_vs_ema50": round(float((c.iloc[-1] / e50.iloc[-1] - 1) * 100), 2)}
    except Exception as e:
        return {"ok": None, "error": f"{type(e).__name__}: {e}"}


def run(data, label="", size=0, universe="", mkt=None, source="yahoo"):
    ms = {}
    for s, d in data.items():
        d = d.copy(); d.index = pd.to_datetime(d.index).tz_localize(None); data[s] = d
        try:
            ms[s] = metrics(d)
        except Exception:
            pass
    liquid = {s: m for s, m in ms.items() if m["turnover"] >= MIN_TURNOVER and m["rs_raw"] == m["rs_raw"]}
    rs = pd.Series({s: m["rs_raw"] for s, m in liquid.items()}).rank(pct=True) * 100
    rows = []
    for s, m in liquid.items():
        if m["adr"] < MIN_ADR_PCT or rs[s] < RS_MIN_PCTL or not (m["ret3m"] >= MIN_RET_3M):
            continue
        try:
            r = analyze(s, data[s], m, rs[s])
        except Exception as e:
            print(f"[luk] {s}: {type(e).__name__}: {e}"); continue
        if r:
            rows.append(r)
    rows.sort(key=lambda r: (0 if r["status"] == "TRIGGER" else 1, -r["rs_pctl"]))
    return {"generated_at": datetime.now().isoformat(), "source": {"kite": "Kite Connect"}.get(source, "Yahoo Finance"), "data_source": source, "universe": universe,
            "universe_label": label, "universe_size": size, "scanned": len(data), "passed_filters": int(
                sum(1 for s, m in liquid.items() if m["adr"] >= MIN_ADR_PCT and rs[s] >= RS_MIN_PCTL and m["ret3m"] >= MIN_RET_3M)),
            "market": mkt or {}, "num_results": len(rows),
            "num_triggers": sum(r["status"] == "TRIGGER" for r in rows), "results": rows}


def scan(universe_mode="nifty500", source=None, fresh_data=False):
    if universe_mode not in s2.INDEX_URLS:
        raise ValueError("bad universe")
    symbols = s2._load_constituents(universe_mode)
    client, used = s2.data_client("luk", source)
    data = s2.fetch_daily(symbols, period="2y", scanner="luk", source=used, client=client,
                          fresh_data=fresh_data)
    data_cache = s2.last_fetch_stats()
    p = run(data, s2.LABELS[universe_mode], len(symbols), universe_mode, market_state(used), used)
    p["data_cache"] = data_cache
    return p


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--universe", default="nifty500", choices=list(s2.INDEX_URLS))
    from data_source import add_source_argument
    add_source_argument(ap)
    ap.add_argument("--fresh-data", action="store_true", help="re-download prices instead of using the shared cache")
    a = ap.parse_args()
    p = scan(a.universe, a.source, fresh_data=a.fresh_data)
    s2.RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    (s2.RESULTS_DIR / f"luk_{stamp}.json").write_text(json.dumps(p, indent=2))
    df = pd.DataFrame(p["results"])
    if len(df):
        df.to_csv(s2.RESULTS_DIR / f"luk_{stamp}.csv", index=False)
        print(df[["symbol", "setup", "status", "close", "entry", "sl", "risk_pct", "target_3r", "adr_pct", "rs_pctl", "ret3m", "vol_x"]].to_string(index=False))
    m = p["market"]
    print(f"\nMarket: Nifty {m.get('nifty')} vs EMA50 {m.get('ema50')} -> {'HEALTHY' if m.get('ok') else 'WEAK/UNKNOWN'}")
    print(f"Data source: {p['source']}")
    print(f"{p['universe_label']}: scanned {p['scanned']}/{p['universe_size']}, passed leader filters {p['passed_filters']}, "
          f"{p['num_triggers']} triggers, {p['num_results']} setups.")
