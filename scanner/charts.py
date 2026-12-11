"""Chart link helpers - every "open chart" link points at the app's own
LuxAlgo Vela chart page (/chart/<SYMBOL>), not TradingView (2026-12-10).

app_chart_url()      -> "/chart/TCS"   (dashboard links; same origin)
public_chart_url()   -> "https://scanner.example.com/chart/TCS" for Telegram,
                        using config.APP_PUBLIC_URL (env SCANNER_PUBLIC_URL).
tradingview_chart_url() is kept only as a legacy alias of app_chart_url so
older call sites keep working; it no longer returns a TradingView URL.
"""
import os
import re
from typing import Optional
from urllib.parse import quote, unquote, urlencode

import config


def app_chart_url(symbol: str, interval: Optional[str] = None, **levels) -> str:
    """Relative URL of the in-app chart page for an NSE symbol. `levels`
    (entry=, sl=, target=) are drawn as price lines on the chart."""
    sym = quote((symbol or "").strip().upper(), safe="")
    q = {k: v for k, v in levels.items() if v is not None}
    return f"/chart/{sym}" + (f"?{urlencode(q)}" if q else "")


_TV_SYMBOL = re.compile(r"tradingview\.com/.*?(?:symbols/[A-Z]+-|symbol=[A-Z]+(?::|%3A))([A-Za-z0-9_%.-]+)", re.I)


def tradingview_symbol(url: str) -> Optional[str]:
    """Symbol inside an old TradingView link (e.g. from a cached scan), else None."""
    m = _TV_SYMBOL.search(url or "")
    return unquote(m.group(1)).strip("/").upper() if m else None


def to_app_chart_url(url: str) -> str:
    """Turn an old TradingView link into the in-app chart link; others unchanged."""
    sym = tradingview_symbol(url)
    return app_chart_url(sym) if sym else (url or "")


def public_base_url() -> str:
    return (os.environ.get("SCANNER_PUBLIC_URL") or getattr(config, "APP_PUBLIC_URL", "") or "").rstrip("/")


def public_chart_url(url_or_symbol: str) -> str:
    """Absolute link for messages that leave the app (Telegram). Accepts a
    symbol, a relative app path ("/chart/TCS") or an absolute URL."""
    u = to_app_chart_url((url_or_symbol or "").strip())
    if not u:
        return ""
    if u.startswith("http://") or u.startswith("https://"):
        return u
    if not u.startswith("/"):
        u = app_chart_url(u)
    base = public_base_url()
    return base + u if base else u


def tradingview_chart_url(symbol: str, interval: Optional[str] = None) -> str:
    """Legacy name - now returns the in-app chart URL (see module docstring)."""
    return app_chart_url(symbol, interval)
