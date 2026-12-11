"""DarvaX Telegram breakout alerts — synthetic, no network, no real sends.

Covers darvax.notify_confirmed_breakouts / confirmed_breakout_hits and the
scan_darvax integration: multiple fresh confirmed breakouts in one scan each
alert; stale bars, unconfirmed boxes (IN_BOX/NEAR_TOP/TRIGGERED/INVALIDATED),
weak volume, a closed market and config-off never alert; dedup is marked only
after a successful send; dry-run prints and marks nothing.

Run: python test_darvax_telegram_alerts.py
"""
import os
import tempfile
from datetime import date, timedelta

import pandas as pd

import alert_dedup
import config
import darvax
import market_hours
import telegram_alerts

TODAY = date(2026, 12, 11)   # a Friday
YESTERDAY = (TODAY - timedelta(days=1)).isoformat()


class FakeSender:
    """Stands in for telegram_alerts.send_telegram_message."""
    def __init__(self, ok=True):
        self.ok = ok
        self.sent = []

    def __call__(self, text, bypass_pause=False):
        if not self.ok:
            return False
        self.sent.append(text)
        return True


def _isolate_dedup():
    d = tempfile.mkdtemp()
    alert_dedup._DEDUP_FILE = os.path.join(d, "keys.json")
    alert_dedup._keys = set()


def _hit(symbol, **kw):
    h = {
        "symbol": symbol, "status": "BREAKOUT", "breakout_date": TODAY.isoformat(),
        "breakout_close": 110.0, "current_close": 110.0,
        "box_top": 100.0, "box_bottom": 90.0, "box_height_pct": 11.1,
        "box_formed_bars": 20, "volume_ratio": 2.5, "quality": 80.0,
    }
    h.update(kw)
    return h


def _payload(results, timeframe="daily"):
    return {"results": results, "timeframe": timeframe, "universe_label": "Nifty 200"}


def _notify(payload, sender, **kw):
    kw.setdefault("today", TODAY)
    kw.setdefault("market_open", True)
    return darvax.notify_confirmed_breakouts(payload, _sender=sender, **kw)


def test_multiple_fresh_breakouts_each_alert():
    _isolate_dedup()
    sender = FakeSender()
    p = _payload([_hit("AAA"), _hit("BBB")])
    sent = _notify(p, sender)
    assert sent == 2, sent
    assert len(sender.sent) == 2
    assert "<b>AAA</b>" in sender.sent[0] and "<b>BBB</b>" in sender.sent[1]
    assert "broke out of its Darvas box (daily)" in sender.sent[0]
    assert "Close ₹110.0 above box top ₹100.0" in sender.sent[0]


def test_stale_breakout_never_alerts():
    _isolate_dedup()
    sender = FakeSender()
    p = _payload([_hit("AAA", breakout_date=YESTERDAY)])
    assert _notify(p, sender) == 0
    assert sender.sent == []


def test_unconfirmed_statuses_never_alert():
    _isolate_dedup()
    sender = FakeSender()
    for status in ("IN_BOX", "NEAR_TOP", "TRIGGERED", "INVALIDATED"):
        p = _payload([_hit("AAA", status=status)])
        assert _notify(p, sender) == 0, status
    assert sender.sent == []


def test_weak_close_or_volume_never_alerts():
    _isolate_dedup()
    sender = FakeSender()
    # Defensive re-checks: a BREAKOUT label alone is not enough.
    assert _notify(_payload([_hit("AAA", breakout_close=99.0, current_close=99.0)]), sender) == 0
    assert _notify(_payload([_hit("AAA", volume_ratio=1.0)]), sender) == 0   # daily gate is 1.5x
    assert _notify(_payload([_hit("AAA", box_top=None)]), sender) == 0
    assert sender.sent == []


def test_closed_market_and_config_off_never_alert():
    _isolate_dedup()
    sender = FakeSender()
    p = _payload([_hit("AAA")])
    assert _notify(p, sender, market_open=False) == 0
    assert _notify(p, sender, send_telegram=False) == 0
    assert sender.sent == []


def test_dedup_once_per_stock_per_day():
    _isolate_dedup()
    sender = FakeSender()
    p = _payload([_hit("AAA"), _hit("BBB")])
    assert _notify(p, sender) == 2
    assert _notify(p, sender) == 0          # same scan again: nothing re-sent
    assert len(sender.sent) == 2


def test_failed_send_is_not_deduped_and_retries():
    _isolate_dedup()
    p = _payload([_hit("AAA")])
    assert _notify(p, FakeSender(ok=False)) == 0
    good = FakeSender()
    assert _notify(p, good) == 1            # retried on the next scan
    assert len(good.sent) == 1


def test_dry_run_prints_but_sends_and_marks_nothing():
    _isolate_dedup()
    sender = FakeSender()
    p = _payload([_hit("AAA")])
    assert _notify(p, sender, dry_run=True) == 1   # would-send count
    assert sender.sent == []
    assert not alert_dedup.already_alerted(f"darvax:AAA|daily|{TODAY.isoformat()}")
    assert _notify(p, sender) == 1                 # real send still fires afterwards


def test_weekly_freshness_uses_week_ending_friday():
    _isolate_dedup()
    sender = FakeSender()
    wed = date(2026, 12, 9)                        # Wednesday of TODAY's week
    p = _payload([_hit("AAA", breakout_date="2026-12-11")], timeframe="weekly")
    assert _notify(p, sender, today=wed) == 1      # Friday-labelled current weekly bar
    stale = _payload([_hit("BBB", breakout_date="2026-12-04")], timeframe="weekly")
    assert _notify(stale, sender, today=wed) == 0  # previous week's bar: stale


def test_scan_darvax_alerts_directly_and_preserves_results():
    """End-to-end through scan_darvax: results unchanged, one alert for the
    fresh confirmed breakout, none for the stale one."""
    _isolate_dedup()
    saved = {
        "evaluate": darvax.evaluate_symbol_darvax,
        "send": telegram_alerts.send_telegram_message,
        "is_open": market_hours.is_market_open,
        "cfg_telegram": config.DARVAX_SEND_TELEGRAM,
        "cfg_track": config.AUTO_TRACK_ENABLED,
    }
    sender = FakeSender()
    # scan_darvax's notify uses the real IST today, so build the hits off it
    # (the unit tests above inject `today` explicitly instead).
    real_today = market_hours.now_ist().date()
    hits = {
        "AAA": _hit("AAA", breakout_date=real_today.isoformat()),
        "BBB": _hit("BBB", breakout_date=(real_today - timedelta(days=1)).isoformat()),
    }
    try:
        darvax.evaluate_symbol_darvax = lambda sym, df, timeframe="daily": hits[sym]
        telegram_alerts.send_telegram_message = sender
        market_hours.is_market_open = lambda now=None: True
        config.DARVAX_SEND_TELEGRAM = True
        config.AUTO_TRACK_ENABLED = False

        class FakeClient:
            def get_daily_history(self, token, symbol, from_date, to_date):
                dates = pd.date_range(end=TODAY, periods=61, freq="D")
                return pd.DataFrame({
                    "date": dates, "open": 100.0, "high": 101.0,
                    "low": 99.0, "close": 100.0, "volume": 1000,
                })

        uni = pd.DataFrame({
            "tradingsymbol": ["AAA", "BBB"], "instrument_token": [1, 2],
        })
        payload = darvax.scan_darvax(FakeClient(), uni, universe_mode="nifty200")
    finally:
        darvax.evaluate_symbol_darvax = saved["evaluate"]
        telegram_alerts.send_telegram_message = saved["send"]
        market_hours.is_market_open = saved["is_open"]
        config.DARVAX_SEND_TELEGRAM = saved["cfg_telegram"]
        config.AUTO_TRACK_ENABLED = saved["cfg_track"]

    assert payload["num_results"] == 2                      # results preserved
    assert {r["symbol"] for r in payload["results"]} == {"AAA", "BBB"}
    assert payload["telegram_breakout_alerts_sent"] == 1    # only the fresh one
    assert len(sender.sent) == 1 and "<b>AAA</b>" in sender.sent[0]


def test_scheduled_scan_darvax_path():
    """scheduled_scan.py --only darvax: registered, pause-exempt, dry-run
    sends nothing, a real run alerts each fresh confirmed breakout."""
    _isolate_dedup()
    import sys
    import scheduled_scan

    assert "darvax" in scheduled_scan.SCANNERS
    assert scheduled_scan.SCANNERS["darvax"][2] is None     # alert-only, no summary

    saved = {
        "evaluate": darvax.evaluate_symbol_darvax,
        "send": telegram_alerts.send_telegram_message,
        "is_open": market_hours.is_market_open,
        "get_client": scheduled_scan.get_data_client,
        "build_uni": darvax.universe_mod.build_nifty_index_universe,
        "save": scheduled_scan.save_results,
        "argv": sys.argv,
        "cfg_telegram": config.DARVAX_SEND_TELEGRAM,
        "cfg_pause": config.TELEGRAM_PAUSE_OTHER_PAGES,
        "cfg_track": config.AUTO_TRACK_ENABLED,
    }
    sender = FakeSender()
    real_today = market_hours.now_ist().date()
    uni = pd.DataFrame({"tradingsymbol": ["AAA"], "instrument_token": [1]})

    class FakeClient:
        def get_daily_history(self, token, symbol, from_date, to_date):
            dates = pd.date_range(end=real_today, periods=61, freq="D")
            return pd.DataFrame({
                "date": dates, "open": 100.0, "high": 101.0,
                "low": 99.0, "close": 100.0, "volume": 1000,
            })

    try:
        darvax.evaluate_symbol_darvax = lambda sym, df, timeframe="daily": _hit(
            sym, breakout_date=real_today.isoformat())
        telegram_alerts.send_telegram_message = sender
        market_hours.is_market_open = lambda now=None: True
        darvax.universe_mod.build_nifty_index_universe = lambda client, mode: uni
        scheduled_scan.get_data_client = lambda source=None: (None, FakeClient(), "fake")
        scheduled_scan.save_results = lambda name, p: None
        config.DARVAX_SEND_TELEGRAM = True
        config.TELEGRAM_PAUSE_OTHER_PAGES = True   # darvax-only runs are exempt
        config.AUTO_TRACK_ENABLED = False

        sys.argv = ["scheduled_scan.py", "--only", "darvax", "--dry-run", "--force"]
        assert scheduled_scan.main() == 0
        assert sender.sent == []                                   # dry-run: nothing sent
        assert not alert_dedup.already_alerted(f"darvax:AAA|daily|{real_today.isoformat()}")

        sys.argv = ["scheduled_scan.py", "--only", "darvax", "--force"]
        assert scheduled_scan.main() == 0
        assert len(sender.sent) == 1 and "<b>AAA</b>" in sender.sent[0]   # real run: alerted
    finally:
        darvax.evaluate_symbol_darvax = saved["evaluate"]
        telegram_alerts.send_telegram_message = saved["send"]
        market_hours.is_market_open = saved["is_open"]
        scheduled_scan.get_data_client = saved["get_client"]
        darvax.universe_mod.build_nifty_index_universe = saved["build_uni"]
        scheduled_scan.save_results = saved["save"]
        sys.argv = saved["argv"]
        config.DARVAX_SEND_TELEGRAM = saved["cfg_telegram"]
        config.TELEGRAM_PAUSE_OTHER_PAGES = saved["cfg_pause"]
        config.AUTO_TRACK_ENABLED = saved["cfg_track"]


if __name__ == "__main__":
    test_multiple_fresh_breakouts_each_alert()
    test_stale_breakout_never_alerts()
    test_unconfirmed_statuses_never_alert()
    test_weak_close_or_volume_never_alerts()
    test_closed_market_and_config_off_never_alert()
    test_dedup_once_per_stock_per_day()
    test_failed_send_is_not_deduped_and_retries()
    test_dry_run_prints_but_sends_and_marks_nothing()
    test_weekly_freshness_uses_week_ending_friday()
    test_scan_darvax_alerts_directly_and_preserves_results()
    test_scheduled_scan_darvax_path()
    print("All DarvaX Telegram alert tests passed.")
