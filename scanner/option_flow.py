"""Option Flow for one F&O stock (Breakout Radar stock panel, "Option flow" tab).

For the nearest expiry it reads every strike's LTP, volume, OI, bid/ask from
Kite in one quote call and works out:
  - OI change vs the previous session (prev-day OI from Kite daily candles
    with oi=True, for strikes near the money; cached per day on disk) and, for
    strikes further out, vs the first snapshot taken today;
  - "recent volume": traded volume since the snapshot ~5 min ago (Kite only
    gives cumulative day volume, so each fetch stores a snapshot);
  - build-up per strike from premium change x OI change;
  - OI walls (support = biggest put OI, resistance = biggest call OI),
    PCR by OI and by volume, max pain;
  - a flow bias from near-the-money activity;
  - ONE suggested strike to BUY for intraday: CE when the intraday bias is
    bullish, PE when bearish; ATM or one step ITM, whichever has more volume
    with a tight spread; premium stop/targets from the stock plan via the
    option's delta (Black-Scholes delta from the premium's implied vol).

A trading aid, not advice. Everything degrades to {"error": ...} when Kite or
the F&O instrument list is not available.
"""
import json
import math
import os
import threading
import time
from datetime import datetime, timedelta

import pandas as pd

import config

NEAR_STRIKES = 5            # strikes each side of ATM that get prev-day OI from Kite
RISK_FREE = 0.065
MAX_SPREAD_PCT = 1.5        # bid/ask spread (as % of premium) still called "tight"
RECENT_MIN_AGE_S = 180      # a snapshot this old or older gives "recent volume"
CACHE_TTL_S = 20            # repeat opens within this reuse the last answer

_lock = threading.Lock()
_nfo = {"t": 0.0, "df": None}
_snapshots: dict = {}       # tradingsymbol -> [(ts, volume)]
_first_oi: dict = {}        # (date, tradingsymbol) -> oi at first look today
_cache: dict = {}           # key -> (ts, payload)


def _now():
    return datetime.now()


# ------------------------------------------------------------------ data
def _nfo_options(kite_client):
    import breakout_radar
    with _lock:
        if _nfo["df"] is not None and time.time() - _nfo["t"] < 3600:
            return _nfo["df"]
    df = breakout_radar.load_nfo_options(kite_client)
    with _lock:
        _nfo.update(t=time.time(), df=df)
    return df


def _prev_oi_file(day):
    return os.path.join(config.CACHE_DIR, f"option_prev_oi_{day}.json")


def _load_prev_oi(day):
    try:
        with open(_prev_oi_file(day), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_prev_oi(day, data):
    try:
        os.makedirs(config.CACHE_DIR, exist_ok=True)
        tmp = _prev_oi_file(day) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, _prev_oi_file(day))
    except Exception as e:
        print(f"  [warn] option-flow: could not save prev OI cache: {e}")


def _fetch_prev_oi(kite_client, rows):
    """Previous session's closing OI for the given contract rows (dicts with
    tradingsymbol, instrument_token). Cached on disk for the day."""
    today = _now().date()
    day = today.isoformat()
    cache = _load_prev_oi(day)
    todo = [r for r in rows if r["tradingsymbol"] not in cache]
    if todo:
        frm, to = today - timedelta(days=10), today - timedelta(days=1)
        for r in todo:
            try:
                kite_client.limiter.wait()
                data = kite_client.kite.historical_data(int(r["instrument_token"]), frm, to, "day", oi=True)
                data = [d for d in (data or []) if pd.Timestamp(d["date"]).date() < today]
                cache[r["tradingsymbol"]] = int(data[-1].get("oi") or 0) if data else None
            except Exception as e:
                print(f"  [warn] option-flow: prev OI failed for {r['tradingsymbol']}: {e}")
                cache[r["tradingsymbol"]] = None   # don't retry every refresh
        _save_prev_oi(day, cache)
    return cache


def _recent_volume(ts_sym, volume, now_ts):
    """Volume traded since the newest snapshot that is >= RECENT_MIN_AGE_S old."""
    snaps = _snapshots.setdefault(ts_sym, [])
    base = None
    for t, v in reversed(snaps):
        if now_ts - t >= RECENT_MIN_AGE_S:
            base = (t, v)
            break
    if not snaps or now_ts - snaps[-1][0] >= 30:
        snaps.append((now_ts, volume))
        cutoff = now_ts - 3600
        while snaps and snaps[0][0] < cutoff:
            snaps.pop(0)
    if base is None or volume is None or base[1] is None or volume < base[1]:
        return None, None
    return volume - base[1], int(round((now_ts - base[0]) / 60))


# ------------------------------------------------------------------ maths
def _ncdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bs_price(s, k, t, r, vol, call):
    if t <= 0 or vol <= 0:
        return max(0.0, s - k) if call else max(0.0, k - s)
    d1 = (math.log(s / k) + (r + vol * vol / 2) * t) / (vol * math.sqrt(t))
    d2 = d1 - vol * math.sqrt(t)
    if call:
        return s * _ncdf(d1) - k * math.exp(-r * t) * _ncdf(d2)
    return k * math.exp(-r * t) * _ncdf(-d2) - s * _ncdf(-d1)


def implied_vol(price, s, k, t, call, r=RISK_FREE):
    if not price or price <= 0 or t <= 0:
        return None
    intrinsic = max(0.0, s - k) if call else max(0.0, k - s)
    if price <= intrinsic:
        return None
    lo, hi = 0.01, 3.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if _bs_price(s, k, t, r, mid, call) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def bs_delta(s, k, t, vol, call, r=RISK_FREE):
    if t <= 0 or not vol:
        return (1.0 if s > k else 0.0) if call else (-1.0 if s < k else 0.0)
    d1 = (math.log(s / k) + (r + vol * vol / 2) * t) / (vol * math.sqrt(t))
    return _ncdf(d1) if call else _ncdf(d1) - 1.0


def max_pain(strikes, call_oi, put_oi):
    best, best_pain = None, None
    for p in strikes:
        pain = sum(call_oi[k] * max(0.0, p - k) for k in strikes) + sum(put_oi[k] * max(0.0, k - p) for k in strikes)
        if best_pain is None or pain < best_pain:
            best, best_pain = p, pain
    return best


def buildup(prem_chg, oi_chg):
    if prem_chg is None or oi_chg is None or (prem_chg == 0 and oi_chg == 0):
        return None
    if oi_chg >= 0:
        return "long_buildup" if prem_chg >= 0 else "writing"
    return "short_covering" if prem_chg >= 0 else "unwinding"


# ------------------------------------------------------------------ main
def _f(x):
    try:
        x = float(x)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def get_option_flow(kite_client, symbol, bias=None, plan=None):
    """plan: {entry, stop, t1, t2} in stock prices (from the Radar trade plan)."""
    symbol = str(symbol or "").upper().strip()
    if kite_client is None or not hasattr(kite_client, "kite"):
        return {"error": "Option data needs a Kite login (the app is on Yahoo data right now)."}
    key = (symbol, bias, json.dumps(plan or {}, sort_keys=True))
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL_S:
        return hit[1]

    opts = _nfo_options(kite_client)
    if opts is None:
        return {"error": "F&O instrument list is not available from Kite right now."}
    o = opts[opts["name"] == symbol]
    if "synthetic" in o.columns and o["synthetic"].fillna(False).astype(bool).any():
        return {"error": "Kite's F&O contract list is out of date and could not be refreshed, so live option data isn't available. Log in to Kite and try again."}
    if o.empty:
        return {"error": f"{symbol} has no listed options (not an F&O stock)."}
    import breakout_radar
    expiry = breakout_radar._nearest_expiry(o)
    if expiry is None:
        return {"error": f"No unexpired option contracts found for {symbol}."}
    o = o[o["expiry"] == expiry]
    lot = int(o["lot_size"].iloc[0]) if "lot_size" in o and pd.notna(o["lot_size"].iloc[0]) else None

    keys = [f"NSE:{symbol}"] + [f"NFO:{t}" for t in o["tradingsymbol"]]
    quotes = {}
    try:
        for i in range(0, len(keys), 500):
            kite_client.limiter.wait()
            quotes.update(kite_client.kite.quote(keys[i:i + 500]))
    except Exception as e:
        return {"error": f"Kite quote failed: {e}"}
    sq = quotes.get(f"NSE:{symbol}") or {}
    spot = _f(sq.get("last_price"))
    if not spot:
        return {"error": f"No live price for {symbol}."}

    strikes = sorted(float(k) for k in o["strike"].unique())
    atm = min(strikes, key=lambda k: abs(k - spot))
    ai = strikes.index(atm)
    near = set(strikes[max(0, ai - NEAR_STRIKES): ai + NEAR_STRIKES + 1])
    near_rows = o[o["strike"].astype(float).isin(near)][["tradingsymbol", "instrument_token"]].to_dict("records")
    prev_oi = _fetch_prev_oi(kite_client, near_rows)

    now = _now()
    exp_dt = datetime.combine(pd.Timestamp(expiry).date(), datetime.min.time()) + timedelta(hours=15, minutes=30)
    t_years = max((exp_dt - now).total_seconds(), 60.0) / (365.0 * 86400)
    now_ts = time.time()
    today = now.date().isoformat()

    legs = {}   # (strike, "CE"/"PE") -> dict
    for r in o.itertuples():
        q = quotes.get(f"NFO:{r.tradingsymbol}") or {}
        k = float(r.strike)
        typ = r.instrument_type
        ltp = _f(q.get("last_price"))
        prev_close = _f((q.get("ohlc") or {}).get("close"))
        vol = int(q.get("volume") or q.get("volume_traded") or 0)
        oi = int(q.get("oi") or 0)
        depth = q.get("depth") or {}
        bid = _f(((depth.get("buy") or [{}])[0]).get("price"))
        ask = _f(((depth.get("sell") or [{}])[0]).get("price"))
        if prev_oi.get(r.tradingsymbol) is not None:
            base_oi, oi_since = prev_oi[r.tradingsymbol], "prev_close"
        else:
            base_oi = _first_oi.setdefault((today, r.tradingsymbol), oi)
            oi_since = "today_first_look"
        oi_chg = oi - base_oi if base_oi is not None else None
        prem_chg = (ltp - prev_close) if (ltp is not None and prev_close) else None
        rv, rv_min = _recent_volume(r.tradingsymbol, vol, now_ts)
        spread_pct = round((ask - bid) / ltp * 100, 2) if (bid and ask and ltp and ask >= bid) else None
        legs[(k, typ)] = {
            "tradingsymbol": r.tradingsymbol, "ltp": ltp, "prev_close": prev_close,
            "chg_pct": round(prem_chg / prev_close * 100, 2) if prem_chg is not None else None,
            "volume": vol, "oi": oi, "oi_chg": oi_chg,
            "oi_chg_pct": round(oi_chg / base_oi * 100, 2) if (oi_chg is not None and base_oi) else None,
            "oi_since": oi_since, "vol_oi": round(vol / oi, 2) if oi else None,
            "recent_vol": rv, "recent_min": rv_min, "bid": bid, "ask": ask, "spread_pct": spread_pct,
            "buildup": buildup(prem_chg, oi_chg),
        }

    def leg(k, t):
        return legs.get((k, t)) or {}

    call_oi = {k: leg(k, "CE").get("oi", 0) for k in strikes}
    put_oi = {k: leg(k, "PE").get("oi", 0) for k in strikes}
    call_vol = sum(leg(k, "CE").get("volume", 0) for k in strikes)
    put_vol = sum(leg(k, "PE").get("volume", 0) for k in strikes)
    tot_coi, tot_poi = sum(call_oi.values()), sum(put_oi.values())

    above = [k for k in strikes if k >= spot]
    below = [k for k in strikes if k <= spot]
    res_wall = max(above, key=lambda k: call_oi[k]) if above else None
    sup_wall = max(below, key=lambda k: put_oi[k]) if below else None
    hot_ce = max(strikes, key=lambda k: leg(k, "CE").get("volume", 0))
    hot_pe = max(strikes, key=lambda k: leg(k, "PE").get("volume", 0))

    # Flow bias from strikes within +-3 of ATM: buying calls / covering calls,
    # and writing / unwinding puts count bullish; the mirror counts bearish.
    sign = {("CE", "long_buildup"): 1, ("CE", "short_covering"): 1, ("CE", "writing"): -1, ("CE", "unwinding"): -1,
            ("PE", "long_buildup"): -1, ("PE", "short_covering"): -1, ("PE", "writing"): 1, ("PE", "unwinding"): 1}
    flow, flow_tot = 0.0, 0.0
    for k in strikes[max(0, ai - 3): ai + 4]:
        for t in ("CE", "PE"):
            L = leg(k, t)
            w = (L.get("recent_vol") if L.get("recent_vol") else L.get("volume")) or 0
            flow_tot += w
            flow += sign.get((t, L.get("buildup")), 0) * w
    flow_score = round(flow / flow_tot * 100) if flow_tot else 0
    flow_bias = "bullish" if flow_score >= 15 else ("bearish" if flow_score <= -15 else "neutral")

    out = {
        "symbol": symbol, "spot": spot, "spot_chg_pct": None,
        "expiry": pd.Timestamp(expiry).strftime("%Y-%m-%d"), "lot_size": lot,
        "atm": atm, "updated": now.strftime("%H:%M:%S"),
        "pcr_oi": round(tot_poi / tot_coi, 2) if tot_coi else None,
        "pcr_vol": round(put_vol / call_vol, 2) if call_vol else None,
        "max_pain": max_pain(strikes, call_oi, put_oi),
        "resistance_wall": res_wall, "support_wall": sup_wall,
        "hot_call": hot_ce, "hot_put": hot_pe,
        "flow_score": flow_score, "flow_bias": flow_bias,
        "strikes": [{"strike": k, "ce": leg(k, "CE"), "pe": leg(k, "PE")} for k in strikes],
        "near_strikes": NEAR_STRIKES,
    }
    pc = _f((sq.get("ohlc") or {}).get("close"))
    if pc:
        out["spot_chg_pct"] = round((spot - pc) / pc * 100, 2)
    out["suggestion"] = _suggest(out, legs, strikes, ai, spot, t_years, bias, plan)
    _cache[key] = (time.time(), out)
    return out


def _suggest(flow, legs, strikes, ai, spot, t_years, bias, plan):
    side_from = "intraday bias"
    if bias not in ("bullish", "bearish"):
        if flow["flow_bias"] == "neutral":
            return {"none": True, "reason": "No intraday bias and the option flow is neutral, so no strike is suggested."}
        bias, side_from = flow["flow_bias"], "option flow (no intraday bias)"
    typ = "CE" if bias == "bullish" else "PE"
    call = typ == "CE"
    atm = strikes[ai]
    itm_i = ai - 1 if call else ai + 1
    # ATM = strike nearest spot; for a CE, one step ITM is the strike below.
    cands = [atm] + ([strikes[itm_i]] if 0 <= itm_i < len(strikes) else [])
    cand_legs = [(k, legs.get((k, typ)) or {}) for k in cands]
    cand_legs = [(k, L) for k, L in cand_legs if L.get("ltp")]
    if not cand_legs:
        return {"none": True, "reason": f"No traded {typ} near the money."}
    tight = [(k, L) for k, L in cand_legs if L.get("spread_pct") is not None and L["spread_pct"] <= MAX_SPREAD_PCT]
    pool = tight or cand_legs
    k, L = max(pool, key=lambda kl: kl[1].get("volume") or 0)

    ltp = L["ltp"]
    iv = implied_vol(ltp, spot, k, t_years, call)
    delta = bs_delta(spot, k, t_years, iv, call) if iv else (0.5 if k == atm else 0.65) * (1 if call else -1)
    d = abs(delta)

    warnings = []
    if not tight:
        warnings.append("Wide bid/ask spread on the near-the-money strikes; use a limit order.")
    entry, stop, t1, t2 = (plan or {}).get("entry"), (plan or {}).get("stop"), (plan or {}).get("t1"), (plan or {}).get("t2")
    if entry and stop and t1 and abs(entry - stop) > 0:
        # Premium levels from the stock plan, re-based on the current spot.
        risk, r1 = abs(entry - stop), abs(t1 - entry)
        r2 = abs(t2 - entry) if t2 else 2 * r1
        p_stop = max(0.05, ltp - d * risk)
        p_t1, p_t2 = ltp + d * r1, ltp + d * r2
        basis = "stock plan × delta"
        und = {"stop": stop, "t1": t1, "t2": t2 or None}
    else:
        p_stop, p_t1, p_t2 = ltp * 0.7, ltp * 1.3, ltp * 1.6
        basis = "default −30% / +30% / +60% of premium (no stock plan)"
        und = None

    conflict = flow["flow_bias"] not in ("neutral", bias)
    if conflict:
        warnings.append(f"Option flow is {flow['flow_bias']} (score {flow['flow_score']}) against the {bias} bias.")
    wall = flow["resistance_wall"] if call else flow["support_wall"]
    if wall is not None and abs(wall - spot) / spot < 0.01 and ((call and wall > spot) or (not call and wall < spot)):
        warnings.append(f"{'Call' if call else 'Put'} OI wall at {wall:g} is within 1% of the price; the move may stall there.")
    if t_years * 365 < 2:
        warnings.append("Expiry is less than 2 days away: premium decays fast.")
    lot = flow.get("lot_size")
    return {
        "type": typ, "strike": k, "tradingsymbol": L["tradingsymbol"], "moneyness": "ATM" if k == atm else "ITM",
        "ltp": ltp, "bid": L.get("bid"), "ask": L.get("ask"), "spread_pct": L.get("spread_pct"),
        "volume": L.get("volume"), "oi": L.get("oi"), "buildup": L.get("buildup"),
        "iv": round(iv * 100, 1) if iv else None, "delta": round(delta, 2),
        "stop": round(p_stop, 2), "t1": round(p_t1, 2), "t2": round(p_t2, 2), "basis": basis, "underlying": und,
        "lot_size": lot, "cost_per_lot": round(ltp * lot, 0) if lot else None,
        "risk_per_lot": round((ltp - p_stop) * lot, 0) if lot else None,
        "bias": bias, "side_from": side_from, "conflict": conflict, "warnings": warnings,
    }
