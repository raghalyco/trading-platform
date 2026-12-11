"""
Run the daily scanners and send the results to Telegram, from this PC.

Replaces the Claude scheduled task that used to do this. Windows Task
Scheduler starts it through run_scheduled_scan.bat (register it once with
register_scan_schedule.ps1). Uses TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID from
scanner/.env, the same settings the dashboard's alerts use.

    python scheduled_scan.py                     # all scanners
    python scheduled_scan.py --only luk avwap    # a subset
    python scheduled_scan.py --only darvax       # DarvaX breakouts only (alert-only, see below)
    python scheduled_scan.py --dry-run           # print the messages, send nothing
    python scheduled_scan.py --force             # also run on weekends/holidays
    python scheduled_scan.py --fresh-data        # ignore the shared price cache
"""
import argparse
import html
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(dotenv_path=HERE / ".env")      # before config/telegram_alerts read the env

import pandas as pd                          # noqa: E402

import stage2_scanner as s2                  # noqa: E402
import luk_scanner                           # noqa: E402
import avwap_scanner                         # noqa: E402
import darvax                                # noqa: E402
import config                                # noqa: E402
import telegram_alerts                       # noqa: E402
from data_source import get_data_client      # noqa: E402

TG_LIMIT = 3900          # Telegram caps a message at 4096 chars; leave room
MAX_ROWS = 25            # rows listed per scanner; the rest are counted


def _f(x, nd=2):
    try:
        return f"{float(x):,.{nd}f}"
    except (TypeError, ValueError):
        return "—"


def _sym(r):
    return f"<b>{html.escape(str(r['symbol']))}</b>"


# --- one formatter per scanner: (header lines, row lines) -------------------

def fmt_luk(p):
    m = p.get("market") or {}
    mood = {True: "HEALTHY", False: "WEAK"}.get(m.get("ok"), "UNKNOWN")
    head = [f"📊 <b>Martin Luk</b> — {html.escape(p['universe_label'])}",
            f"Nifty {m.get('nifty', '—')} vs EMA50 {m.get('ema50', '—')}: {mood}",
            f"{p['num_triggers']} triggers, {p['num_results']} setups "
            f"(scanned {p['scanned']}/{p['universe_size']})"]
    rows = []
    for r in p["results"]:
        icon = "🟢" if r["status"] == "TRIGGER" else "🟡"
        rows.append(f"{icon} {_sym(r)} {html.escape(r['setup'])} {r['status']} | "
                    f"E {_f(r['entry'])} SL {_f(r['sl'])} ({_f(r['risk_pct'], 1)}%) "
                    f"T3R {_f(r['target_3r'])} | RS {r['rs_pctl']}")
    return head, rows


def fmt_avwap(p):
    head = [f"📈 <b>AVWAP mini-coil</b> — {html.escape(p['universe_label'])}",
            f"{p['num_triggers']} triggers, {p['num_watch']} watch "
            f"(scanned {p['scanned']}/{p['universe_size']})"]
    rows = []
    for r in p["results"]:
        icon = "🟢" if r["status"] == "TRIGGER" else "🟡"
        ago = r.get("sessions_ago", 0)
        when = "today" if ago == 0 else f"{ago}d ago"
        rows.append(f"{icon} {_sym(r)} {r['status']} {when} | "
                    f"E {_f(r['entry'])} SL {_f(r['sl'])} ({_f(r['risk_pct'], 1)}%) | "
                    f"AVWAP {_f(r['avwap'])} ({html.escape(str(r.get('anchor_type', '')))}) "
                    f"vol {_f(r.get('volume_x'), 1)}x")
    return head, rows


def fmt_stage2(p):
    head = [f"🚀 <b>Stage 2</b> — {html.escape(p['universe_label'])} ex-Nifty50",
            f"{p['num_setups']} setups, {p['num_watch']} watch, {p['num_results']} in Stage 2 "
            f"(scanned {p['scanned']}/{p['universe_size']})"]
    rows = []
    for r in p["results"]:
        if not (r.get("setup") or str(r["status"]).startswith("WATCH")):
            continue                     # plain Stage 2 names, no setup: too many to list
        icon = "🟢" if r.get("setup") else "🟡"
        line = f"{icon} {_sym(r)} {html.escape(str(r['status']))}"
        if r.get("pattern"):
            line += f" · {html.escape(str(r['pattern']))}"
        if r.get("entry") is not None:
            line += (f" | E {_f(r['entry'])} SL {_f(r['sl'])} ({_f(r['risk_pct'], 1)}%) "
                     f"T 1:4 {_f(r['target_1to4'])}")
        rows.append(line)
    return head, rows


def scan_darvax_scheduled(universe, source=None, fresh_data=False):
    """scan_darvax adapter for this module's uniform (universe, source,
    fresh_data) signature. fresh_data is accepted for uniformity but not
    passed on: scan_darvax reads through the data client's cache, which
    refreshes each symbol's tail. send_telegram=False here — the DarvaX
    alerts themselves are dispatched in main() via
    darvax.notify_confirmed_breakouts so --dry-run can suppress them."""
    _kite, client, _used = get_data_client(source=source)
    return darvax.scan_darvax(client, None, universe_mode=universe, send_telegram=False)


SCANNERS = {
    # name: (scan function, default universe, formatter)
    # formatter None = alert-only scanner (darvax): no daily summary message;
    # main() dispatches its per-stock breakout alerts instead.
    "luk":    (luk_scanner.scan,    "nifty500", fmt_luk),
    "avwap":  (avwap_scanner.scan,  "nifty500", fmt_avwap),
    "stage2": (s2.scan_stage2,      "nifty200", fmt_stage2),
    "darvax": (scan_darvax_scheduled, config.DARVAX_UNIVERSE or "nifty200", None),
}


def build_messages(head, rows):
    """Header + up to MAX_ROWS rows, split into Telegram-sized chunks."""
    shown, extra = rows[:MAX_ROWS], len(rows) - MAX_ROWS
    lines = list(head) + [""] + (shown or ["No setups today."])
    if extra > 0:
        lines.append(f"…and {extra} more on the dashboard.")
    lines.append(f"<i>{datetime.now():%d %b %Y %H:%M} · alert only, no orders placed</i>")
    msgs, cur = [], ""
    for ln in lines:
        if len(cur) + len(ln) + 1 > TG_LIMIT:
            msgs.append(cur)
            cur = ""
        cur += ln + "\n"
    if cur.strip():
        msgs.append(cur)
    return msgs


def save_results(name, p):
    s2.RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    (s2.RESULTS_DIR / f"{name}_{stamp}.json").write_text(json.dumps(p, indent=2, default=str))
    if p["results"]:
        pd.DataFrame(p["results"]).to_csv(s2.RESULTS_DIR / f"{name}_{stamp}.csv", index=False)


def send(text, dry_run):
    if dry_run:
        print(text)
        print("-" * 60)
        return True
    return telegram_alerts.send_telegram_message(text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="+", choices=list(SCANNERS), help="run just these scanners")
    ap.add_argument("--source", choices=["auto", "kite", "yahoo"], default=None,
                    help="data source override (default: DATA_SOURCE settings in .env)")
    ap.add_argument("--fresh-data", action="store_true",
                    help="re-download prices instead of using the shared data cache")
    ap.add_argument("--dry-run", action="store_true", help="print the messages instead of sending")
    ap.add_argument("--force", action="store_true", help="run even outside the scan window (weekends, after 15:30)")
    a = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):      # emoji-safe logs on a cp1252 console
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    # DarvaX breakout alerts are explicitly exempt from the pause (the user
    # asked for them; config.DARVAX_SEND_TELEGRAM), as on the dashboard — so
    # a darvax-only run proceeds even while paused. Any other selection
    # (including "all scanners") keeps the existing pause behaviour.
    requested = a.only or list(SCANNERS)
    if config.TELEGRAM_PAUSE_OTHER_PAGES and not a.dry_run and set(requested) != {"darvax"}:
        print("Paused: config.TELEGRAM_PAUSE_OTHER_PAGES is on, so the scheduled Telegram scan is "
              "skipped. Set it to False in config.py to resume.")
        return 0

    if not a.force:
        import market_hours
        st = market_hours.scan_status()
        if not st["scans_allowed"]:
            print(f"{st['scan_pause_label']} (scan window {st['scan_window']}). Use --force to run anyway.")
            return 0

    failures = 0
    for name in requested:
        scan, universe, fmt = SCANNERS[name]
        print(f"[{datetime.now():%H:%M:%S}] running {name} ({universe})…", flush=True)
        try:
            p = scan(universe, a.source, fresh_data=a.fresh_data)
            save_results(name, p)
            if fmt is None:
                # DarvaX (alert-only): one Telegram alert per confirmed,
                # fresh breakout, dispatched by the scanner module itself
                # (market-window + freshness + confirmation + dedup gates
                # inside). No summary message on quiet days; --dry-run
                # prints instead of sending and marks nothing deduped.
                # Already-alerted breakouts (e.g. sent from the dashboard
                # earlier today) are skipped inside, not failures.
                sent = darvax.notify_confirmed_breakouts(p, dry_run=a.dry_run)
                print(f"[{datetime.now():%H:%M:%S}] darvax: {p['num_results']} results, "
                      f"{sent} breakout alert(s) {'would be sent' if a.dry_run else 'sent'}", flush=True)
                continue
            head, rows = fmt(p)
            for msg in build_messages(head, rows):
                if not send(msg, a.dry_run):
                    failures += 1
            print(f"[{datetime.now():%H:%M:%S}] {name}: {p['num_results']} results", flush=True)
        except Exception as e:
            failures += 1
            traceback.print_exc()
            send(f"⚠️ <b>{name}</b> scan failed: {html.escape(type(e).__name__)}: "
                 f"{html.escape(str(e))[:500]}", a.dry_run)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
