"""
Yahoo Finance data feed - free fallback when Kite isn't logged in / available.

Gives the signal engine real NIFTY / SENSEX / INDIA VIX candles instead of
the synthetic simulator. Limits to keep in mind:
  - Prices can lag the exchange by a few minutes during market hours.
  - 1-minute history only covers the last ~30 days, 5/15-minute the last
    ~60 days (so backtests further back than that need Kite).
  - No option quotes: get_option_ltp / get_option_ohlcv_1m are deliberately
    not implemented, so premium-based features fall back to their
    Black-Scholes estimates exactly as they do on the simulator.
The background auto-capture loop stays off on this feed (it only runs when
DATA_SOURCE == "kite"), so delayed Yahoo data never writes trades into the
journal.
"""

from datetime import datetime, timedelta

import pandas as pd

from app.data_feed.base import DataFeed

try:
    import yfinance as yf
except ImportError:
    yf = None


TICKERS = {
    "NIFTY": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "SENSEX": "^BSESN",
    "INDIA VIX": "^INDIAVIX",
}

# Kite interval -> (Yahoo interval, resample rule, max days back on Yahoo)
_INTERVALS = {
    "minute": ("1m", None, 29),
    "3minute": ("1m", "3min", 29),
    "5minute": ("5m", None, 59),
    "15minute": ("15m", None, 59),
    "30minute": ("30m", None, 59),
    "60minute": ("60m", None, 729),
    "day": ("1d", None, 3650),
}

_COLS = ["timestamp", "open", "high", "low", "close", "volume"]


class YahooFeed(DataFeed):
    def __init__(self):
        if yf is None:
            raise RuntimeError("yfinance not installed - pip install yfinance")

    @staticmethod
    def _ticker(symbol: str) -> str:
        t = TICKERS.get(symbol.upper())
        if t is None:
            raise ValueError(f"No Yahoo ticker mapped for {symbol}; add it to TICKERS in yahoo_feed.py")
        return t

    def _fetch(self, symbol: str, start: datetime, end: datetime, interval: str) -> pd.DataFrame:
        raw = yf.Ticker(self._ticker(symbol)).history(
            start=start, end=end, interval=interval, auto_adjust=False, actions=False,
        )
        if raw is None or raw.empty:
            return pd.DataFrame(columns=_COLS)
        df = raw.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].copy()
        idx = pd.DatetimeIndex(df.index)
        if idx.tz is not None:
            idx = idx.tz_convert("Asia/Kolkata").tz_localize(None)
        df.insert(0, "timestamp", idx)
        df["volume"] = df["volume"].fillna(0).astype("int64")
        return df.dropna(subset=["close"]).reset_index(drop=True)

    def get_ohlcv_1m(self, symbol: str, lookback_minutes: int = 120) -> pd.DataFrame:
        to_dt = datetime.now() + timedelta(days=1)
        df = self._fetch(symbol, to_dt - timedelta(days=6), to_dt, "1m")
        if df.empty:
            raise RuntimeError(f"Yahoo returned 0 one-minute candles for {symbol} in the last 5 days.")
        return df.tail(lookback_minutes).reset_index(drop=True)

    def get_ohlcv_history(self, symbol: str, days: int = 90,
                          interval: str = "5minute",
                          end_date: datetime | None = None) -> pd.DataFrame:
        if interval not in _INTERVALS:
            raise ValueError(f"Unsupported interval for Yahoo: {interval}")
        yf_interval, resample_rule, max_days = _INTERVALS[interval]
        to_dt = end_date or datetime.now()
        earliest = datetime.now() - timedelta(days=max_days)
        from_dt = max(to_dt - timedelta(days=days), earliest)
        if from_dt >= to_dt:
            raise RuntimeError(
                f"Yahoo only keeps {interval} data for the last ~{max_days} days; "
                f"this window needs Kite.")
        step = timedelta(days=7) if yf_interval == "1m" else (to_dt - from_dt) + timedelta(days=1)
        parts, cur = [], from_dt
        while cur < to_dt:
            end = min(cur + step, to_dt + timedelta(days=1))
            parts.append(self._fetch(symbol, cur, end, yf_interval))
            cur = end
        parts = [p for p in parts if not p.empty]
        if not parts:
            raise RuntimeError(f"Yahoo returned 0 candles for {symbol} over {days}d ({interval}).")
        df = pd.concat(parts).drop_duplicates(subset=["timestamp"]).sort_values("timestamp")
        if resample_rule:
            df = (df.set_index("timestamp")
                    .resample(resample_rule, origin="start_day", offset="15min")
                    .agg({"open": "first", "high": "max", "low": "min",
                          "close": "last", "volume": "sum"})
                    .dropna(subset=["open"]).reset_index())
        df = df[(df["timestamp"] >= from_dt) & (df["timestamp"] <= to_dt)]
        return df[_COLS].reset_index(drop=True)

    def get_spot_price(self, symbol: str) -> float:
        return float(self.get_ohlcv_1m(symbol, 1)["close"].iloc[-1])

    def get_vix(self) -> float:
        return float(self.get_ohlcv_1m("INDIA VIX", 1)["close"].iloc[-1])

    def is_expiry_day(self, symbol: str) -> bool:
        # Same rule as KiteFeed (weekly expiry on Tuesday as of the 2026 cycle).
        return datetime.now().weekday() == 1
