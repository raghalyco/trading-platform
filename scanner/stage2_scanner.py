"""
Stage 2 scanner (Yahoo Finance or Kite daily data, see data_source.py).

Two layers, both from daily OHLCV only:

1. STAGE 2 FILTER  (Chartink "52 week range & stage 2", without the
   Close >= SMA20 condition):
     - Cash segment, ETFs and Nifty 50 constituents excluded
     - SMA(Volume, 50) * Close >= Rs 3 cr  and  Volume * Close >= Rs 3 cr
     - Daily Close >= 0.75 * highest weekly high of the last 52 weeks
     - Daily Close >= Weekly SMA(Close, 10)
     - Weekly SMA(10) >= Weekly SMA(30)
     - Daily Close >= Daily SMA(50)

2. SETUP LAYER  ("Stage 2 Stock Setup" doc):
     - Prior thrust of >= 30% (swing low -> swing high) in the last ~6 months
     - Pullback of >= 12% from that swing high (longer = healthier)
     - Inside Bar or Doji inside the mother candle's range (last bar)
     - Entry : above the inside bar's high
     - SL    : just below the inside bar's low (previous day's low of the
               buying candle)
     - Target: 1:4 R:R -> book 1/3 (bull market) or 1/2 (bear market)
     - Trail : 10 EMA (then 20 EMA for the final portion)

Usage (standalone):  python stage2_scanner.py [--universe nifty200|nifty500|fno] [--source yahoo|kite|auto]
Also served at /api/stage2 and the "Stage 2" menu in app.py.
"""
import argparse
import io
import json
import os
import threading
import time
from datetime import datetime, timedelta, time as dtime
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
CACHE_DIR = HERE / "cache"
RESULTS_DIR = HERE / "results"

INDEX_URLS = {
    "nifty50": "https://archives.nseindia.com/content/indices/ind_nifty50list.csv",
    "nifty100": "https://archives.nseindia.com/content/indices/ind_nifty100list.csv",
    "nifty200": "https://archives.nseindia.com/content/indices/ind_nifty200list.csv",
    "nifty500": "https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
    # NSE F&O market-lot file: every derivative-eligible underlying. Only the
    # "Derivatives on Individual Securities" section is used (indices dropped).
    "fno": "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv",
}
LABELS = {"nifty50": "Nifty 50", "nifty100": "Nifty 100",
          "nifty200": "Nifty 200", "nifty500": "Nifty 500", "fno": "F&O stocks"}
# Static F&O list used when NSE can't be reached and there is no cache.
# Refresh with:  python stage2_scanner.py --refresh-fno
FNO_STATIC_FILE = HERE / "data" / "fno_stocks.csv"

# ---- rule parameters -------------------------------------------------------
MIN_TURNOVER = 3e7           # Rs 3 cr
NEAR_52W_HIGH = 0.75
THRUST_MIN_PCT = 30.0        # prior run-up (low -> high)
PULLBACK_MIN_PCT = 12.0      # pullback from swing high
LOOKBACK_BARS = 130          # ~6 months for the thrust / swing high
DOJI_BODY_RATIO = 0.10       # |close-open| <= 10% of the bar range
RR_TARGET = 4.0


# ---- universe --------------------------------------------------------------
def parse_fno_mktlots(text):
    """Stock symbols from NSE's fo_mktlots.csv (rows after the
    'Derivatives on Individual Securities' header; index rows skipped)."""
    out, in_stocks = [], False
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        if parts[0].lower().startswith("derivatives on individual securities"):
            in_stocks = True
            continue
        if in_stocks and parts[1] and parts[1].upper() != "SYMBOL":
            out.append(parts[1].upper())
    return sorted(set(out))


def _load_fno():
    CACHE_DIR.mkdir(exist_ok=True)
    cache_file = CACHE_DIR / "fno_constituents.csv"
    fresh = cache_file.exists() and (time.time() - cache_file.stat().st_mtime) < 24 * 3600
    if not fresh:
        try:
            r = requests.get(INDEX_URLS["fno"], timeout=15,
                             headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            r.raise_for_status()
            syms = parse_fno_mktlots(r.text)
            if len(syms) < 100:
                raise RuntimeError(f"only {len(syms)} symbols parsed")
            pd.DataFrame({"Symbol": syms}).to_csv(cache_file, index=False)
        except Exception as e:
            src = cache_file if cache_file.exists() else FNO_STATIC_FILE
            print(f"[stage2] NSE F&O list fetch failed ({e}); using {src.name}")
            cache_file = src
    return pd.read_csv(cache_file)["Symbol"].astype(str).str.strip().str.upper().tolist()


def refresh_fno_static():
    """Re-download the NSE F&O list into data/fno_stocks.csv (the offline fallback)."""
    r = requests.get(INDEX_URLS["fno"], timeout=20,
                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    r.raise_for_status()
    syms = parse_fno_mktlots(r.text)
    FNO_STATIC_FILE.parent.mkdir(exist_ok=True)
    pd.DataFrame({"Symbol": syms}).to_csv(FNO_STATIC_FILE, index=False)
    return syms


def _load_constituents(mode):
    if mode == "fno":
        return _load_fno()
    CACHE_DIR.mkdir(exist_ok=True)
    cache_file = CACHE_DIR / f"{mode}_constituents.csv"
    fresh = cache_file.exists() and (time.time() - cache_file.stat().st_mtime) < 24 * 3600
    if not fresh:
        try:
            r = requests.get(INDEX_URLS[mode], timeout=15,
                             headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            r.raise_for_status()
            cache_file.write_bytes(r.content)
        except Exception as e:
            if not cache_file.exists():
                raise RuntimeError(f"Could not fetch {mode} list and no cache: {e}")
            print(f"[stage2] NSE list fetch failed ({e}); using stale cache")
    df = pd.read_csv(cache_file)
    df.columns = [c.strip() for c in df.columns]
    col = "Symbol" if "Symbol" in df.columns else df.columns[0]
    return df[col].astype(str).str.strip().str.upper().tolist()


def build_universe(mode="nifty200"):
    """Returns (symbols_to_scan, excluded_nifty50, label)."""
    if mode not in INDEX_URLS:
        raise ValueError(f"universe must be one of {list(INDEX_URLS)}")
    symbols = _load_constituents(mode)
    n50 = set(_load_constituents("nifty50"))
    scan = [s for s in symbols if s not in n50]
    return scan, sorted(n50 & set(symbols)), LABELS[mode]


# ---- data ------------------------------------------------------------------
_PERIOD_DAYS = {"1y": 366, "2y": 731, "3y": 1096, "5y": 1827}


def data_client(scanner="stage2", source=None):
    """(client, source) for this scanner - Kite or Yahoo, see data_source.py."""
    from data_source import get_data_client
    _, client, used = get_data_client(source=source, scanner=scanner)
    return client, used


def _fetch_daily_kite(client, symbols, period):
    """Daily OHLCV from Kite (cached per symbol under cache/daily_*.parquet)."""
    from datetime import date, timedelta
    to_d = date.today()
    from_d = to_d - timedelta(days=_PERIOD_DAYS.get(period, 731))
    inst = client.get_nse_equity_instruments()
    tokens = dict(zip(inst["tradingsymbol"], inst["instrument_token"]))
    out = {}
    for n, s in enumerate(symbols, 1):
        tok = tokens.get(s)
        if tok is None:
            continue
        try:
            d = client.get_daily_history(tok, s, from_d, to_d)
        except Exception as e:
            print(f"[data] {s}: {type(e).__name__}: {e}")
            continue
        if d is None or d.empty:
            continue
        d = d.set_index(pd.to_datetime(d["date"]))[["open", "high", "low", "close", "volume"]]
        d = d.dropna(subset=["close"])
        if len(d) >= 60:
            out[s] = d
        if n % 50 == 0 or n == len(symbols):
            print(f"[data] Kite: {n}/{len(symbols)}")
    return out


def _fetch_daily_yahoo(symbols, period, batch):
    import yfinance as yf
    out = {}
    for i in range(0, len(symbols), batch):
        chunk = symbols[i:i + batch]
        tickers = [f"{s}.NS" for s in chunk]
        try:
            raw = yf.download(tickers, period=period, interval="1d", group_by="ticker",
                              auto_adjust=True, progress=False, threads=True)
        except Exception as e:
            print(f"[data] batch {i // batch} failed: {e}")
            continue
        for s, t in zip(chunk, tickers):
            try:
                multi = hasattr(raw.columns, "levels")
                d = raw[t] if multi and t in raw.columns.get_level_values(0) else raw
                if hasattr(d.columns, "levels"):
                    d.columns = d.columns.get_level_values(0)
                d = d.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
                d = d.dropna(subset=["close"])
                if len(d) >= 60:
                    out[s] = d
            except Exception:
                continue
        print(f"[data] Yahoo: {min(i + batch, len(symbols))}/{len(symbols)}")
    return out


# ---- shared per-symbol data cache -------------------------------------------
# Every scanner that uses fetch_daily (Stage 2, AVWAP, Martin Luk, the chart
# pages, scheduled_scan.py) shares one cache keyed by (source, period, SYMBOL),
# not by universe. So after a Nifty 500 scan, a Nifty 100 / 200 scan, an F&O
# scan (for the overlapping names) or another scanner downloads nothing new
# while the data is still fresh. Kept in memory and on disk
# (cache/scan_daily_<source>_<period>_<SYMBOL>.parquet), so the dashboard and
# the scheduled Telegram run share it too.
#
# "Fresh" means:
#   - during market hours (weekdays 09:15-15:45 IST): fetched within the last
#     SCAN_DATA_TTL_MINUTES (scanner/.env, default 5)
#   - otherwise: fetched after the last session settled (15:45 on the most
#     recent weekday), so after-hours / overnight / weekend scans reuse it.
# Pass fresh_data=True (UI "Fresh data" box, ?fresh=1, --fresh-data) to
# re-download anyway.
DATA_TTL_MINUTES = float(os.environ.get("SCAN_DATA_TTL_MINUTES", "5") or 5)
_SESSION_OPEN = dtime(9, 15)
_SESSION_SETTLED = dtime(15, 45)   # daily candle is final a little after the 15:30 close
_mem = {}                          # (source, period, SYMBOL) -> (fetched_ts, DataFrame)
_fetch_lock = threading.RLock()    # one download at a time; a 2nd scan then hits the cache
_tls = threading.local()


def _last_settle(now):
    d = now.date()
    if not (now.weekday() < 5 and now.time() >= _SESSION_SETTLED):
        d -= timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
    return datetime.combine(d, _SESSION_SETTLED)


def _is_fresh(fetched_ts, now=None):
    now = now or datetime.now()
    if now.weekday() < 5 and _SESSION_OPEN <= now.time() < _SESSION_SETTLED:
        return (now.timestamp() - fetched_ts) < DATA_TTL_MINUTES * 60
    return fetched_ts >= _last_settle(now).timestamp()


def _cache_file(source, period, sym):
    safe = "".join(c for c in sym if c.isalnum() or c in "-&_")
    return CACHE_DIR / f"scan_daily_{source}_{period}_{safe}.parquet"


def _cache_get(source, period, sym, now):
    """Fresh cached frame for sym covering `period`, or None. A longer cached
    period (2y) also serves a shorter request (1y), trimmed to that window."""
    want = _PERIOD_DAYS[period]
    for p, days in sorted(_PERIOD_DAYS.items(), key=lambda kv: kv[1]):
        if days < want:
            continue
        key = (source, p, sym)
        hit = _mem.get(key)
        if hit is None:
            f = _cache_file(source, p, sym)
            try:
                if f.exists():
                    d = pd.read_parquet(f).set_index("date")
                    d.index = pd.to_datetime(d.index)
                    hit = (f.stat().st_mtime, d)
                    _mem[key] = hit
            except Exception:
                hit = None
        if hit is None or not _is_fresh(hit[0], now):
            continue
        d = hit[1]
        if days > want:
            cut = pd.Timestamp(now.date() - timedelta(days=want))
            if d.index.tz is not None:
                cut = cut.tz_localize(d.index.tz)
            d = d[d.index >= cut]
        return d.copy()
    return None


def _cache_put(source, period, sym, d):
    ts = time.time()
    d = d.copy()
    d.index.name = "date"
    _mem[(source, period, sym)] = (ts, d)
    f = _cache_file(source, period, sym)
    tmp = f.with_name(f.name + f".tmp{os.getpid()}.{threading.get_ident()}")
    try:
        CACHE_DIR.mkdir(exist_ok=True)
        d.reset_index().to_parquet(tmp)
        os.replace(tmp, f)
    except Exception as e:
        print(f"[data] could not write {f.name}: {e}")
        try:
            tmp.unlink()
        except Exception:
            pass


def last_fetch_stats():
    """{'from_cache', 'downloaded', 'fresh_data'} for this thread's last fetch_daily()."""
    return dict(getattr(_tls, "stats", {}) or {})


def fetch_daily(symbols, period="2y", batch=40, scanner="stage2", source=None, client=None,
                fresh_data=False):
    """Daily OHLCV for each NSE symbol -> {symbol: DataFrame indexed by date}.
    `source` is auto|kite|yahoo (None = per-scanner / DATA_SOURCE setting).
    Uses the shared per-symbol cache above; only stale/missing symbols are
    downloaded (all of them when fresh_data=True)."""
    if client is None or source not in ("kite", "yahoo"):
        client, source = data_client(scanner, source)
    symbols = list(dict.fromkeys(symbols))
    use_cache = period in _PERIOD_DAYS
    with _fetch_lock:
        now = datetime.now()
        out = {}
        if use_cache and not fresh_data:
            for s in symbols:
                d = _cache_get(source, period, s, now)
                if d is not None:
                    out[s] = d
        missing = [s for s in symbols if s not in out]
        if missing:
            print(f"[data] {len(symbols) - len(missing)} from cache, downloading {len(missing)} "
                  f"({source}, {period})")
            if source == "kite":
                got = _fetch_daily_kite(client, missing, period)
            else:
                got = _fetch_daily_yahoo(missing, period, batch)
            for s, d in got.items():
                if use_cache:
                    _cache_put(source, period, s, d)
                out[s] = d
        else:
            print(f"[data] all {len(symbols)} symbols from cache ({source}, {period})")
        _tls.stats = {"from_cache": len(symbols) - len(missing), "downloaded": len(missing),
                      "fresh_data": bool(fresh_data)}
    return {s: out[s] for s in symbols if s in out}


def fetch_symbol_daily(symbol, period="1y", scanner="stage2", source=None):
    """One NSE stock or index ('NIFTY 50') -> (DataFrame indexed by date, source)."""
    client, used = data_client(scanner, source)
    if used == "kite" and " " in symbol:
        from datetime import date, timedelta
        idx = client.get_nse_index_instruments()
        row = idx[idx["tradingsymbol"] == symbol.upper()]
        if row.empty:
            return pd.DataFrame(), used
        to_d = date.today()
        d = client.get_daily_history(int(row["instrument_token"].iloc[0]), symbol.upper(),
                                     to_d - timedelta(days=_PERIOD_DAYS.get(period, 366)), to_d)
        if d is None or d.empty:
            return pd.DataFrame(), used
        return d.set_index(pd.to_datetime(d["date"]))[["open", "high", "low", "close", "volume"]], used
    if used == "yahoo" and symbol.upper() == "NIFTY 50":
        import yfinance as yf
        d = yf.download("^NSEI", period=period, interval="1d", auto_adjust=True, progress=False)
        if hasattr(d.columns, "levels"):
            d.columns = d.columns.get_level_values(0)
        return d.rename(columns=str.lower).dropna(subset=["close"]), used
    out = fetch_daily([symbol.upper()], period=period, scanner=scanner, source=used, client=client)
    return out.get(symbol.upper(), pd.DataFrame()), used


# ---- rules -----------------------------------------------------------------
def _ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def analyze(sym, d):
    """Returns a result dict if the symbol passes the Stage 2 filter, else None."""
    d = d.copy()
    d.index = pd.to_datetime(d.index).tz_localize(None)
    close, vol = d["close"], d["volume"]
    c, v = float(close.iloc[-1]), float(vol.iloc[-1])

    # liquidity
    avg_turn50 = float(vol.rolling(50).mean().iloc[-1]) * c
    if not (avg_turn50 >= MIN_TURNOVER and v * c >= MIN_TURNOVER):
        return None

    # weekly series from daily (current partial week included, as Chartink does)
    wk = d.resample("W-FRI").agg({"high": "max", "close": "last"}).dropna()
    if len(wk) < 30:
        return None
    wsma10 = float(wk["close"].rolling(10).mean().iloc[-1])
    wsma30 = float(wk["close"].rolling(30).mean().iloc[-1])
    hi52 = float(wk["high"].tail(52).max())
    sma50 = float(close.rolling(50).mean().iloc[-1])

    if not (c >= NEAR_52W_HIGH * hi52 and c >= wsma10 and wsma10 >= wsma30 and c >= sma50):
        return None

    ema10, ema20 = float(_ema(close, 10).iloc[-1]), float(_ema(close, 20).iloc[-1])

    # ---- setup layer ----
    tail = d.tail(LOOKBACK_BARS)
    hi_pos = int(np.argmax(tail["high"].values))
    swing_high = float(tail["high"].iloc[hi_pos])
    swing_date = tail.index[hi_pos]
    before = tail.iloc[:hi_pos + 1]
    swing_low = float(before["low"].min()) if len(before) else np.nan
    thrust = (swing_high / swing_low - 1) * 100 if swing_low > 0 else 0.0
    after = tail.iloc[hi_pos:]
    pull_low = float(after["low"].min())
    pullback = (swing_high - pull_low) / swing_high * 100
    pull_days = len(after) - 1

    bar, mother = d.iloc[-1], d.iloc[-2]
    rng = float(bar["high"] - bar["low"])
    inside = bar["high"] <= mother["high"] and bar["low"] >= mother["low"]
    doji = rng > 0 and abs(bar["close"] - bar["open"]) <= DOJI_BODY_RATIO * rng
    doji_inside = bool(doji and bar["high"] <= mother["high"] and bar["low"] >= mother["low"])
    pattern = "Inside Bar" if inside else ("Doji" if doji_inside else "")

    entry = sl = t1 = risk_pct = None
    setup = bool(thrust >= THRUST_MIN_PCT and pullback >= PULLBACK_MIN_PCT and (inside or doji_inside))
    if setup:
        entry = float(bar["high"])
        sl = float(bar["low"])
        risk = entry - sl
        t1 = entry + RR_TARGET * risk
        risk_pct = risk / entry * 100

    if setup:
        status = "SETUP"
    elif thrust >= THRUST_MIN_PCT and pullback >= PULLBACK_MIN_PCT:
        status = "WATCH (pullback ok, waiting inside bar)"
    elif thrust >= THRUST_MIN_PCT:
        status = "WATCH (thrust done, shallow pullback)"
    else:
        status = "STAGE 2"

    r2 = lambda x: None if x is None else round(float(x), 2)
    return {
        "symbol": sym, "status": status, "setup": setup,
        "close": r2(c), "pct_change": r2((c / float(close.iloc[-2]) - 1) * 100),
        "turnover_cr": r2(v * c / 1e7), "avg_turnover50_cr": r2(avg_turn50 / 1e7),
        "pct_of_52w_high": r2(c / hi52 * 100), "hi52w": r2(hi52),
        "wsma10": r2(wsma10), "wsma30": r2(wsma30), "sma50": r2(sma50),
        "ema10": r2(ema10), "ema20": r2(ema20),
        "above_ema10_20": bool(c >= ema10 and c >= ema20),
        "thrust_pct": r2(thrust), "swing_high": r2(swing_high),
        "swing_high_date": swing_date.date().isoformat(),
        "pullback_pct": r2(pullback), "pullback_days": pull_days,
        "pattern": pattern,
        "entry": r2(entry), "sl": r2(sl), "target_1to4": r2(t1), "risk_pct": r2(risk_pct),
        "trail": "10 EMA -> then 20 EMA",
        "last_bar": d.index[-1].date().isoformat(),
        "bar_high": r2(bar["high"]), "bar_low": r2(bar["low"]),
    }


def scan_stage2(universe_mode="nifty200", source=None, fresh_data=False):
    from data_source import source_label
    symbols, excluded, label = build_universe(universe_mode)
    client, used = data_client("stage2", source)
    data = fetch_daily(symbols, scanner="stage2", source=used, client=client, fresh_data=fresh_data)
    data_cache = last_fetch_stats()
    rows = []
    for s, d in data.items():
        try:
            r = analyze(s, d)
        except Exception as e:
            print(f"[stage2] {s}: {type(e).__name__}: {e}")
            continue
        if r:
            rows.append(r)
    order = {"SETUP": 0}
    rows.sort(key=lambda r: (order.get(r["status"], 1 if r["status"].startswith("WATCH") else 2),
                             -(r["thrust_pct"] or 0)))
    return {
        "generated_at": datetime.now().isoformat(),
        "source": source_label(used), "data_source": used,
        "universe": universe_mode, "universe_label": label,
        "universe_size": len(symbols), "scanned": len(data),
        "excluded_nifty50": excluded,
        "num_results": len(rows),
        "num_setups": sum(1 for r in rows if r["setup"]),
        "num_watch": sum(1 for r in rows if r["status"].startswith("WATCH")),
        "data_cache": data_cache,
        "results": rows,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--universe", default="nifty200", choices=list(INDEX_URLS))
    from data_source import add_source_argument
    add_source_argument(ap)
    ap.add_argument("--fresh-data", action="store_true",
                    help="re-download prices instead of using the shared cache")
    ap.add_argument("--refresh-fno", action="store_true",
                    help="re-download the NSE F&O stock list into data/fno_stocks.csv and exit")
    args = ap.parse_args()
    if args.refresh_fno:
        syms = refresh_fno_static()
        print(f"Saved {len(syms)} F&O stocks to {FNO_STATIC_FILE}")
        return
    p = scan_stage2(args.universe, args.source, fresh_data=args.fresh_data)
    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    (RESULTS_DIR / f"stage2_{stamp}.json").write_text(json.dumps(p, indent=2))
    df = pd.DataFrame(p["results"])
    if len(df):
        df.to_csv(RESULTS_DIR / f"stage2_{stamp}.csv", index=False)
        show = ["symbol", "status", "close", "pct_of_52w_high", "thrust_pct",
                "pullback_pct", "pattern", "entry", "sl", "target_1to4"]
        print(df[show].to_string(index=False))
    print(f"\n{p['universe_label']} ex-Nifty50: scanned {p['scanned']}/{p['universe_size']}, "
          f"{p['num_results']} pass Stage 2, {p['num_setups']} setups, {p['num_watch']} watch.")
    print(f"Data source: {p['source']}. Saved to {RESULTS_DIR}")


if __name__ == "__main__":
    main()
