"""
Single source of truth for "is NSE market open right now" and "may scans
run right now" - used to gate data refreshes (app.py's _should_refresh), the
background scan / Telegram loops, the startup warm-up, scheduled_scan.py and
every Telegram alert send site, so nothing scans or alerts outside the scan
window even from an edge-case code path.

Scan window (2026-12-10, user request): Mon-Fri, config.SCAN_RESUME_AT
(09:15) to config.SCAN_PAUSE_AFTER (15:30), India time (UTC+05:30, computed
directly so it doesn't depend on the PC's time zone or the tzdata package).
Outside it the apps stay reachable and show the last results, but nothing
re-scans until the next weekday at 09:15. Exchange holidays are not known
here, so a holiday that falls on a weekday still counts as a scan day.

A standalone module (not part of app.py) so the scanner submodules can
import it without a circular import back into app.py.
"""
from datetime import datetime, time as dtime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def _hhmm(value, default):
    try:
        h, m = str(value).strip().split(":")
        return dtime(int(h), int(m))
    except Exception:
        return default


def _window():
    try:
        import config
        start = _hhmm(getattr(config, "SCAN_RESUME_AT", "09:15"), dtime(9, 15))
        end = _hhmm(getattr(config, "SCAN_PAUSE_AFTER", "15:30"), dtime(15, 30))
    except Exception:
        start, end = dtime(9, 15), dtime(15, 30)
    return start, end


def now_ist() -> datetime:
    return datetime.now(IST)


def is_market_open(now: datetime = None) -> bool:
    """True Mon-Fri between SCAN_RESUME_AT and SCAN_PAUSE_AFTER (IST)."""
    now = now or now_ist()
    if now.weekday() >= 5:  # Sat/Sun
        return False
    start, end = _window()
    return start <= now.time().replace(tzinfo=None) <= end


def scans_allowed(now: datetime = None) -> bool:
    """Scans and alerts may run right now (same window as is_market_open)."""
    return is_market_open(now)


def next_resume(now: datetime = None) -> datetime:
    """When scans next start (IST): today at SCAN_RESUME_AT if that's still
    ahead on a weekday, else the next weekday at SCAN_RESUME_AT."""
    now = now or now_ist()
    start, _ = _window()
    day = now.date()
    for i in range(8):
        d = day + timedelta(days=i)
        cand = datetime.combine(d, start, tzinfo=IST)
        if d.weekday() < 5 and cand > now:
            return cand
    return datetime.combine(day + timedelta(days=1), start, tzinfo=IST)


def last_session_close(now: datetime = None) -> datetime:
    """End of the latest COMPLETED trading session (IST): today at
    SCAN_PAUSE_AFTER if that has passed on a weekday, else the previous
    weekday's close."""
    now = now or now_ist()
    _, end = _window()
    for i in range(8):
        d = now.date() - timedelta(days=i)
        cand = datetime.combine(d, end, tzinfo=IST)
        if d.weekday() < 5 and cand <= now:
            return cand
    return datetime.combine(now.date() - timedelta(days=1), end, tzinfo=IST)


def is_previous_session(ts, now: datetime = None) -> bool:
    """True when a result generated at `ts` (datetime; naive = IST) misses a
    session that has since started: it predates the latest close, or it was
    made before today's open while the market is open now. None -> True."""
    if ts is None:
        return True
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=IST)
    now = now or now_ist()
    if ts < last_session_close(now):
        return True
    if is_market_open(now):
        start, _ = _window()
        return ts < datetime.combine(now.date(), start, tzinfo=IST)
    return False


def pause_label(now: datetime = None) -> str:
    """'' while scans run, else e.g. 'Scans paused until 9:15 AM Mon'."""
    now = now or now_ist()
    if scans_allowed(now):
        return ""
    r = next_resume(now)
    when = r.strftime("%I:%M %p").lstrip("0")
    if r.date() == now.date():
        day = "today"
    elif r.date() == now.date() + timedelta(days=1):
        day = "tomorrow"
    else:
        day = r.strftime("%a")
    return f"Scans paused until {when} {day}"


def scan_status() -> dict:
    now = now_ist()
    start, end = _window()
    return {
        "scans_allowed": scans_allowed(now),
        "scan_pause_label": pause_label(now),
        "scan_window": f"{start:%H:%M}-{end:%H:%M} IST, Mon-Fri",
        "scans_resume_at": next_resume(now).isoformat(),
    }


if __name__ == "__main__":
    # Used by the .bat files: exit 0 when scans may run, 3 when paused.
    import sys
    st = scan_status()
    if not st["scans_allowed"]:
        print(f"{st['scan_pause_label']} (scan window {st['scan_window']}).")
    sys.exit(0 if st["scans_allowed"] else 3)
