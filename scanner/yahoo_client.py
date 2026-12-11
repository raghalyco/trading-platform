"""
Yahoo Finance data client — a drop-in stand-in for KiteDataClient.

Used when Kite isn't available (no login today, lapsed API subscription,
"Invalid api_key", ...) or when you force it with DATA_SOURCE=yahoo in
scanner/.env. It exposes the same methods the scanners already call on
KiteDataClient (get_daily_history, get_history, get_quotes, the instrument
lookups) and returns DataFrames in the same shape
(date, open, high, low, close, volume — naive IST timestamps), so the
scanner code doesn't need to know which source it is talking to.

What Yahoo can't do (these degrade gracefully, they don't crash):
  - Live option quotes / option chain LTPs (no NFO data on Yahoo).
  - A handful of NSE sector indices have no history on Yahoo
    (Pvt Bank, Media, Healthcare, Consumer Durables, Oil & Gas) and are
    skipped by Sector Analysis.
  - Prices can be delayed during market hours; intraday history is limited
    (1-minute: last ~30 days, 5/15/30-minute: last ~60 days).

Data is cached under cache/ with a "yf_" prefix so it never mixes with the
Kite cache files.
"""
import os
import re
import threading
import time
import zlib
from datetime import date, datetime, timedelta

import pandas as pd

import config

try:
    import yfinance as yf
except ImportError:  # surfaced with a clear message on first use
    yf = None


_EMPTY_COLS = ["date", "open", "high", "low", "close", "volume"]
_IST = "Asia/Kolkata"

# Kite index tradingsymbol -> Yahoo ticker. Only indices that actually have
# daily history on Yahoo are listed (checked Dec 2026); ones that return a
# single row (e.g. NIFTY PVT BANK, NIFTY MEDIA) are left out on purpose.
INDEX_TICKERS = {
    "NIFTY 50": "^NSEI",
    "NIFTY BANK": "^NSEBANK",
    "NIFTY IT": "^CNXIT",
    "NIFTY AUTO": "^CNXAUTO",
    "NIFTY FMCG": "^CNXFMCG",
    "NIFTY METAL": "^CNXMETAL",
    "NIFTY PHARMA": "^CNXPHARMA",
    "NIFTY PSU BANK": "^CNXPSUBANK",
    "NIFTY REALTY": "^CNXREALTY",
    "NIFTY FIN SERVICE": "NIFTY_FIN_SERVICE.NS",
    "NIFTY ENERGY": "^CNXENERGY",
    "NIFTY INFRA": "^CNXINFRA",
    "NIFTY MNC": "^CNXMNC",
    "NIFTY PSE": "^CNXPSE",
    "NIFTY CONSUMPTION": "^CNXCONSUM",
    "NIFTY NEXT 50": "^NSMIDCP",
    "NIFTY 100": "^CNX100",
    "NIFTY 200": "^CNX200",
    "NIFTY 500": "^CRSLDX",
    "NIFTY MIDCAP 50": "^NSEMDCP50",
    "NIFTY MIDCAP 150": "NIFTYMIDCAP150.NS",
    "INDIA VIX": "^INDIAVIX",
    "SENSEX": "^BSESN",
}

# Kite appends the trading series to some symbols (e.g. "XYZ-BE", "ABC-SM");
# Yahoo lists them under the plain symbol. Real hyphenated names such as
# BAJAJ-AUTO are kept as-is.
_SERIES_SUFFIX = re.compile(r"-(BE|BZ|SM|ST|BL|E1|IL|IT|GB|GS|RR|SG|TB|IV|MF|N\d|Y\d)$")

# Kite interval -> (Yahoo interval, pandas resample rule or None, max days back)
_INTERVALS = {
    "minute": ("1m", None, 29),
    "3minute": ("1m", "3min", 29),
    "5minute": ("5m", None, 59),
    "10minute": ("5m", "10min", 59),
    "15minute": ("15m", None, 59),
    "30minute": ("30m", None, 59),
    "60minute": ("60m", None, 729),
}

# Re-fetch today's still-forming daily candle at most this often per symbol,
# so a dashboard warming several scanners back to back doesn't re-download
# the same 500 symbols each time.
_LIVE_DAILY_TTL_SECONDS = 5 * 60


def _require_yf():
    if yf is None:
        raise RuntimeError("yfinance is not installed in this venv - run: pip install yfinance")


def yahoo_ticker(tradingsymbol: str) -> str:
    """Kite tradingsymbol (equity or index name) -> Yahoo ticker."""
    sym = str(tradingsymbol).strip().upper()
    if sym in INDEX_TICKERS:
        return INDEX_TICKERS[sym]
    if sym.startswith("^") or sym.endswith((".NS", ".BO")):
        return sym
    return _SERIES_SUFFIX.sub("", sym) + ".NS"


def _synthetic_token(symbol: str) -> int:
    """Stable integer stand-in for a Kite instrument_token (some callers
    int() it). Only used when no cached Kite instrument dump exists."""
    return zlib.crc32(symbol.encode("utf-8")) & 0x7FFFFFFF


def _normalise(raw: pd.DataFrame, daily: bool) -> pd.DataFrame:
    """yfinance history() frame -> Kite-shaped frame."""
    if raw is None or raw.empty:
        return pd.DataFrame(columns=_EMPTY_COLS)
    df = raw.rename(columns=str.lower)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0].lower() for c in df.columns]
    df = df[[c for c in ("open", "high", "low", "close", "volume") if c in df.columns]].copy()
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_convert(_IST).tz_localize(None)
    if daily:
        idx = idx.normalize()
    df.insert(0, "date", idx)
    df = df.dropna(subset=["open", "high", "low", "close"])
    df["volume"] = df.get("volume", 0).fillna(0).astype("int64")
    return df.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)


class _RateLimiter:
    """Thread-safe minimum spacing between Yahoo requests."""

    def __init__(self, requests_per_second: float):
        self.min_interval = 1.0 / requests_per_second
        self._last = 0.0
        self._lock = threading.Lock()

    def wait(self):
        with self._lock:
            elapsed = time.time() - self._last
            if elapsed < self.min_interval:
                time.sleep(self.min_interval - elapsed)
            self._last = time.time()


class _YahooQuoteShim:
    """Mimics the two KiteConnect calls a few modules make directly
    (client.kite.quote / client.kite.ltp) for NSE equities and indices.
    Option (NFO/BFO) quotes aren't available on Yahoo and raise, which those
    callers already catch and treat as "no price"."""

    def __init__(self, client: "YahooDataClient"):
        self._client = client

    def quote(self, keys):
        if isinstance(keys, str):
            keys = [keys]
        keys = list(keys)
        unsupported = [k for k in keys if not str(k).upper().startswith(("NSE:", "BSE:"))]
        if unsupported:
            raise RuntimeError(f"Yahoo Finance has no quotes for {unsupported[:3]} "
                               f"(option/derivative quotes need Kite).")
        syms = [str(k).split(":", 1)[1] for k in keys]
        snap = self._client._snapshot(syms)
        out = {}
        for key, sym in zip(keys, syms):
            s = snap.get(sym)
            if not s:
                continue
            out[key] = {
                "last_price": s["last_price"],
                "volume": s.get("volume"),
                "net_change": (s["last_price"] - s["prev_close"]) if s.get("prev_close") else None,
                "ohlc": {"open": s.get("open"), "high": s.get("high"),
                         "low": s.get("low"), "close": s.get("prev_close")},
            }
        return out

    def ltp(self, keys):
        return {k: {"last_price": v["last_price"]} for k, v in self.quote(keys).items()}


class YahooDataClient:
    source = "yahoo"

    def __init__(self):
        _require_yf()
        self.limiter = _RateLimiter(getattr(config, "YAHOO_REQUESTS_PER_SECOND", 4.0))
        self.kite = _YahooQuoteShim(self)
        self._bulk_lock = threading.Lock()
        self._last_bulk = 0.0
        os.makedirs(config.CACHE_DIR, exist_ok=True)

    # ---------------------------------------------------------------- #
    # Instruments / universe
    # ---------------------------------------------------------------- #
    def get_nse_equity_instruments(self) -> pd.DataFrame:
        """Reuses the last Kite instrument dump if one is cached (any age —
        listings barely change), otherwise builds the list from NSE's public
        EQUITY_L.csv."""
        kite_cache = os.path.join(config.CACHE_DIR, "instruments_nse.parquet")
        if os.path.exists(kite_cache):
            return pd.read_parquet(kite_cache)

        yf_cache = os.path.join(config.CACHE_DIR, "yf_instruments_nse.parquet")
        if os.path.exists(yf_cache) and (time.time() - os.path.getmtime(yf_cache)) < 7 * 86400:
            return pd.read_parquet(yf_cache)

        import io
        import requests
        resp = requests.get(
            "https://archives.nseindia.com/content/equities/EQUITY_L.csv",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            timeout=20,
        )
        resp.raise_for_status()
        raw = pd.read_csv(io.BytesIO(resp.content))
        raw.columns = [c.strip().upper() for c in raw.columns]
        raw = raw[raw["SERIES"].astype(str).str.strip().isin(["EQ", "BE", "BZ"])]
        df = pd.DataFrame({
            "tradingsymbol": raw["SYMBOL"].astype(str).str.strip().str.upper(),
            "name": raw["NAME OF COMPANY"].astype(str).str.strip().str.upper(),
        })
        df.insert(0, "instrument_token", df["tradingsymbol"].map(_synthetic_token))
        df = df.reset_index(drop=True)
        df.to_parquet(yf_cache)
        return df

    def get_nse_index_instruments(self) -> pd.DataFrame:
        rows = [{"instrument_token": _synthetic_token(n), "tradingsymbol": n, "name": n}
                for n in INDEX_TICKERS]
        return pd.DataFrame(rows)

    def get_nfo_instruments(self, force_refresh: bool = False) -> pd.DataFrame:
        """Yahoo has no F&O contract list. Falls back to the last cached Kite
        NFO dump (strike steps / lot sizes are still useful), else empty.
        force_refresh is accepted for parity with KiteDataClient but can't do
        anything here: only a Kite login refreshes the dump. Callers roll a
        stale dump forward instead (breakout_radar.load_nfo_options)."""
        kite_cache = os.path.join(config.CACHE_DIR, "instruments_nfo.parquet")
        if os.path.exists(kite_cache):
            return pd.read_parquet(kite_cache)
        return pd.DataFrame(columns=["instrument_token", "tradingsymbol", "name", "expiry",
                                     "strike", "lot_size", "instrument_type", "segment"])

    def get_fno_underlying_names(self) -> list:
        cache_file = os.path.join(config.CACHE_DIR, "fno_underlyings.parquet")
        if os.path.exists(cache_file):
            return pd.read_parquet(cache_file)["name"].tolist()
        nfo = self.get_nfo_instruments()
        if nfo.empty:
            raise RuntimeError("F&O universe needs a cached Kite NFO dump; none found. "
                               "Use UNIVERSE_MODE=nifty200/nifty500 with Yahoo instead.")
        return sorted(nfo[nfo["instrument_type"] == "FUT"]["name"].dropna().unique().tolist())

    # ---------------------------------------------------------------- #
    # Historical candles
    # ---------------------------------------------------------------- #
    def _download(self, tradingsymbol, start, end, interval) -> pd.DataFrame:
        self.limiter.wait()
        try:
            raw = yf.Ticker(yahoo_ticker(tradingsymbol)).history(
                start=start, end=end, interval=interval, auto_adjust=False, actions=False,
            )
        except Exception as e:
            print(f"  [warn] yahoo history failed for {tradingsymbol} ({interval}): {e}")
            return pd.DataFrame(columns=_EMPTY_COLS)
        return _normalise(raw, daily=interval == "1d")

    def _refresh_cached_tails(self) -> bool:
        """Bulk-update the last 5 sessions of every yf_daily_* cache file
        (100 tickers per Yahoo request). Runs at most once per TTL; other
        threads wait for the one doing it. Returns True if a refresh ran or
        just finished."""
        with self._bulk_lock:
            if time.time() - self._last_bulk < _LIVE_DAILY_TTL_SECONDS:
                return True
            prefix = "yf_daily_"
            syms = [f[len(prefix):-len(".parquet")] for f in os.listdir(config.CACHE_DIR)
                    if f.startswith(prefix) and f.endswith(".parquet")]
            for i in range(0, len(syms), 100):
                batch = syms[i:i + 100]
                tickers = {yahoo_ticker(s): s for s in batch}
                self.limiter.wait()
                try:
                    raw = yf.download(list(tickers), period="5d", interval="1d", group_by="ticker",
                                      auto_adjust=False, progress=False, threads=True)
                except Exception as e:
                    print(f"  [warn] yahoo bulk refresh failed ({batch[0]}...): {e}")
                    continue
                if raw is None or raw.empty:
                    continue
                for ticker, sym in tickers.items():
                    try:
                        part = raw[ticker] if isinstance(raw.columns, pd.MultiIndex) else raw
                        new_df = _normalise(part, daily=True)
                        if new_df.empty:
                            continue
                        path = os.path.join(config.CACHE_DIR, f"{prefix}{sym}.parquet")
                        old = pd.read_parquet(path)
                        old["date"] = pd.to_datetime(old["date"])
                        attrs = dict(old.attrs)
                        df = (pd.concat([old, new_df]).sort_values("date")
                              .drop_duplicates("date", keep="last").reset_index(drop=True))
                        df.attrs.update(attrs)
                        tmp = path + f".tmp.{os.getpid()}.{threading.get_ident()}"
                        df.to_parquet(tmp)
                        os.replace(tmp, path)
                    except Exception:
                        continue
            self._last_bulk = time.time()
            return True

    def get_daily_history(self, instrument_token, tradingsymbol, from_date, to_date) -> pd.DataFrame:
        cache_file = os.path.join(config.CACHE_DIR, f"yf_daily_{tradingsymbol}.parquet")
        today = date.today()
        cached = None
        if os.path.exists(cache_file):
            try:
                cached = pd.read_parquet(cache_file)
                cached["date"] = pd.to_datetime(cached["date"])
            except Exception:
                cached = None

        fetch_from = from_date
        if cached is not None and not cached.empty:
            have_from = cached["date"].min().date()
            have_to = cached["date"].max().date()
            fresh = (time.time() - os.path.getmtime(cache_file)) < _LIVE_DAILY_TTL_SECONDS
            # The cache "covers" from_date if it starts on/before it, or if it
            # was itself fetched from that far back (stock listed later).
            requested_from = cached.attrs.get("requested_from")
            covers_start = (have_from <= from_date + timedelta(days=7)) or (
                bool(requested_from) and date.fromisoformat(requested_from) <= from_date)
            if covers_start and not fresh and to_date >= today:
                # Refresh the last few days of EVERY cached symbol in a few
                # bulk downloads, instead of one request per symbol per scan.
                if self._refresh_cached_tails():
                    try:
                        refreshed = pd.read_parquet(cache_file)
                        refreshed["date"] = pd.to_datetime(refreshed["date"])
                        fresh = (time.time() - os.path.getmtime(cache_file)) < _LIVE_DAILY_TTL_SECONDS
                        if fresh:
                            cached = refreshed
                            have_to = cached["date"].max().date()
                    except Exception:
                        pass
            if covers_start:
                if (to_date < today and have_to >= to_date) or fresh:
                    mask = (cached["date"].dt.date >= from_date) & (cached["date"].dt.date <= to_date)
                    return cached.loc[mask].reset_index(drop=True)
                # Only the tail is missing / still live.
                fetch_from = min(have_to, to_date)

        new_df = self._download(tradingsymbol, fetch_from, to_date + timedelta(days=1), "1d")
        if cached is not None and not cached.empty and fetch_from != from_date:
            df = pd.concat([cached, new_df]) if not new_df.empty else cached
            requested_from = cached.attrs.get("requested_from", str(cached["date"].min().date()))
        else:
            df = new_df
            requested_from = str(from_date)
        if df.empty:
            return pd.DataFrame(columns=_EMPTY_COLS)
        df = df.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
        df.attrs["requested_from"] = requested_from
        tmp = cache_file + f".tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            df.to_parquet(tmp)
            os.replace(tmp, cache_file)
        except Exception as e:
            print(f"  [warn] failed writing cache {cache_file}: {e}")
        mask = (df["date"].dt.date >= from_date) & (df["date"].dt.date <= to_date)
        return df.loc[mask].reset_index(drop=True)

    def get_history(self, instrument_token, tradingsymbol, interval: str,
                    from_dt: datetime, to_dt: datetime) -> pd.DataFrame:
        if interval == "day":
            return self.get_daily_history(instrument_token, tradingsymbol,
                                          from_dt.date(), to_dt.date())
        if interval not in _INTERVALS:
            raise ValueError(f"Unsupported interval for Yahoo: {interval}")
        yf_interval, resample_rule, max_days = _INTERVALS[interval]

        cache_file = os.path.join(config.CACHE_DIR, f"yf_{interval}_{tradingsymbol}.parquet")
        if os.path.exists(cache_file) and (time.time() - os.path.getmtime(cache_file)) < 600:
            try:
                cached = pd.read_parquet(cache_file)
                hit = cached[(cached["date"] >= from_dt) & (cached["date"] <= to_dt)]
                if not hit.empty:
                    return hit.reset_index(drop=True)
            except Exception:
                pass

        earliest = datetime.now() - timedelta(days=max_days)
        start = max(from_dt, earliest)
        if start >= to_dt:
            return pd.DataFrame(columns=_EMPTY_COLS)
        # 1-minute bars: Yahoo serves at most ~8 days per request.
        step = timedelta(days=7) if yf_interval == "1m" else (to_dt - start) + timedelta(days=1)
        chunks, cur = [], start
        while cur < to_dt:
            end = min(cur + step, to_dt + timedelta(days=1))
            chunks.append(self._download(tradingsymbol, cur, end, yf_interval))
            cur = end
        df = pd.concat([c for c in chunks if not c.empty]) if any(not c.empty for c in chunks) \
            else pd.DataFrame(columns=_EMPTY_COLS)
        if df.empty:
            return df
        df = df.sort_values("date").drop_duplicates("date").reset_index(drop=True)
        if resample_rule:
            df = (df.set_index("date")
                    .resample(resample_rule, origin="start_day", offset="15min")
                    .agg({"open": "first", "high": "max", "low": "min",
                          "close": "last", "volume": "sum"})
                    .dropna(subset=["open"]).reset_index())
        try:
            df.to_parquet(cache_file)
        except Exception:
            pass
        return df[(df["date"] >= from_dt) & (df["date"] <= to_dt)].reset_index(drop=True)

    # ---------------------------------------------------------------- #
    # Quotes
    # ---------------------------------------------------------------- #
    def _snapshot(self, tradingsymbols: list) -> dict:
        """{symbol: {last_price, prev_close, open, high, low, volume}} from the
        last two daily bars, fetched in bulk."""
        out = {}
        syms = [s for s in dict.fromkeys(tradingsymbols) if s]
        for i in range(0, len(syms), 100):
            batch = syms[i:i + 100]
            tickers = {yahoo_ticker(s): s for s in batch}
            self.limiter.wait()
            try:
                raw = yf.download(list(tickers), period="5d", interval="1d", group_by="ticker",
                                  auto_adjust=False, progress=False, threads=True)
            except Exception as e:
                print(f"  [warn] yahoo quote batch failed ({batch[0]}...): {e}")
                continue
            for ticker, sym in tickers.items():
                try:
                    part = raw[ticker] if isinstance(raw.columns, pd.MultiIndex) else raw
                    part = part.dropna(subset=["Close"])
                except Exception:
                    continue
                if part.empty:
                    continue
                last = part.iloc[-1]
                prev_close = float(part["Close"].iloc[-2]) if len(part) >= 2 else None
                out[sym] = {
                    "last_price": float(last["Close"]),
                    "prev_close": prev_close,
                    "open": float(last["Open"]), "high": float(last["High"]),
                    "low": float(last["Low"]),
                    "volume": int(last["Volume"]) if pd.notna(last.get("Volume")) else None,
                }
        return out

    def get_quotes(self, tradingsymbols: list) -> dict:
        """Same shape as KiteDataClient.get_quotes."""
        out = {}
        for sym, s in self._snapshot(tradingsymbols).items():
            lp, pc = s["last_price"], s["prev_close"]
            out[sym] = {
                "last_price": lp,
                "prev_close": pc,
                "pct_change": (lp - pc) / pc * 100 if pc else None,
            }
        return out
