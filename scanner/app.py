"""
Local web dashboard: sector/trending overview, Breakout Radar, Stock for day,
Stage 2, DarvaX, Martin Luk, AVWAP and Episodic Pivot screeners, plus a
My Trades journal. Martin Luk / AVWAP / Stage 2 charts come from the
stage2_chart.py blueprint registered below.

Run with: python app.py
Then open: http://127.0.0.1:5000

Single entry point: this file bootstraps itself on a fresh clone (installs
missing pip packages, creates .env from .env.example, creates cache/data/
results dirs) — see bootstrap.py. The only thing it can't automate is your
actual Kite API key/secret, which you fill in once.
"""
import bootstrap
bootstrap.bootstrap()

import sys
import os
import datetime as dt
from datetime import datetime
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
load_dotenv(dotenv_path=Path(__file__).resolve().parent / ".env")

from flask import Flask, jsonify, render_template
from flask.json.provider import DefaultJSONProvider

import config
import live_scan
import universe as universe_mod
import smart_money_pipeline
import smart_money_backtest
import support_bounce
import darvax
import breakout_radar
import trade_tracker
import alert_dedup
import custom_baskets
import episodic_pivot
import ep_backtest_report
import darvax_backtest_report
import market_hours
import trending_alerts
import telegram_alerts
from data_source import get_data_client, resolve_source


class ISODateJSONProvider(DefaultJSONProvider):
    """Flask's default JSON provider serializes any raw date/datetime object
    using HTTP-date format (e.g. 'Thu, 31 Jul 2025 00:00:00 GMT') — that's
    where the GMT timestamps were coming from. This forces plain ISO date
    strings ('2025-07-31') instead, no matter which field it is."""
    def default(self, obj):
        if isinstance(obj, (dt.date, dt.datetime)):
            return obj.isoformat()
        return super().default(obj)


app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.json = ISODateJSONProvider(app)
from stage2_chart import bp as _s2chart_bp
app.register_blueprint(_s2chart_bp)


# Optional password gate for internet exposure (Cloudflare Tunnel without
# Cloudflare Access). Off unless APP_PASSWORD is set in scanner/.env.
import hmac as _hmac
from flask import request as _req, Response as _Resp


@app.before_request
def _basic_auth_gate():
    pw = os.environ.get("APP_PASSWORD", "")
    if not pw:
        return None
    user = os.environ.get("APP_USERNAME", "admin")
    a = _req.authorization
    if a and _hmac.compare_digest(a.username or "", user) and _hmac.compare_digest(a.password or "", pw):
        return None
    return _Resp("Login required", 401, {"WWW-Authenticate": 'Basic realm="Trading platform"'})


def _check_credentials():
    placeholders = {
        "KITE_API_KEY": "your_api_key_here",
        "KITE_API_SECRET": "your_api_secret_here",
    }
    missing_or_placeholder = []
    for var, placeholder in placeholders.items():
        val = getattr(config, var, "")
        if not val or val == placeholder:
            missing_or_placeholder.append(var)

    if missing_or_placeholder:
        env_path = Path(__file__).resolve().parent / ".env"
        print("FATAL: the following credentials are missing or still contain "
              "placeholder values:")
        for var in missing_or_placeholder:
            print(f"  - {var}")
        print(f"\nExpected a real .env file at: {env_path}")
        print(f"  exists: {env_path.exists()}")
        print("\nFix: copy .env.example to .env in THIS folder "
              f"({env_path.parent}) and fill in your real Kite Connect "
              "api_key/api_secret from developers.kite.trade, then rerun.")
        sys.exit(1)


_REQUESTED_SOURCE = resolve_source(scanner="dashboard")
if _REQUESTED_SOURCE == "kite":
    _check_credentials()

# --- One data client for the whole server session ---
# DATA_SOURCE_DASHBOARD or DATA_SOURCE (scanner/.env): auto = Kite if today's
# login is valid, else Yahoo Finance; kite = Kite only; yahoo = Yahoo only.
# See data_source.py.
print(f"Connecting market data (requested: {_REQUESTED_SOURCE})...")
try:
    _kite, _client, DATA_SOURCE = get_data_client(scanner="dashboard")
    print(f"Market data source: {DATA_SOURCE}.")
except Exception as e:
    print(f"FATAL: could not connect market data: {e}")
    sys.exit(1)

# Universe is rebuilt once per server run (cheap for nifty500, avoid
# re-fetching on every button click). Restart the server if you want a
# fresh Nifty 500 list pulled (it's also cached 24h on disk regardless).
print(f"Building universe (mode={config.UNIVERSE_MODE})...")
_universe_df = universe_mod.build_universe(_client)
print(f"Universe ready: {len(_universe_df)} symbols.")

_last_scan_cache = {"generated_at": None, "payload": None}
_ema10_cache = {"generated_at": None, "payload": None}
_nday_cache = {}  # lookback -> {generated_at, payload}
_sector_cache = {"generated_at": None, "results": []}
_trending_cache = {"generated_at": None, "sectors": {}}
_custom_basket_cache = {"generated_at": None, "results": []}
# Per-universe cache: mode -> {generated_at, payload}
_stock_for_day_cache: dict = {}
_darvax_cache: dict = {}
_breakout_radar_cache: dict = {}
_episodic_pivot_cache: dict = {}
_stage2_cache: dict = {}


def _enrich_hits(hits):
    if _is_market_open():
        return live_scan.enrich_with_live_quotes(_client, hits)
    for h in hits:
        h["ltp"] = h["close"]
    return hits


def _hits_payload(hits, generated_at=None, extra=None):
    hits = list(hits)
    up = sum(1 for h in hits if (h.get("pct_change") or 0) > 0)
    down = sum(1 for h in hits if (h.get("pct_change") or 0) < 0)
    payload = {
        "generated_at": generated_at or datetime.now().isoformat(),
        "market_open": _is_market_open(),
        "data_source": DATA_SOURCE,
        "universe_size": len(_universe_df),
        "num_signals": len(hits),
        "up": up,
        "down": down,
        "results": hits,
        "charts": support_bounce.charts_snapshot([h["symbol"] for h in hits if h.get("symbol")]),
    }
    if extra:
        payload.update(extra)
    return payload


def _refresh_scan_cache():
    print("Warming 13-rule Breakout Scanner cache...")
    hits = _enrich_hits(live_scan.run_scan(_client, _universe_df))
    hits.sort(key=lambda h: h["rsi14"], reverse=True)
    payload = _hits_payload(hits)
    _last_scan_cache["generated_at"] = payload["generated_at"]
    _last_scan_cache["payload"] = payload
    print(f"Breakout Scanner ready: {len(hits)} signal(s).")
    return payload


def _refresh_ema10_cache():
    print("Warming EMA10 Pullback Scanner cache...")
    hits = _enrich_hits(live_scan.run_ema10_scan(_client, _universe_df))
    hits.sort(key=lambda h: h["distance_from_ema10_pct"])
    payload = _hits_payload(hits)
    _ema10_cache["generated_at"] = payload["generated_at"]
    _ema10_cache["payload"] = payload
    print(f"EMA10 Scanner ready: {len(hits)} signal(s).")
    return payload


def _refresh_nday_cache(lookback: int):
    print(f"Warming N-Day BO cache (lookback={lookback})...")
    hits = _enrich_hits(live_scan.run_nday_scan(_client, _universe_df, lookback))
    hits.sort(key=lambda h: h["signal_date"], reverse=True)
    payload = _hits_payload(hits, extra={"lookback": lookback})
    _nday_cache[lookback] = {"generated_at": payload["generated_at"], "payload": payload}
    print(f"N-Day BO ({lookback}D) ready: {len(hits)} signal(s).")
    return payload


def _refresh_sector_cache():
    print("Warming Sector Analysis cache...")
    results = live_scan.run_sector_scan(_client)
    _sector_cache["generated_at"] = datetime.now().isoformat()
    _sector_cache["results"] = results
    print(f"Sector Analysis ready: {len(results)} sector(s).")
    return _sector_cache


def _format_custom_basket_alert(row: dict) -> str:
    sign = "+" if (row.get("pct_change_1d") or 0) >= 0 else ""
    return "\n".join([
        "🧩 SECTOR BREAKOUT FOUND",
        f"{row['name']} ({row.get('type', 'Custom')})",
        f"₹{row['value']} ({sign}{row.get('pct_change_1d')}%)",
        f"Stocks: {', '.join(row.get('symbols') or [])}",
    ])


def _refresh_custom_basket_cache():
    print("Warming Custom Sector Baskets cache...")
    results = custom_baskets.scan_custom_baskets(_client)
    _custom_basket_cache["generated_at"] = datetime.now().isoformat()
    _custom_basket_cache["results"] = results
    print(f"Custom Sector Baskets ready: {len(results)} basket(s).")

    # Alert only on a FRESH breakout (dedup keyed by basket+date, persisted
    # across restarts - same alert_dedup pattern as smart_money)
    # so a basket that's still above its breakout level doesn't re-alert on
    # every 15-30s poll, only the day it actually breaks out.
    if config.CUSTOM_BASKET_SEND_TELEGRAM and market_hours.is_market_open():
        for row in results:
            if not row.get("breakout_20d"):
                continue
            key = f"custom_basket:{row['name']}|{row.get('date')}"
            if alert_dedup.already_alerted(key):
                continue
            alert_dedup.mark_alerted(key)
            try:
                telegram_alerts.send_telegram_message(_format_custom_basket_alert(row))
            except Exception as e:
                print(f"  [warn] custom basket telegram alert failed for {row['name']}: {e}")

    return _custom_basket_cache


def _refresh_trending_cache():
    print("Warming Trending Stocks by Sector cache...")
    sectors = live_scan.run_trending_scan(_client, _universe_df)
    _trending_cache["generated_at"] = datetime.now().isoformat()
    _trending_cache["sectors"] = sectors
    print(f"Trending Stocks ready: {len(sectors)} sector(s).")
    return _trending_cache


def _rehydrate_payload_charts(payload: Optional[dict]) -> None:
    if not payload:
        return
    support_bounce.rehydrate_charts(payload.get("charts"))


def _find_cached_chart(symbol: str):
    """Look up chart geometry across all scanner caches."""
    symbol = str(symbol).upper()
    payload = support_bounce.get_chart_payload(symbol)
    if payload is not None:
        return payload
    caches = []
    for cached in _stock_for_day_cache.values():
        caches.append(cached.get("payload") or {})
    if _last_scan_cache.get("payload"):
        caches.append(_last_scan_cache["payload"])
    if _ema10_cache.get("payload"):
        caches.append(_ema10_cache["payload"])
    for cached in _nday_cache.values():
        caches.append(cached.get("payload") or {})
    for payload in caches:
        charts = payload.get("charts") or {}
        if symbol in charts:
            support_bounce.store_chart_payload(symbol, charts[symbol])
            return charts[symbol]
    return None


def _refresh_stock_for_day_cache(mode=None):
    mode = mode or (config.STOCK_FOR_DAY_UNIVERSE or "nifty100")
    try:
        mode = universe_mod.normalize_nifty_mode(mode)
    except ValueError:
        mode = "nifty100"
    print(f"Warming Stock for day cache ({mode})...")
    payload = smart_money_pipeline.scan_stock_for_day(
        _client,
        _universe_df,
        send_telegram=False,
        universe_mode=mode,
    )
    _stock_for_day_cache[mode] = {
        "generated_at": payload["generated_at"],
        "payload": payload,
    }
    support_bounce.rehydrate_charts(payload.get("charts"))
    print(f"Stock for day ready: {payload.get('num_buys', 0)} BUY / {payload.get('num_sells', 0)} SELL on {payload.get('universe_label', mode)}.")
    return payload


def _refresh_darvax_cache(mode=None):
    mode = mode or (config.DARVAX_UNIVERSE or "nifty200")
    try:
        mode = universe_mod.normalize_nifty_mode(mode)
    except ValueError:
        mode = "nifty200"
    print(f"Warming DarvaX cache ({mode})...")
    payload = darvax.scan_darvax(_client, _universe_df, universe_mode=mode)
    _darvax_cache[mode] = {
        "generated_at": payload["generated_at"],
        "payload": payload,
    }
    darvax.rehydrate_charts(payload.get("charts"))
    print(
        f"DarvaX ready: {payload.get('num_results', 0)} hit(s) on "
        f"{payload.get('universe_label', mode)}."
    )
    return payload


def _refresh_breakout_radar_cache(mode=None):
    mode = mode or (config.BREAKOUT_RADAR_UNIVERSE or "fno")
    try:
        mode = universe_mod.normalize_nifty_mode(mode)
    except ValueError:
        mode = "fno"
    print(f"Warming Breakout Radar cache ({mode})...")
    payload = breakout_radar.scan_breakout_radar(_client, _universe_df, universe_mode=mode)
    _breakout_radar_cache[mode] = {
        "generated_at": payload["generated_at"],
        "payload": payload,
    }
    print(
        f"Breakout Radar ready: {payload.get('num_results', 0)} symbol(s) on "
        f"{payload.get('universe_label', mode)}."
    )
    return payload


def _refresh_episodic_pivot_cache(mode=None):
    mode = mode or (config.EP_UNIVERSE or "nifty50")
    try:
        mode = universe_mod.normalize_nifty_mode(mode)
    except ValueError:
        mode = "nifty500"
    print(f"Warming Episodic Pivot cache ({mode})...")
    payload = episodic_pivot.scan_episodic_pivot(_client, _universe_df, universe_mode=mode)
    _episodic_pivot_cache[mode] = {
        "generated_at": payload["generated_at"],
        "payload": payload,
    }
    print(
        f"Episodic Pivot ready: {payload.get('num_results', 0)} hit(s) on "
        f"{payload.get('universe_label', mode)}."
    )

    # Alert + auto-track only on a FRESH trigger (dedup keyed by symbol +
    # pivot date, same pattern as custom_baskets), and only
    # during market hours.
    if config.EP_SEND_TELEGRAM and market_hours.is_market_open():
        for row in payload.get("results") or []:
            if row.get("status") != "TRIGGERED":
                continue
            key = f"episodic_pivot:{row['symbol']}|{row.get('pivot_date')}"
            if alert_dedup.already_alerted(key):
                continue
            alert_dedup.mark_alerted(key)
            try:
                telegram_alerts.send_telegram_message(
                    telegram_alerts.format_episodic_pivot_alert(row)
                )
            except Exception as e:
                print(f"  [warn] episodic-pivot telegram alert failed for {row['symbol']}: {e}")
            if config.AUTO_TRACK_ENABLED:
                try:
                    trade_tracker.auto_track_if_new(
                        symbol=row["symbol"], source="episodic_pivot",
                        entry_price=row.get("entry_price"),
                        stop_loss=row.get("stop_loss"), target=row.get("target"),
                        chart_url=row.get("tv_chart_url"),
                    )
                except Exception as e:
                    print(f"  [warn] episodic-pivot auto-track failed for {row['symbol']}: {e}")

    return payload


def _want_refresh() -> bool:
    """POST always refreshes; GET refreshes only with ?refresh=1."""
    from flask import request
    if request.method == "POST":
        return True
    return request.args.get("refresh", "0") in ("1", "true", "True")


def _is_market_open() -> bool:
    return market_hours.is_market_open()


def _should_refresh(want_refresh: bool, has_cache) -> bool:
    """Gate every data refresh to market hours only - scanner data (and the
    Telegram alerts driven by it) should only ever be re-fetched from Kite
    during 9:15-15:30 IST on a trading day, and resume automatically the
    next session simply because _is_market_open() starts returning True
    again - no explicit "resume" logic needed.

    The one exception: if there's no cache at all yet (e.g. the app was
    started before market open, or - since cache warming moved to a
    background thread - a request lands for a universe/mode combination
    the warm-up hasn't reached yet, or a tab whose default universe was
    just changed), allow exactly one bootstrap fetch so the UI isn't left
    permanently showing "undefined" with no way to self-recover short of
    the user manually clicking Run Scan - after that, no further refetch
    until market hours actually begin. Outside market hours, the UI keeps
    showing whatever was last fetched (Requirement 4: retain last
    available results).

    IMPORTANT: the no-cache bootstrap check must run BEFORE the
    want_refresh check, not after - a plain page-load / lazy tab-open
    passes want_refresh=False, and if that short-circuits first (as this
    used to), an empty cache never gets its one bootstrap fetch at all."""
    if not has_cache:
        return True
    if not want_refresh:
        return False
    return _is_market_open()


# Precompute scanner caches so every tab can paint immediately - but do it
# on a BACKGROUND thread, not inline at import time. These 7 scans used to
# run synchronously here, one after another, before Flask ever started
# accepting requests - meaning "open the dashboard" actually meant "wait
# for every tab's data to be scanned first," even though only the Sector
# Analysis tab (the default landing tab) is visible at that point. Moving
# this to a daemon thread lets the server start answering "/" and the
# Sector Analysis request immediately; every other tab's own API route
# already fills its cache on first request as a safety net (see the
# _should_refresh()/has_cache check in each api_* handler above), so a tab
# opened before its background warm-up finishes just pays that one-time
# cost itself instead of the whole app blocking on it up front.
# With Flask's reloader: warm only in the child (WERKZEUG_RUN_MAIN=true).
# With debug off: warm in this process.
import os as _os


def _warm_all_caches():
    try:
        _refresh_sector_cache()  # default landing tab - warm this one first
        _refresh_trending_cache()
        _refresh_stock_for_day_cache()
        _refresh_darvax_cache()
        _refresh_breakout_radar_cache()
        _refresh_custom_basket_cache()
        # Episodic Pivot now exposes all 5 universes as tabs on the same
        # page (like Previous Support Bounce), so warm every one of them at
        # startup instead of only the default - otherwise switching to a
        # universe nobody's warmed yet would show blank/"undefined" until
        # that tab's own on-demand scan finished (still correct now thanks
        # to the _should_refresh() bootstrap fix above, just slower on the
        # first visit to each unwarmed tab).
        for _ep_mode in ("nifty50", "nifty100", "nifty200", "nifty500", "fno"):
            _refresh_episodic_pivot_cache(_ep_mode)
        print("[startup] background cache warm-up finished for all tabs.", flush=True)
    except Exception as e:
        print(f"[startup] background cache warm-up error: {e}", flush=True)


if (
    _os.environ.get("WERKZEUG_RUN_MAIN") == "true"
    or _os.environ.get("FLASK_DEBUG", "1") in ("0", "false", "False")
):
    import threading as _threading
    _threading.Thread(target=_warm_all_caches, daemon=True).start()


def _trending_alert_loop():
    """Server-side background loop (independent of anyone having the
    dashboard open - same reasoning as signal_engine's background loop):
    every 15 minutes DURING market hours, rechecks Trending Stocks by
    Sector (alerts only if the trending set changed) and Custom Sector
    Baskets (alerts only on a fresh breakout). Sleeps (does nothing)
    outside market hours and resumes automatically the next session
    simply because _is_market_open() starts returning True again."""
    import time as _time

    poll_seconds = 60
    interval_seconds = config.TRENDING_ALERT_INTERVAL_MINUTES * 60
    last_check = 0.0
    print(f"[background-alerts] loop started "
          f"(every {config.TRENDING_ALERT_INTERVAL_MINUTES}m during market hours)", flush=True)

    while True:
        try:
            if _is_market_open() and (_time.time() - last_check) >= interval_seconds:
                last_check = _time.time()
                print("[background-alerts] rechecking trending stocks...", flush=True)
                sectors = live_scan.run_trending_scan(_client, _universe_df)
                _trending_cache["generated_at"] = datetime.now().isoformat()
                _trending_cache["sectors"] = sectors
                sent = trending_alerts.check_and_alert(sectors)
                print(f"[background-alerts] trending: {'alert sent' if sent else 'no change'}", flush=True)

                print("[background-alerts] rechecking custom sector baskets...", flush=True)
                _refresh_custom_basket_cache()
        except Exception as e:
            print(f"[background-alerts] loop error: {e}", flush=True)
        _time.sleep(poll_seconds)


def _episodic_pivot_alert_loop():
    """Server-side background loop for Episodic Pivot, same pattern as
    _trending_alert_loop above: every EP_ALERT_INTERVAL_MINUTES DURING
    market hours, re-scans Episodic Pivot so a fresh WATCHING->TRIGGERED
    breakout gets picked up and Telegram-alerted (via
    _refresh_episodic_pivot_cache's existing alert/dedup logic) even if
    nobody has the dashboard open and nobody clicks "Run Scan" - e.g. a
    breakout that fires Monday morning while the app is unattended.
    Sleeps outside market hours and resumes automatically the next
    session simply because _is_market_open() starts returning True again."""
    import time as _time

    poll_seconds = 60
    interval_seconds = config.EP_ALERT_INTERVAL_MINUTES * 60
    last_check = 0.0
    print(f"[background-alerts] episodic-pivot loop started "
          f"(every {config.EP_ALERT_INTERVAL_MINUTES}m during market hours)", flush=True)

    while True:
        try:
            if _is_market_open() and (_time.time() - last_check) >= interval_seconds:
                last_check = _time.time()
                print("[background-alerts] rechecking episodic pivot...", flush=True)
                _refresh_episodic_pivot_cache()
        except Exception as e:
            print(f"[background-alerts] episodic-pivot loop error: {e}", flush=True)
        _time.sleep(poll_seconds)


if (
    _os.environ.get("WERKZEUG_RUN_MAIN") == "true"
    or _os.environ.get("FLASK_DEBUG", "1") in ("0", "false", "False")
):
    import threading as _threading
    _threading.Thread(target=_trending_alert_loop, daemon=True).start()
    _threading.Thread(target=_episodic_pivot_alert_loop, daemon=True).start()


@app.route("/")
def index():
    return render_template(
        "index.html",
        universe_size=len(_universe_df),
        universe_mode=config.UNIVERSE_MODE,
        ema10_max_distance=config.EMA10_MAX_DISTANCE_PCT,
        nday_proximity=config.NDAY_PROXIMITY_PCT,
        stock_for_day_universe=config.STOCK_FOR_DAY_UNIVERSE or "nifty100",
        darvax_universe=config.DARVAX_UNIVERSE or "nifty200",
        episodic_pivot_universe=config.EP_UNIVERSE or "nifty50",
        max_holding_days=config.MAX_HOLDING_DAYS,
    )


@app.route("/api/scan", methods=["POST", "GET"])
def api_scan():
    refresh = _want_refresh()
    if _should_refresh(refresh, _last_scan_cache["generated_at"]):
        payload = _refresh_scan_cache()
    else:
        payload = dict(_last_scan_cache["payload"] or {})
    out = dict(payload)
    _rehydrate_payload_charts(out)
    out["market_open"] = _is_market_open()
    out["cached"] = not refresh
    return jsonify(out)


@app.route("/api/scan_ema10", methods=["POST", "GET"])
def api_scan_ema10():
    refresh = _want_refresh()
    if _should_refresh(refresh, _ema10_cache["generated_at"]):
        payload = _refresh_ema10_cache()
    else:
        payload = dict(_ema10_cache["payload"] or {})
    out = dict(payload)
    _rehydrate_payload_charts(out)
    out["market_open"] = _is_market_open()
    out["cached"] = not refresh
    return jsonify(out)


@app.route("/api/stage2", methods=["POST", "GET"])
def api_stage2():
    """Stage 2 scan. ?universe=nifty200  ?source=yahoo|kite (default:
    DATA_SOURCE_STAGE2, else the same source as the dashboard)."""
    from flask import request
    import stage2_scanner
    mode = (request.args.get("universe") or "nifty200").lower()
    if mode not in stage2_scanner.INDEX_URLS:
        return jsonify({"error": f"universe must be one of {list(stage2_scanner.INDEX_URLS)}"}), 400
    src = (request.args.get("source") or "").lower() or None
    if src not in (None, "auto", "kite", "yahoo"):
        return jsonify({"error": "source must be auto, kite or yahoo"}), 400
    if src is None and not _os.environ.get("DATA_SOURCE_STAGE2"):
        src = DATA_SOURCE
    key = (mode, src)
    cached = _stage2_cache.get(key)
    if _want_refresh() or not cached:
        try:
            payload = stage2_scanner.scan_stage2(mode, src)
        except Exception as e:
            return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
        _stage2_cache[key] = payload
    else:
        payload = cached
    out = dict(payload)
    out["cached"] = not _want_refresh()
    return jsonify(out)


@app.route("/api/scan_nday", methods=["POST", "GET"])
def api_scan_nday():
    from flask import request
    lookback = request.args.get("lookback", default=10, type=int)
    if lookback not in config.NDAY_LOOKBACKS:
        return jsonify({"error": f"lookback must be one of {config.NDAY_LOOKBACKS}"}), 400

    refresh = _want_refresh()
    cached = _nday_cache.get(lookback) or {}
    if _should_refresh(refresh, cached.get("generated_at")):
        payload = _refresh_nday_cache(lookback)
    else:
        payload = dict(cached.get("payload") or {})
    out = dict(payload)
    _rehydrate_payload_charts(out)
    out["market_open"] = _is_market_open()
    out["cached"] = not refresh
    return jsonify(out)


@app.route("/api/scan_sector", methods=["POST", "GET"])
def api_scan_sector():
    refresh = _want_refresh()
    if _should_refresh(refresh, _sector_cache["generated_at"]):
        _refresh_sector_cache()
    return jsonify({
        "generated_at": _sector_cache["generated_at"],
        "market_open": _is_market_open(),
        "num_sectors": len(_sector_cache["results"]),
        "results": _sector_cache["results"],
        "cached": not refresh,
    })


@app.route("/api/custom_baskets", methods=["POST", "GET"])
def api_custom_baskets():
    refresh = _want_refresh()
    if _should_refresh(refresh, _custom_basket_cache["generated_at"]):
        _refresh_custom_basket_cache()
    return jsonify({
        "generated_at": _custom_basket_cache["generated_at"],
        "market_open": _is_market_open(),
        "num_baskets": len(_custom_basket_cache["results"]),
        "results": _custom_basket_cache["results"],
        "cached": not refresh,
    })


@app.route("/api/scan_trending", methods=["POST", "GET"])
def api_scan_trending():
    refresh = _want_refresh()
    if _should_refresh(refresh, _trending_cache["generated_at"]):
        _refresh_trending_cache()
    return jsonify({
        "generated_at": _trending_cache["generated_at"],
        "market_open": _is_market_open(),
        "num_sectors": len(_trending_cache["sectors"]),
        "sectors": _trending_cache["sectors"],
        "cached": not refresh,
    })


@app.route("/api/smart_money/scan", methods=["POST", "GET"])
def api_smart_money_scan():
    """Full requirement flow: top sectors → leaders → Smart Money gates → signals.
    Pass ?telegram=0 to skip Telegram even if SMART_MONEY_SEND_TELEGRAM is on."""
    from flask import request
    send_tg = request.args.get("telegram", "1") not in ("0", "false", "False")
    result = smart_money_pipeline.run_pipeline(
        _client, _universe_df, send_telegram=send_tg and config.SMART_MONEY_SEND_TELEGRAM
    )
    result["market_open"] = _is_market_open()
    return jsonify(result)


def _stock_for_day_universe_arg() -> str:
    """Resolve ?universe= from request, falling back to config default."""
    from flask import request
    import universe as universe_mod
    raw = (request.args.get("universe") or config.STOCK_FOR_DAY_UNIVERSE or "nifty100")
    try:
        return universe_mod.normalize_nifty_mode(raw)
    except ValueError:
        return "nifty100"


def _episodic_pivot_universe_arg() -> str:
    from flask import request
    import universe as universe_mod
    raw = (request.args.get("universe") or config.EP_UNIVERSE or "nifty50")
    try:
        return universe_mod.normalize_nifty_mode(raw)
    except ValueError:
        return "nifty500"


def _breakout_radar_universe_arg() -> str:
    from flask import request
    import universe as universe_mod
    raw = (request.args.get("universe") or config.BREAKOUT_RADAR_UNIVERSE or "fno")
    try:
        return universe_mod.normalize_nifty_mode(raw)
    except ValueError:
        return "fno"


@app.route("/api/stock_for_day", methods=["POST", "GET"])
def api_stock_for_day():
    """Smart Money structure scan on selected Nifty universe — BUY-eligible only."""
    try:
        mode = _stock_for_day_universe_arg()
        refresh = _want_refresh()
        cached = _stock_for_day_cache.get(mode) or {}
        if _should_refresh(refresh, cached.get("generated_at")):
            print(f"Running Stock for day scan ({mode})...")
            payload = smart_money_pipeline.scan_stock_for_day(
                _client,
                _universe_df,
                send_telegram=config.STOCK_FOR_DAY_SEND_TELEGRAM,
                universe_mode=mode,
            )
            cached = {"generated_at": payload["generated_at"], "payload": payload}
            _stock_for_day_cache[mode] = cached
        out = dict(cached.get("payload") or {})
        support_bounce.rehydrate_charts(out.get("charts"))
        for row in out.get("buys") or []:
            sym = row.get("symbol")
            if sym:
                row["chart_url"] = support_bounce.local_chart_url(sym)
        out["market_open"] = _is_market_open()
        out["cached"] = not refresh
        return jsonify(out)
    except Exception as e:
        print(f"[stock_for_day] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e), "buys": [], "num_buys": 0}), 500


@app.route("/api/scan_breakout_radar", methods=["POST", "GET"])
def api_scan_breakout_radar():
    """RS quadrant (RRG-style) + PDH/PDL breach + multi-timeframe ORB + Money Flow,
    benchmarked against a commercial F&O screener. See breakout_radar.py."""
    try:
        mode = _breakout_radar_universe_arg()
        refresh = _want_refresh()
        cached = _breakout_radar_cache.get(mode) or {}
        if _should_refresh(refresh, cached.get("generated_at")):
            print(f"Running Breakout Radar scan ({mode})...")
            payload = breakout_radar.scan_breakout_radar(
                _client, _universe_df, universe_mode=mode
            )
            cached = {"generated_at": payload["generated_at"], "payload": payload}
            _breakout_radar_cache[mode] = cached
        out = dict(cached.get("payload") or {})
        out["market_open"] = _is_market_open()
        out["cached"] = not refresh
        return jsonify(out)
    except Exception as e:
        print(f"[breakout_radar] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e), "results": [], "num_results": 0}), 500


@app.route("/support-chart/<path:symbol>")
def support_chart_page(symbol):
    """Local candlestick chart with detected support / wedge lines drawn."""
    return render_template("support_chart.html", symbol=str(symbol).upper())


@app.route("/api/support_bounce/chart/<path:symbol>")
def api_support_bounce_chart(symbol):
    """OHLC + plot lines + Smart Money BUY/SELL marker for any scanner chart."""
    symbol = str(symbol).upper()
    try:
        payload = _find_cached_chart(symbol)
        need_refresh = (
            payload is None
            or not payload.get("candles")
            or not payload.get("smart_money_signal")
            or "markers" not in payload
        )
        if need_refresh:
            row = _universe_df[_universe_df["tradingsymbol"] == symbol]
            if row.empty:
                return jsonify({"error": f"Unknown symbol {symbol}"}), 404
            token = int(row.iloc[0]["instrument_token"])
            today = datetime.now().date()
            from_date = today - dt.timedelta(days=config.SUPPORT_BOUNCE_LOOKBACK_DAYS)
            daily = _client.get_daily_history(token, symbol, from_date, today)
            if daily is None or daily.empty or len(daily) < 30:
                return jsonify({"error": f"No history for {symbol}"}), 404
            # Rebuild pattern + always attach Pine BUY/SELL label/markers.
            support_bounce.annotate_result_with_pattern(symbol, daily, {"symbol": symbol})
            payload = support_bounce.get_chart_payload(symbol)
            if payload is None:
                # Still return OHLC + SM label even without a pattern event.
                payload = support_bounce.build_chart_payload(symbol, daily, {
                    "smart_money_signal": None,
                })
                support_bounce.store_chart_payload(symbol, payload)
        return jsonify(payload)
    except Exception as e:
        print(f"[support_bounce/chart] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


@app.route("/api/episodic_pivot", methods=["POST", "GET"])
def api_episodic_pivot():
    """Episodic Pivot (delayed EP): neglected stock + surprise-reaction
    day + volume shock, then a tight-range pullback candle whose high is
    the (delayed) entry trigger."""
    try:
        mode = _episodic_pivot_universe_arg()
        refresh = _want_refresh()
        cached = _episodic_pivot_cache.get(mode) or {}
        if _should_refresh(refresh, cached.get("generated_at")):
            _refresh_episodic_pivot_cache(mode)
            cached = _episodic_pivot_cache[mode]
        out = dict(cached.get("payload") or {})
        for row in out.get("results") or []:
            sym = row.get("symbol")
            if sym:
                row["chart_url"] = row.get("tv_chart_url") or episodic_pivot.tradingview_chart_url(sym)
        out["market_open"] = _is_market_open()
        out["cached"] = not refresh
        return jsonify(out)
    except Exception as e:
        print(f"[episodic_pivot] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e), "results": [], "num_results": 0}), 500


@app.route("/api/episodic_pivot/backtest", methods=["POST", "GET"])
def api_episodic_pivot_backtest():
    """6-month historical backtest of the Episodic Pivot rules (see
    ep_backtest.py / ep_backtest_report.py) — every historical day-0 ->
    tight-candle -> breakout sequence per symbol, simulated against the
    exact same entry/stop/target gates the live scanner uses. Takes ~15-25s
    on the cached Nifty 500 daily data, so it's on-demand only (no startup
    warm-cache) - the last run's trade log is cached to results/ and
    reloaded instantly unless ?refresh=1 is passed."""
    try:
        refresh = _want_refresh()
        report = ep_backtest_report.get_report(refresh=refresh)
        return jsonify(report)
    except Exception as e:
        print(f"[episodic_pivot/backtest] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e), "trades": 0, "trades_detail": []}), 500


@app.route("/api/darvax/backtest", methods=["POST", "GET"])
def api_darvax_backtest():
    """6-month historical backtest of the DarvaX (Darvas Box) rules (see
    darvax_backtest.py / darvax_backtest_report.py) — every historical
    completed box + breakout per symbol, simulated against the same
    uptrend/volume/touch-count/box-age/score gates the live scanner uses
    (see darvax_backtest.py's module docstring for the handful of
    live-only concepts that don't carry over, and the measured-move target
    it adds since the live scanner has no fixed target at all). Takes
    ~15-25s on the cached daily data, so it's on-demand only (no startup
    warm-cache) - the last run's trade log is cached to results/ and
    reloaded instantly unless ?refresh=1 is passed."""
    try:
        refresh = _want_refresh()
        report = darvax_backtest_report.get_report(refresh=refresh)
        return jsonify(report)
    except Exception as e:
        print(f"[darvax/backtest] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e), "trades": 0, "trades_detail": []}), 500


def _darvax_universe_arg() -> str:
    from flask import request
    raw = (request.args.get("universe") or config.DARVAX_UNIVERSE or "nifty200")
    try:
        return universe_mod.normalize_nifty_mode(raw)
    except ValueError:
        return "nifty200"


def _darvax_timeframe_arg() -> str:
    from flask import request
    tf = (request.args.get("timeframe") or request.args.get("tf") or "daily").strip().lower()
    return "weekly" if tf == "weekly" else "daily"


@app.route("/api/darvax", methods=["POST", "GET"])
def api_darvax():
    """Darvas Box breakout scan (3-session-stall box construction,
    volume-confirmed breakout, near-ATH bias) - daily or weekly candles."""
    try:
        mode = _darvax_universe_arg()
        timeframe = _darvax_timeframe_arg()
        refresh = _want_refresh()
        cache_key = f"{mode}_{timeframe}"
        cached = _darvax_cache.get(cache_key) or {}
        if _should_refresh(refresh, cached.get("generated_at")):
            print(f"Running DarvaX scan ({mode}, {timeframe})...")
            payload = darvax.scan_darvax(_client, _universe_df, universe_mode=mode, timeframe=timeframe)
            cached = {"generated_at": payload["generated_at"], "payload": payload}
            _darvax_cache[cache_key] = cached
        out = dict(cached.get("payload") or {})
        darvax.rehydrate_charts(out.get("charts"))
        for row in out.get("results") or []:
            sym = row.get("symbol")
            if sym:
                row["chart_url"] = darvax.local_chart_url(sym, timeframe)
        out["market_open"] = _is_market_open()
        out["cached"] = not refresh
        return jsonify(out)
    except Exception as e:
        print(f"[darvax] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e), "results": [], "num_results": 0}), 500


@app.route("/darvax-chart/<path:symbol>")
def darvax_chart_page(symbol):
    """Candlestick chart with Darvas box, entry/exit/averaging basis."""
    return render_template("darvax_chart.html", symbol=str(symbol).upper())


@app.route("/api/darvax/chart/<path:symbol>")
def api_darvax_chart(symbol):
    symbol = str(symbol).upper()
    timeframe = _darvax_timeframe_arg()
    try:
        payload = darvax.get_chart_payload(symbol, timeframe=timeframe)
        need_refresh = payload is None or not payload.get("candles")
        if need_refresh:
            row = _universe_df[_universe_df["tradingsymbol"] == symbol]
            if row.empty:
                return jsonify({"error": f"Unknown symbol {symbol}"}), 404
            token = int(row.iloc[0]["instrument_token"])
            today = datetime.now().date()
            lookback = config.DARVAX_WEEKLY_LOOKBACK_DAYS if timeframe == "weekly" else config.DARVAX_LOOKBACK_DAYS
            from_date = today - dt.timedelta(days=lookback)
            daily = _client.get_daily_history(token, symbol, from_date, today)
            min_bars = 300 if timeframe == "weekly" else 60
            if daily is None or daily.empty or len(daily) < min_bars:
                return jsonify({"error": f"No history for {symbol}"}), 404
            payload = darvax.rebuild_chart_for_symbol(symbol, daily, timeframe=timeframe)
            if payload is None:
                return jsonify({"error": f"No Darvas box found for {symbol}"}), 404
        return jsonify(payload)
    except Exception as e:
        print(f"[darvax/chart] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


@app.route("/api/stock_for_day/backtest", methods=["POST", "GET"])
def api_stock_for_day_backtest():
    """3-month Smart Money success-rate backtest on selected Nifty universe."""
    mode = _stock_for_day_universe_arg()
    try:
        result = smart_money_backtest.run_stock_for_day_backtest(
            _client, universe_mode=mode
        )
        result["market_open"] = _is_market_open()
        return jsonify(result)
    except Exception as e:
        print(f"[stock_for_day/backtest] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({
            "error": str(e),
            "summary": {"total_trades": 0},
            "trades": [],
            "window_start": None,
            "window_end": None,
        }), 500


@app.route("/api/tracked", methods=["GET", "POST"])
def api_tracked():
    """GET: list tracked trades (with a live LTP/P&L refresh).
    POST: track a new trade — {symbol, source, entry_price, stop_loss,
    target, chart_url} — the shared 'Track' button on every screener table."""
    from flask import request
    if request.method == "POST":
        try:
            body = request.get_json(force=True) or {}
            symbol = body.get("symbol")
            entry_price = body.get("entry_price")
            if not symbol or entry_price is None:
                return jsonify({"error": "symbol and entry_price are required"}), 400
            trade_id = trade_tracker.track_trade(
                symbol=symbol,
                source=body.get("source") or "unknown",
                entry_price=float(entry_price),
                stop_loss=float(body["stop_loss"]) if body.get("stop_loss") is not None else None,
                target=float(body["target"]) if body.get("target") is not None else None,
                chart_url=body.get("chart_url"),
                notes=body.get("notes"),
            )
            # One-shot live-price snapshot at track time only - freezes
            # current_price/pnl_pct as of right now; never refreshed again
            # (My Trades is a static log, not a live feed - see api_tracked).
            trade_tracker.snapshot_price_once(_client, _universe_df, trade_id)
            return jsonify({"ok": True, "trade_id": trade_id})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    try:
        # My Trades is a manual price-tracking log (entry price at the
        # moment you clicked "Track"), not a live feed - no LTP/P&L
        # refresh here at all, on request or otherwise.
        status = request.args.get("status")
        trades = trade_tracker.list_tracked(status)
        return jsonify({"trades": trades, "num_trades": len(trades), "market_open": _is_market_open()})
    except Exception as e:
        print(f"[tracked] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e), "trades": []}), 500


@app.route("/api/tracked/<int:trade_id>/close", methods=["POST"])
def api_tracked_close(trade_id):
    from flask import request
    try:
        body = request.get_json(silent=True) or {}
        exit_price = body.get("exit_price")
        trade = trade_tracker.close_trade(
            trade_id, exit_price=float(exit_price) if exit_price is not None else None
        )
        if trade is None:
            return jsonify({"error": f"No tracked trade with id {trade_id}"}), 404
        return jsonify({"ok": True, "trade": trade})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/tracked/<int:trade_id>", methods=["DELETE"])
def api_tracked_delete(trade_id):
    ok = trade_tracker.untrack(trade_id)
    if not ok:
        return jsonify({"error": f"No tracked trade with id {trade_id}"}), 404
    return jsonify({"ok": True})


if __name__ == "__main__":
    # Local-dev auto rebuild: restart the process whenever .py / template files
    # change. Access token is cached in cache/access_token.json, so reloader
    # restarts do not re-prompt for Kite login. Set FLASK_DEBUG=0 to disable.
    import os
    debug = os.environ.get("FLASK_DEBUG", "1") not in ("0", "false", "False")
    app.jinja_env.auto_reload = True
    # 0.0.0.0 (not 127.0.0.1) so this is reachable over Tailscale / LAN, not
    # just from this machine itself - override with SCANNER_HOST=127.0.0.1
    # in the env if you ever want to lock it back to local-only.
    host = os.environ.get("SCANNER_HOST", "0.0.0.0")
    app.run(
        host=host,
        port=5000,
        debug=debug,
        use_reloader=debug,
        extra_files=[
            str(Path(__file__).resolve().parent / "templates" / "index.html"),
            str(Path(__file__).resolve().parent / "config.py"),
        ],
    )
