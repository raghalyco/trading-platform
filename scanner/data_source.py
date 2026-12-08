"""
Picks the market-data client for every scanner: Kite or Yahoo Finance.

    kite, client, source = get_data_client(scanner="luk")

`client` has the same methods either way (KiteDataClient or
YahooDataClient). `kite` is the raw KiteConnect session, or None when
running on Yahoo.

Which source is used, highest priority first:
  1. an explicit `source=` argument (the standalone scripts pass their
     --source command-line flag here)
  2. a per-scanner override in scanner/.env, e.g. DATA_SOURCE_LUK=kite
     (names: DASHBOARD, BACKTEST, STAGE2, LUK, AVWAP)
  3. DATA_SOURCE in scanner/.env
  4. auto

Values:
  auto  - Kite if today's cached login works (never prompts), else Yahoo
  kite  - Kite only (prompts for the daily login if needed, fails loudly)
  yahoo - Yahoo Finance only (free, no Kite credentials needed)
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# Standalone scripts (luk_scanner.py, stage2_scanner.py, ...) don't load
# scanner/.env themselves, so do it here. Never overrides real env vars.
load_dotenv(dotenv_path=Path(__file__).resolve().parent / ".env")

import config  # noqa: E402

VALID_SOURCES = ("auto", "kite", "yahoo")

# One client per resolved choice per process, so a Flask app doesn't log in
# again (or rebuild a client) on every request.
_cache = {}


def _kite_ready() -> bool:
    placeholders = {"", "your_api_key_here", "your_api_secret_here"}
    return config.KITE_API_KEY not in placeholders and config.KITE_API_SECRET not in placeholders


def resolve_source(source: str = None, scanner: str = None) -> str:
    """Returns the requested source (auto | kite | yahoo) before connecting."""
    chosen = source
    if not chosen and scanner:
        chosen = os.environ.get(f"DATA_SOURCE_{scanner.upper()}", "")
    if not chosen:
        chosen = os.environ.get("DATA_SOURCE", "") or config.DATA_SOURCE
    chosen = (chosen or "auto").strip().lower()
    if chosen not in VALID_SOURCES:
        print(f"[warn] Unknown data source {chosen!r}; using auto.")
        chosen = "auto"
    return chosen


def get_data_client(source: str = None, scanner: str = None):
    requested = resolve_source(source, scanner)
    if requested in _cache:
        return _cache[requested]
    result = _connect(requested)
    _cache[requested] = result
    if requested == "auto":
        _cache.setdefault(result[2], result)
    return result


def _connect(source: str):
    if source == "kite":
        if "kite" in _cache:
            return _cache["kite"]
        from kite_auth import get_kite_session
        from kite_client import KiteDataClient
        kite = get_kite_session()  # interactive login if needed, raises on failure
        return kite, KiteDataClient(kite), "kite"

    if source == "auto" and _kite_ready():
        try:
            repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if repo_root not in sys.path:
                sys.path.insert(0, repo_root)
            # Non-interactive: uses today's cached token only, never prompts.
            from shared.kite_auth import get_kite_client
            from kite_client import KiteDataClient
            kite = get_kite_client()
            return kite, KiteDataClient(kite), "kite"
        except Exception as e:
            print(f"[info] Kite not available ({str(e).splitlines()[0][:160]}) "
                  f"- falling back to Yahoo Finance.")

    from yahoo_client import YahooDataClient
    print("[info] Using Yahoo Finance for market data "
          "(free; quotes may be delayed, no live option prices).")
    return None, YahooDataClient(), "yahoo"


def source_label(source: str) -> str:
    return {"kite": "Kite Connect", "yahoo": "Yahoo Finance"}.get(source, source)


def add_source_argument(parser):
    """Adds --source auto|kite|yahoo to a standalone script's argparse."""
    parser.add_argument("--source", choices=VALID_SOURCES, default=None,
                        help="market data source (default: DATA_SOURCE_<SCANNER> or "
                             "DATA_SOURCE in scanner/.env, else auto)")
