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
import wick_sequence
import wick_sequence_backtest_report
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
# Pattern caches are saved to cache/scan_results/ and reloaded on start, so
# a pattern tab lists its stocks at once from the last scan (see scan_store).
from scan_store import PersistentCache
_stock_for_day_cache: dict = PersistentCache("stock_for_day")
_darvax_cache: dict = PersistentCache("darvax")
_breakout_radar_cache: dict = PersistentCache("breakout_radar")
_episodic_pivot_cache: dict = PersistentCache("episodic_pivot")
_stage2_cache: dict = PersistentCache("stage2")
_wsb_cache: dict = PersistentCache("wsb")
for _c in _stock_for_day_cache.values():
    support_bounce.rehydrate_charts((_c.get("payload") or {}).get("charts"))
for _c in _darvax_cache.values():
    darvax.rehydrate_charts((_c.get("payload") or {}).get("charts"))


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


def _refresh_darvax_cache(mode=None, timeframe="daily"):
    # Accepts "nifty200" or a cache key such as "nifty200_weekly"; results are
    # stored under the same "<mode>_<timeframe>" key /api/darvax reads.
    mode = mode or (config.DARVAX_UNIVERSE or "nifty200")
    if mode.endswith("_daily") or mode.endswith("_weekly"):
        mode, timeframe = mode.rsplit("_", 1)
    try:
        mode = universe_mod.normalize_nifty_mode(mode)
    except ValueError:
        mode = "nifty200"
    print(f"Warming DarvaX cache ({mode}, {timeframe})...")
    # Telegram breakout alerts are dispatched inside scan_darvax itself
    # (darvax.notify_confirmed_breakouts) so the dashboard, /api/darvax and
    # scheduled_scan.py all alert identically, once per stock per day.
    payload = darvax.scan_darvax(_client, _universe_df, universe_mode=mode, timeframe=timeframe)
    _darvax_cache[f"{mode}_{timeframe}"] = {
        "generated_at": payload["generated_at"],
        "payload": payload,
    }
    darvax.rehydrate_charts(payload.get("charts"))
    print(
        f"DarvaX ready: {payload.get('num_results', 0)} hit(s) on "
        f"{payload.get('universe_label', mode)}."
    )
    return payload


# Breakout Radar scans run as ONE background job per universe (2026-12-10).
# A full F&O scan takes 1.5-3 min, longer than Cloudflare's 100 s limit, so
# an HTTP request must never wait for it (that gave "HTTP 524"). The page
# starts a job, keeps showing the last result and polls
# /api/scan_breakout_radar/status. The startup warm-up, the 5-min alert loop
# and the page all share the same job, so two scans never run at once.
import threading as _rthreading
import time as _rtime
_radar_jobs: dict = {}          # mode -> {running, started_at, finished_at, error, seconds}
_radar_jobs_lock = _rthreading.Lock()


def _radar_mode(mode=None):
    mode = mode or (config.BREAKOUT_RADAR_UNIVERSE or "fno")
    try:
        return universe_mod.normalize_nifty_mode(mode)
    except ValueError:
        return "fno"


def _radar_job_claim(mode) -> bool:
    """Mark a scan for `mode` as running; False if one already is."""
    with _radar_jobs_lock:
        job = _radar_jobs.setdefault(mode, {})
        if job.get("running"):
            return False
        job.update(running=True, started_at=_rtime.time(), error=None)
        return True


def _radar_scan_body(mode):
    try:
        print(f"Running Breakout Radar scan ({mode})...")
        t0 = _rtime.time()
        payload = breakout_radar.scan_breakout_radar(_client, _universe_df, universe_mode=mode)
        _breakout_radar_cache[mode] = {
            "generated_at": payload["generated_at"],
            "payload": payload,
        }
        print(
            f"Breakout Radar ready: {payload.get('num_results', 0)} symbol(s) on "
            f"{payload.get('universe_label', mode)} in {_rtime.time() - t0:.0f}s."
        )
        with _radar_jobs_lock:
            _radar_jobs[mode].update(error=None, seconds=round(_rtime.time() - t0))
        return payload
    except Exception as e:
        import traceback
        traceback.print_exc()
        with _radar_jobs_lock:
            _radar_jobs[mode]["error"] = str(e)
        return None
    finally:
        with _radar_jobs_lock:
            _radar_jobs[mode].update(running=False, finished_at=_rtime.time())


def _start_breakout_radar_job(mode=None) -> bool:
    """Start a background scan unless one is already running for this mode."""
    mode = _radar_mode(mode)
    if not _radar_job_claim(mode):
        return False
    _rthreading.Thread(target=_radar_scan_body, args=(mode,), daemon=True).start()
    return True


def _radar_job_status(mode) -> dict:
    with _radar_jobs_lock:
        job = dict(_radar_jobs.get(mode) or {})
    running = bool(job.get("running"))
    return {
        "scan_running": running,
        "scan_elapsed": round(_rtime.time() - job["started_at"]) if running and job.get("started_at") else None,
        "scan_error": job.get("error"),
        "last_scan_seconds": job.get("seconds"),
        "generated_at": (_breakout_radar_cache.get(mode) or {}).get("generated_at"),
    }


def _refresh_breakout_radar_cache(mode=None):
    """Synchronous scan for the warm-up thread and the alert loop. Skips (and
    returns None) when a scan for this universe is already running."""
    mode = _radar_mode(mode)
    if not _radar_job_claim(mode):
        print(f"Breakout Radar ({mode}): a scan is already running, skipping this one.")
        return None
    return _radar_scan_body(mode)


def _refresh_wsb_cache(mode=None):
    mode = mode or (config.WSB_UNIVERSE or "fno")
    try:
        mode = universe_mod.normalize_nifty_mode(mode)
    except ValueError:
        mode = "fno"
    print(f"Running WSB (Wick Sequence Breakout) scan ({mode})...")
    payload = wick_sequence.scan_wsb(_client, _universe_df, universe_mode=mode)
    _wsb_cache[mode] = {
        "generated_at": payload["generated_at"],
        "payload": payload,
    }
    print(
        f"WSB ready: {payload.get('num_results', 0)} setup(s) on "
        f"{payload.get('universe_label', mode)}."
    )

    # Telegram alerts fire for BOTH BUY and SELL confirmed breakouts, but
    # only when this refresh is for config.WSB_ALERT_UNIVERSE (Nifty 50 by
    # default) — independent of whatever universe the dashboard tab is
    # showing. Dedup is keyed by symbol+direction+breakout_date (same
    # alert_dedup pattern as every other scanner here) so a formation that
    # stays confirmed across repeated polls only alerts once.
    try:
        alert_mode = universe_mod.normalize_nifty_mode(config.WSB_ALERT_UNIVERSE or "nifty50")
    except ValueError:
        alert_mode = "nifty50"
    if config.WSB_SEND_TELEGRAM and mode == alert_mode and market_hours.is_market_open():
        for row in payload.get("results") or []:
            if row.get("status") != "BREAKOUT":
                continue
            key = f"wsb:{row['symbol']}|{row.get('direction')}|{row.get('breakout_date')}"
            if alert_dedup.already_alerted(key):
                continue
            alert_dedup.mark_alerted(key)
            try:
                telegram_alerts.send_telegram_message(telegram_alerts.format_wsb_alert(row))
            except Exception as e:
                print(f"  [warn] WSB telegram alert failed for {row['symbol']}: {e}")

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
    # Outside the scan window (config.SCAN_RESUME_AT..SCAN_PAUSE_AFTER) a
    # Run Scan click only rescans if SCAN_ALLOW_MANUAL_WHEN_PAUSED is on.
    return _is_market_open() or bool(getattr(config, "SCAN_ALLOW_MANUAL_WHEN_PAUSED", False))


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


import threading as _wthreading
_warm_done = _wthreading.Event()


def _warm_all_caches():
    """Start-up warm-up, run on a background thread (2026-12-10).
    1. Pattern pages must never open empty: any pattern/universe with no
       saved result is scanned once now, even while scans are paused (it
       then shows the last close). Defaults first, other universes after.
       Saved results that exist are left alone; the auto-refresh loop
       below rescans them when they are stale during the scan window.
    2. Live tabs (sector, trending, custom baskets) warm only in the window."""
    import time as _time
    try:
        jobs = _pattern_fill_jobs()
        todo = [j for j in jobs if not j[1].get(j[2])]
        if todo:
            print(f"[startup] precomputing {len(todo)} pattern result(s) with no saved scan...", flush=True)
        for label, cache, key, fn in todo:
            if cache.get(key):          # filled meanwhile by a page request
                continue
            t0 = _time.time()
            try:
                fn()
                print(f"[startup] {label} {key} ready in {_time.time() - t0:.0f}s", flush=True)
            except Exception as e:
                print(f"[startup] {label} {key} failed: {e}", flush=True)
        if todo:
            print("[startup] pattern precompute finished.", flush=True)
        # Saved results from an earlier trading session (e.g. yesterday's
        # scan opened today) are rescanned now, even outside the scan window,
        # so every page shows the latest session once the app is up.
        _rescan_previous_session("startup")
    except Exception as e:
        print(f"[startup] pattern precompute error: {e}", flush=True)
    _warm_done.set()        # the auto-refresh loop waits for the precompute
    if not market_hours.scans_allowed():
        print(f"[startup] {market_hours.pause_label()} - live tabs keep their last data.", flush=True)
        return
    try:
        _refresh_sector_cache()
        _refresh_trending_cache()
        _refresh_custom_basket_cache()
        print("[startup] background cache warm-up finished for all tabs.", flush=True)
    except Exception as e:
        print(f"[startup] background cache warm-up error: {e}", flush=True)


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


def _breakout_radar_alert_loop():
    """Server-side background loop for the Breakout Radar Telegram alert:
    every BREAKOUT_RADAR_ALERT_INTERVAL_MINUTES DURING market hours, rescans
    Breakout Radar (the scan itself sends the alerts, once per stock/setup/
    direction per day) even if nobody has the dashboard open."""
    import time as _time

    poll_seconds = 30
    interval_seconds = config.BREAKOUT_RADAR_ALERT_INTERVAL_MINUTES * 60
    last_check = 0.0
    print(f"[background-alerts] breakout-radar loop started "
          f"(every {config.BREAKOUT_RADAR_ALERT_INTERVAL_MINUTES}m during market hours)", flush=True)

    while True:
        try:
            if (config.BREAKOUT_RADAR_SEND_TELEGRAM and _is_market_open()
                    and (_time.time() - last_check) >= interval_seconds):
                last_check = _time.time()
                print("[background-alerts] rechecking breakout radar...", flush=True)
                _refresh_breakout_radar_cache()
        except Exception as e:
            print(f"[background-alerts] breakout-radar loop error: {e}", flush=True)
        _time.sleep(poll_seconds)


def _wsb_alert_loop():
    """Server-side background loop for Wick Sequence Breakout, same pattern
    as _trending_alert_loop/_episodic_pivot_alert_loop above: every
    WSB_ALERT_INTERVAL_MINUTES DURING market hours, re-scans WSB on
    config.WSB_ALERT_UNIVERSE (Nifty 50 by default — see _refresh_wsb_cache)
    so a fresh BUY or SELL breakout gets Telegram-alerted even if nobody
    has the dashboard open and nobody clicks "Run Scan". Sleeps outside
    market hours and resumes automatically the next session simply because
    _is_market_open() starts returning True again."""
    import time as _time

    poll_seconds = 60
    interval_seconds = config.WSB_ALERT_INTERVAL_MINUTES * 60
    last_check = 0.0
    print(f"[background-alerts] WSB loop started "
          f"(every {config.WSB_ALERT_INTERVAL_MINUTES}m during market hours, "
          f"universe={config.WSB_ALERT_UNIVERSE})", flush=True)

    while True:
        try:
            if _is_market_open() and (_time.time() - last_check) >= interval_seconds:
                last_check = _time.time()
                print("[background-alerts] rechecking WSB (wick sequence breakout)...", flush=True)
                _refresh_wsb_cache(config.WSB_ALERT_UNIVERSE or "nifty50")
        except Exception as e:
            print(f"[background-alerts] WSB loop error: {e}", flush=True)
        _time.sleep(poll_seconds)


if (
    _os.environ.get("WERKZEUG_RUN_MAIN") == "true"
    or _os.environ.get("FLASK_DEBUG", "1") in ("0", "false", "False")
):
    import threading as _threading
    _threading.Thread(target=_trending_alert_loop, daemon=True).start()
    _threading.Thread(target=_episodic_pivot_alert_loop, daemon=True).start()
    _threading.Thread(target=_wsb_alert_loop, daemon=True).start()
    _threading.Thread(target=_breakout_radar_alert_loop, daemon=True).start()


# --------------------------------------------------------------------------
# Pattern auto-refresh (2026-12-10), like swingedge.info: a pattern page
# never needs a Scan button. Each tab answers at once from its saved cache
# (scan_store.PersistentCache), and this loop rescans every pattern +
# universe that has a saved result once it is older than
# PATTERN_AUTO_REFRESH_MINUTES, during the scan window only. One scan at a
# time, so Kite/Yahoo are not hit by everything at once. Breakout Radar has
# its own 5-minute loop and is left out here.
# --------------------------------------------------------------------------
import scan_store as _scan_store


def _pattern_refresh_jobs():
    """(label, cache, key, refresh_fn) for every saved pattern result."""
    import stage2_scanner
    import luk_scanner
    import avwap_scanner
    import stage2_chart
    jobs = []

    def keyed(label, cache, default, fn):
        keys = set(cache.keys())
        if default:
            keys.add(default)
        for k in sorted(keys, key=str):
            jobs.append((label, cache, k, (lambda k=k: fn(k))))

    keyed("Darvas", _darvax_cache, f"{config.DARVAX_UNIVERSE or 'nifty200'}_daily", _refresh_darvax_cache)
    keyed("Episodic Pivot", _episodic_pivot_cache, config.EP_UNIVERSE or "nifty50", _refresh_episodic_pivot_cache)
    keyed("WSB", _wsb_cache, config.WSB_UNIVERSE or "fno", _refresh_wsb_cache)
    keyed("Stock for day", _stock_for_day_cache, config.STOCK_FOR_DAY_UNIVERSE or "nifty100", _refresh_stock_for_day_cache)

    def s2(k):
        _stage2_cache[k] = stage2_scanner.scan_stage2(k[0], k[1])

    def luk(k):
        stage2_chart._luk_cache[k] = luk_scanner.scan(k[0], k[1])

    def avwap(k):
        stage2_chart._avwap_cache[k] = avwap_scanner.scan(k[0], k[1])

    keyed("Stage 2", _stage2_cache, None, s2)
    keyed("Martin Luk", stage2_chart._luk_cache, None, luk)
    keyed("AVWAP", stage2_chart._avwap_cache, None, avwap)
    return jobs


_ALL_UNIVERSES = ("nifty50", "nifty100", "nifty200", "nifty500", "fno")


def _pattern_fill_jobs():
    """Every pattern page + universe the dashboard offers, defaults first:
    (label, cache, key, fn). Used by the start-up precompute."""
    import stage2_scanner
    import luk_scanner
    import avwap_scanner
    import stage2_chart
    s2_src = None if _os.environ.get("DATA_SOURCE_STAGE2") else DATA_SOURCE

    def s2(k):
        _stage2_cache[k] = stage2_scanner.scan_stage2(k[0], k[1])

    def luk(k):
        stage2_chart._luk_cache[k] = luk_scanner.scan(k[0], k[1])

    def avwap(k):
        stage2_chart._avwap_cache[k] = avwap_scanner.scan(k[0], k[1])

    specs = [
        ("Breakout Radar", _breakout_radar_cache, _radar_mode(), lambda k: _refresh_breakout_radar_cache(k), list(_ALL_UNIVERSES)),
        ("Darvas", _darvax_cache, f"{config.DARVAX_UNIVERSE or 'nifty200'}_daily", _refresh_darvax_cache, [f"{u}_daily" for u in _ALL_UNIVERSES]),
        ("Episodic Pivot", _episodic_pivot_cache, config.EP_UNIVERSE or "nifty50", _refresh_episodic_pivot_cache, list(_ALL_UNIVERSES)),
        ("WSB", _wsb_cache, config.WSB_UNIVERSE or "fno", _refresh_wsb_cache, list(_ALL_UNIVERSES)),
        ("Stock for day", _stock_for_day_cache, config.STOCK_FOR_DAY_UNIVERSE or "nifty100", _refresh_stock_for_day_cache, list(_ALL_UNIVERSES)),
        ("Stage 2", _stage2_cache, ("nifty200", s2_src), s2, [(u, s2_src) for u in ("nifty100", "nifty500", "fno")]),
        ("Martin Luk", stage2_chart._luk_cache, ("nifty500", None), luk, [(u, None) for u in ("nifty200", "fno")]),
        ("AVWAP", stage2_chart._avwap_cache, ("nifty200", None), avwap, [(u, None) for u in ("nifty100", "nifty500", "fno")]),
    ]
    first, later = [], []
    for label, cache, default, fn, others in specs:
        first.append((label, cache, default, (lambda k=default, fn=fn: fn(k))))
        for k in others:
            if k != default:
                later.append((label, cache, k, (lambda k=k, fn=fn: fn(k))))
    return first + later


def _previous_session_jobs():
    """Saved pattern results generated before the latest trading session
    (market_hours.is_previous_session), defaults first, no duplicates."""
    seen, out = set(), []
    for label, cache, key, fn in _pattern_fill_jobs() + _pattern_refresh_jobs():
        if (label, key) in seen:
            continue
        seen.add((label, key))
        entry = cache.get(key)
        if entry and market_hours.is_previous_session(_scan_store.generated_at(entry)):
            out.append((label, cache, key, fn))
    return out


def _rescan_previous_session(tag):
    import time as _time
    jobs = _previous_session_jobs()
    if not jobs:
        return 0
    print(f"[{tag}] rescanning {len(jobs)} result(s) saved in an earlier session...", flush=True)
    for label, cache, key, fn in jobs:
        entry = cache.get(key)
        if entry and not market_hours.is_previous_session(_scan_store.generated_at(entry)):
            continue                    # refreshed meanwhile by a page request
        t0 = _time.time()
        try:
            fn()
            print(f"[{tag}] {label} {key} updated to the latest session in {_time.time() - t0:.0f}s", flush=True)
        except Exception as e:
            print(f"[{tag}] {label} {key} failed: {e}", flush=True)
    return len(jobs)


def _pattern_auto_refresh_loop():
    import time as _time
    every = float(getattr(config, "PATTERN_AUTO_REFRESH_MINUTES", 15) or 0)
    if every <= 0:
        print("[auto-refresh] pattern auto-refresh is off (PATTERN_AUTO_REFRESH_MINUTES=0).", flush=True)
        return
    _warm_done.wait()       # let the start-up precompute finish first
    _time.sleep(60)
    last_try = {}           # (label, key) -> time of last attempt, so a failing scan waits a full interval
    while True:
        try:
            if not market_hours.scans_allowed():
                # App left running across the close (or overnight): bring
                # results made before the latest close up to it, once.
                if _time.time() - last_try.get(("_prev_session", None), 0) >= every * 60:
                    last_try[("_prev_session", None)] = _time.time()
                    _rescan_previous_session("auto-refresh")
            else:
                for label, cache, key, fn in _pattern_refresh_jobs():
                    if not market_hours.scans_allowed():
                        break
                    if _scan_store.age_minutes(cache.get(key)) < every:
                        continue
                    if _time.time() - last_try.get((label, key), 0) < every * 60:
                        continue
                    t0 = last_try[(label, key)] = _time.time()
                    try:
                        fn()
                        print(f"[auto-refresh] {label} {key} rescanned in {_time.time() - t0:.0f}s", flush=True)
                    except Exception as e:
                        print(f"[auto-refresh] {label} {key} failed: {e}", flush=True)
        except Exception as e:
            print(f"[auto-refresh] loop error: {e}", flush=True)
        _time.sleep(60)


if (
    _os.environ.get("WERKZEUG_RUN_MAIN") == "true"
    or _os.environ.get("FLASK_DEBUG", "1") in ("0", "false", "False")
):
    _threading.Thread(target=_warm_all_caches, daemon=True, name="startup-warm").start()
    _threading.Thread(target=_pattern_auto_refresh_loop, daemon=True, name="pattern-auto-refresh").start()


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
        wsb_universe=config.WSB_UNIVERSE or "fno",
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
    fresh = request.args.get("fresh") in ("1", "true", "True")
    if _want_refresh() or fresh or not cached:
        try:
            payload = stage2_scanner.scan_stage2(mode, src, fresh_data=fresh)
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
        mode = _radar_mode(_breakout_radar_universe_arg())
        refresh = _want_refresh()
        cached = _breakout_radar_cache.get(mode) or {}
        if _should_refresh(refresh, cached.get("generated_at")):
            # Never scan inside the request (Cloudflare cuts it at 100 s):
            # start / join the background job and answer straight away.
            _start_breakout_radar_job(mode)
        out = dict(cached.get("payload") or {})
        if not cached:
            out.update({"pending": True, "results": [], "num_results": 0})
        out.update(_radar_job_status(mode))
        out["market_open"] = _is_market_open()
        out["cached"] = True
        return jsonify(out)
    except Exception as e:
        print(f"[breakout_radar] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e), "results": [], "num_results": 0}), 500


@app.route("/api/stockchart/<path:symbol>")
def api_stockchart(symbol):
    """Daily OHLCV for the embedded stock chart (static/stockchart.js) used by
    the Breakout Radar drawer and the header's stock search. ?period=1y|2y|3y|5y
    (default 2y, enough for EMA 200), ?source=kite|yahoo|auto, ?fresh=1.
    Goes through stage2_scanner's shared per-symbol daily cache."""
    from flask import request
    import pandas as pd
    import stage2_scanner
    sym = "".join(c for c in str(symbol).upper() if c.isalnum() or c in "-&_ ").strip()
    tf = (request.args.get("tf") or "1d").strip().lower()
    if tf in ("5m", "15m", "1h"):
        return _stockchart_intraday(sym, tf)
    period = request.args.get("period") or "2y"
    if period not in ("1y", "2y", "3y", "5y"):
        period = "2y"
    source = (request.args.get("source") or "").strip().lower() or None
    if source not in (None, "auto", "kite", "yahoo"):
        source = None
    try:
        if request.args.get("fresh") in ("1", "true", "True") and " " not in sym:
            client, used = stage2_scanner.data_client("stage2", source)
            d = stage2_scanner.fetch_daily([sym], period=period, scanner="stage2", source=used,
                                           client=client, fresh_data=True).get(sym, pd.DataFrame())
        else:
            d, used = stage2_scanner.fetch_symbol_daily(sym, period=period, scanner="stage2", source=source)
        if d is None or d.empty:
            return jsonify({"error": f"No daily data for {sym}"}), 404
        d = d.copy()
        d.index = pd.to_datetime(d.index)
        if d.index.tz is not None:
            d.index = d.index.tz_localize(None)
        d = d.dropna(subset=["open", "high", "low", "close"])
        if tf == "1w":   # weekly candles resampled from the daily cache (week ending Friday)
            agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
            if "volume" in d.columns:
                agg["volume"] = "sum"
            d = d.resample("W-FRI").agg(agg).dropna(subset=["open"])
            d.index = d.index - pd.Timedelta(days=4)     # label each week by its Monday
        r = lambda x: round(float(x), 2)
        candles = [
            {"time": i.strftime("%Y-%m-%d"), "open": r(row["open"]), "high": r(row["high"]),
             "low": r(row["low"]), "close": r(row["close"]),
             "volume": int(row["volume"]) if "volume" in d.columns and pd.notna(row["volume"]) else 0}
            for i, row in d.iterrows()
        ]
        return jsonify({"symbol": sym, "source": used, "period": period, "tf": "1w" if tf == "1w" else "1d", "candles": candles})
    except Exception as e:
        print(f"[stockchart] {sym} failed: {e}")
        return jsonify({"error": str(e)}), 500


# Intraday candles for the Vela charts' 5m / 15m / 1h buttons (2026-12-11).
# The data client caches each symbol+interval on disk for ~10 minutes
# (yahoo_client / kite_client get_history), so flipping timeframes is cheap.
_INTRADAY_TF = {"5m": ("5minute", 10), "15m": ("15minute", 30), "1h": ("60minute", 120)}


def _stockchart_intraday(sym: str, tf: str):
    import pandas as pd
    interval, days = _INTRADAY_TF[tf]
    try:
        row = _universe_df[_universe_df["tradingsymbol"] == sym]
        token = int(row.iloc[0]["instrument_token"]) if not row.empty else 0
        if not token and DATA_SOURCE == "kite":
            return jsonify({"error": f"{sym} is not in the scanner universe, so Kite intraday data is not available"}), 404
        to_dt = datetime.now()
        df = _client.get_history(token, sym, interval, to_dt - dt.timedelta(days=days), to_dt)
        if df is None or df.empty:
            return jsonify({"error": f"No {tf} data for {sym}"}), 404
        ts = pd.to_datetime(df["date"])
        # Real epoch ms (the page renders them in India time): Kite gives
        # +05:30-aware times, Yahoo naive India-local ones.
        ts = ts.dt.tz_convert("Asia/Kolkata") if ts.dt.tz is not None else ts.dt.tz_localize("Asia/Kolkata")
        epoch = pd.Timestamp("1970-01-01", tz="UTC")
        ms = ((ts.dt.tz_convert("UTC") - epoch) // pd.Timedelta(milliseconds=1)).tolist()
        r = lambda x: round(float(x), 2)
        candles = [
            {"time": int(t), "open": r(o), "high": r(h), "low": r(l), "close": r(c),
             "volume": int(v) if pd.notna(v) else 0}
            for t, o, h, l, c, v in zip(ms, df["open"], df["high"], df["low"], df["close"],
                                        df["volume"] if "volume" in df.columns else [0] * len(df))
            if pd.notna(o) and pd.notna(c)
        ]
        return jsonify({"symbol": sym, "source": DATA_SOURCE, "tf": tf, "interval": interval,
                        "timezone": "Asia/Kolkata", "candles": candles})
    except Exception as e:
        print(f"[stockchart] {sym} {tf} failed: {e}")
        return jsonify({"error": str(e)}), 500


def _wsb_universe_arg() -> str:
    from flask import request
    raw = (request.args.get("universe") or config.WSB_UNIVERSE or "fno")
    try:
        return universe_mod.normalize_nifty_mode(raw)
    except ValueError:
        return "fno"


@app.route("/api/wick-sequence", methods=["POST", "GET"])
def api_wick_sequence():
    """Wick Sequence Breakout (WSB) live scan — a cluster of wick-rejection
    or high-volume-absorption candles, then a breakout confirmed by which
    side carried more of the window's volume (see wick_sequence.py's
    module docstring). Ported from a public TradingView Pine Script v6
    indicator; needs real traded volume per bar, so this only ever runs
    over equities/F&O stocks, never an index."""
    try:
        mode = _wsb_universe_arg()
        refresh = _want_refresh()
        cached = _wsb_cache.get(mode) or {}
        if _should_refresh(refresh, cached.get("generated_at")):
            _refresh_wsb_cache(mode)
            cached = _wsb_cache.get(mode) or {}
        out = dict(cached.get("payload") or {})
        out["market_open"] = _is_market_open()
        out["cached"] = not refresh
        return jsonify(out)
    except Exception as e:
        print(f"[wick-sequence] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e), "results": [], "num_results": 0}), 500


@app.route("/api/wick-sequence/backtest", methods=["POST", "GET"])
def api_wick_sequence_backtest():
    """Historical backtest of the WSB rules (see wick_sequence_backtest.py
    / wick_sequence_backtest_report.py) — every historical confirmed
    breakout per symbol over the trailing config.WSB_BACKTEST_MONTHS
    window, simulated against the same ATR stop / R-multiple targets the
    live scanner computes. First run fetches and caches months of 15-min
    history per symbol (can take a while); later runs reuse that disk
    cache and are fast unless ?refresh=1 is passed, which also re-fetches
    each symbol's missing/most-recent bars."""
    try:
        refresh = _want_refresh()
        report = wick_sequence_backtest_report.get_report(kite_client=_client, refresh=refresh)
        return jsonify(report)
    except Exception as e:
        print(f"[wick-sequence/backtest] failed: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e), "trades": 0, "trades_detail": []}), 500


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
                row["chart_url"] = episodic_pivot.tradingview_chart_url(sym)  # in-app /chart/SYM (cached scans may hold old TradingView links)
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


@app.route("/api/scan_breakout_radar/status")
def api_scan_breakout_radar_status():
    """Cheap poll for the Radar page while a background scan runs."""
    return jsonify(_radar_job_status(_radar_mode(_breakout_radar_universe_arg())))


@app.route("/api/option_flow/<path:symbol>")
def api_option_flow(symbol):
    """Option Flow tab of the stock panel: nearest-expiry chain with volume,
    OI change, build-up, walls, PCR, max pain and one suggested strike.
    ?bias=bullish|bearish and ?entry=&stop=&t1=&t2= come from the Radar row."""
    from flask import request
    import option_flow
    sym = "".join(c for c in str(symbol).upper() if c.isalnum() or c in "-&_").strip()
    bias = request.args.get("bias") if request.args.get("bias") in ("bullish", "bearish") else None

    def num(k):
        try:
            return float(request.args.get(k))
        except (TypeError, ValueError):
            return None
    plan = {k: num(k) for k in ("entry", "stop", "t1", "t2")}
    plan = plan if plan["entry"] and plan["stop"] and plan["t1"] else None
    try:
        return jsonify(option_flow.get_option_flow(_client, sym, bias=bias, plan=plan))
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"Option flow failed: {e}"})


@app.route("/chart/<path:symbol>")
def stock_chart_page(symbol):
    """In-app stock chart (LuxAlgo Vela, static/stockchart.js). Every "Chart"
    link and Telegram alert points here instead of TradingView. Optional
    ?entry=&sl=&target= (or t1/t2/t3) draw trade-plan lines."""
    sym = "".join(c for c in str(symbol).upper() if c.isalnum() or c in "-&_").strip() or "NIFTY"
    return render_template("stock_chart.html", symbol=sym)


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


# --------------------------------------------------------------------------
# Every scan runs as a background job (2026-12-10).
# The Cloudflare tunnel cuts any request at 100 s (HTTP 524), and cold scans
# (Darvas, Episodic Pivot, WSB, Stage 2, AVWAP, Luk, backtests...) can take
# longer. Each /api/ scan view now runs on a worker thread: if it finishes
# within JOB_INLINE_WAIT_S the answer is returned as before; otherwise the
# request gets HTTP 202 + an X-Scan-Job id and the page polls /api/job/<id>
# (static/jobfetch.js does that transparently for every fetch() call).
# The same request made again while its job runs joins that job instead of
# starting a second scan.
# --------------------------------------------------------------------------
import hashlib as _hashlib
import json
import threading as _jthreading
import time as _jtime
import uuid as _uuid
from functools import wraps as _wraps
from flask import request as _jreq, copy_current_request_context as _copy_ctx

JOB_INLINE_WAIT_S = 25          # answer directly when the scan is this quick
JOB_POLL_WAIT_S = 25            # /api/job/<id> long-polls this long
JOB_KEEP_S = 15 * 60            # finished results kept for late pollers
_jobs: dict = {}                # id -> {key, event, started, done, status, body, mimetype, headers}
_jobs_by_key: dict = {}         # request key -> running job id
_jobs_lock = _jthreading.Lock()

# /api routes that are NOT wrapped: own job logic, writes, cheap status calls.
_JOB_SKIP_PREFIXES = ("/api/job", "/api/scan_breakout_radar", "/api/tracked", "/api/scan_status")


@app.route("/api/scan_status")
def api_scan_status():
    """Scan window state for the pages: scans_allowed, scan_pause_label..."""
    return jsonify(market_hours.scan_status())


@app.after_request
def _scan_pause_header(resp):
    # Every /api answer tells the page whether scans are paused, so it can
    # show "Scans paused until 9:15 AM" and stop auto-refreshing.
    try:
        if _jreq.path.startswith("/api/"):
            label = market_hours.pause_label()
            resp.headers["X-Scan-Paused"] = label or "0"
            resp.headers["Access-Control-Expose-Headers"] = "X-Scan-Paused, X-Scan-Job"
    except Exception:
        pass
    return resp


def _job_cleanup():
    now = _jtime.time()
    for jid in [j for j, v in _jobs.items() if v["done"] and now - v["done"] > JOB_KEEP_S]:
        _jobs.pop(jid, None)


def _job_response(job, wait_s):
    from flask import Response
    job["event"].wait(timeout=wait_s)
    if job["done"]:
        return Response(job["body"], status=job["status"], mimetype=job["mimetype"])
    body = json.dumps({"job_id": job["id"], "scan_running": True,
                       "elapsed": round(_jtime.time() - job["started"]),
                       "message": "Scan is running in the background."})
    return Response(body, status=202, mimetype="application/json",
                    headers={"X-Scan-Job": job["id"], "Cache-Control": "no-store"})


def _background_job(view):
    @_wraps(view)
    def wrapper(*args, **kwargs):
        raw = _jreq.get_data(cache=True)        # read the body now; the thread reuses it
        key = _hashlib.sha1(f"{_jreq.method} {_jreq.full_path}".encode() + raw).hexdigest()
        with _jobs_lock:
            _job_cleanup()
            jid = _jobs_by_key.get(key)
            job = _jobs.get(jid) if jid else None
            if job is None or job["done"]:
                jid = _uuid.uuid4().hex[:12]
                job = {"id": jid, "key": key, "event": _jthreading.Event(), "started": _jtime.time(),
                       "done": None, "status": None, "body": b"", "mimetype": "application/json",
                       "path": _jreq.path}
                _jobs[jid] = job
                _jobs_by_key[key] = jid

                @_copy_ctx
                def run():
                    try:
                        rv = app.make_response(view(*args, **kwargs))
                        job.update(status=rv.status_code, body=rv.get_data(), mimetype=rv.mimetype)
                    except Exception as e:
                        import traceback
                        traceback.print_exc()
                        job.update(status=500, body=json.dumps({"error": f"Scan failed: {e}"}).encode(),
                                   mimetype="application/json")
                    finally:
                        job["done"] = _jtime.time()
                        with _jobs_lock:
                            if _jobs_by_key.get(key) == jid:
                                _jobs_by_key.pop(key, None)
                        job["event"].set()
                        secs = job["done"] - job["started"]
                        if secs > JOB_INLINE_WAIT_S:
                            print(f"[job] {job['path']} finished in {secs:.0f}s (background)", flush=True)

                _jthreading.Thread(target=run, daemon=True, name=f"job-{jid}").start()
        return _job_response(job, JOB_INLINE_WAIT_S)
    return wrapper


@app.route("/api/job/<job_id>")
def api_job(job_id):
    """Poll a background scan: 202 while running, then the scan's own answer."""
    job = _jobs.get(job_id)
    if job is None:
        return jsonify({"error": "This scan job is no longer known (the app may have restarted). Run the scan again."}), 404
    return _job_response(job, JOB_POLL_WAIT_S)


def _wrap_scan_routes():
    wrapped = []
    for rule in app.url_map.iter_rules():
        r = str(rule.rule)
        if not r.startswith("/api/") or r.startswith(_JOB_SKIP_PREFIXES):
            continue
        ep = rule.endpoint
        view = app.view_functions.get(ep)
        if view is None or getattr(view, "_bg_wrapped", False):
            continue
        w = _background_job(view)
        w._bg_wrapped = True
        app.view_functions[ep] = w
        wrapped.append(r)
    print(f"[job] {len(wrapped)} scan route(s) run as background jobs.")


_wrap_scan_routes()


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
        port=int(os.environ.get("SCANNER_PORT", "5000")),
        debug=debug,
        use_reloader=debug,
        extra_files=[
            str(Path(__file__).resolve().parent / "templates" / "index.html"),
            str(Path(__file__).resolve().parent / "config.py"),
        ],
    )
