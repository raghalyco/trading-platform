"""
Sends alerts to a Telegram chat via a bot. Setup (one-time):
  1. Message @BotFather on Telegram, /newbot, follow prompts -> get a token.
  2. Message your new bot anything (so it's allowed to message you back).
  3. Get your chat_id: visit https://api.telegram.org/bot<TOKEN>/getUpdates
     after step 2, and read the "chat":{"id": ...} value from the response.
  4. Put both in .env as TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.
"""
import requests

import config
from charts import tradingview_chart_url, public_chart_url


def send_telegram_message(text: str, bypass_pause: bool = False) -> bool:
    """bypass_pause=True is only for the Breakout Radar alert and test
    messages; every other caller is held back while
    config.TELEGRAM_PAUSE_OTHER_PAGES is on."""
    if config.TELEGRAM_PAUSE_OTHER_PAGES and not bypass_pause:
        print("[telegram] paused (config.TELEGRAM_PAUSE_OTHER_PAGES) — alert not sent.")
        return False
    if not (config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID):
        print("[telegram] TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set in .env — skipping alert. "
              "See telegram_alerts.py docstring for setup steps.")
        return False

    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        resp = requests.post(url, json={
            "chat_id": config.TELEGRAM_CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
        }, timeout=10)
        if resp.status_code != 200:
            print(f"[telegram] send failed ({resp.status_code}): {resp.text}")
            return False
        return True
    except Exception as e:
        print(f"[telegram] send failed: {e}")
        return False


def format_smart_money_alert(sig: dict) -> str:
    """Telegram payload for the Smart Money pipeline (BUY/SELL with levels)."""
    side = sig.get("signal", "?")
    emoji = "🟢" if side == "BUY" else "🔴"
    sector = sig.get("sector") or "—"
    conf = sig.get("confidence")
    conf_line = f"Confidence: {conf:.0f}%\n" if conf is not None else ""
    chart_url = public_chart_url(
        sig.get("tv_chart_url")
        or tradingview_chart_url(sig["symbol"])
    )
    rr = sig.get("risk_reward")
    rr_line = f"R:R: {rr:.2f}\n" if rr is not None else ""
    pattern = sig.get("pattern") or sig.get("support_type")
    pattern_line = f"Pattern: {pattern}\n" if pattern else ""

    return (
        f"{emoji} <b>{sig['symbol']}</b> — Smart Money <b>{side}</b>\n"
        f"Sector: {sector}\n"
        f"{pattern_line}"
        f"Entry: ₹{sig['entry_price']:.2f}\n"
        f"Stop-loss: ₹{sig['stop_loss']:.2f}\n"
        f"Target: ₹{sig['target']:.2f}\n"
        f"{rr_line}"
        f"{conf_line}"
        f"Time: {sig.get('timestamp', '')}\n"
        f"Chart: {chart_url}\n"
        f"<i>Alert only — no auto-order. Manage the trade yourself.</i>"
    )


def format_darvax_breakout_alert(hit: dict, universe_label: str = "", timeframe: str = "daily") -> str:
    """Telegram payload for a confirmed DarvaX breakout (status BREAKOUT on
    the latest bar). Moved here from app.py's old _darvax_breakout_alerts so
    darvax.py can dispatch it directly, whichever path ran the scan.
    The caller (darvax.notify_confirmed_breakouts) guarantees the hit is
    fresh and confirmed; this stays a pure formatter."""
    import html
    symbol = html.escape(str(hit.get("symbol", "?")))
    tf = html.escape(str(timeframe or hit.get("timeframe") or "daily"))
    label = html.escape(str(universe_label or ""))
    risk = None
    try:
        risk = ((float(hit["current_close"]) - float(hit["box_bottom"]))
                / float(hit["current_close"]) * 100)
    except (TypeError, ValueError, KeyError, ZeroDivisionError):
        pass
    risk_txt = f" ({risk:.1f}% risk)" if risk is not None else ""
    lines = [
        f"📦 <b>{symbol}</b> broke out of its Darvas box ({tf})",
        f"Close ₹{hit.get('current_close')} above box top ₹{hit.get('box_top')}",
        f"Volume {hit.get('volume_ratio')}× its average · box {hit.get('box_height_pct')}% tall, {hit.get('box_formed_bars')} bars",
        f"Stop (box bottom): ₹{hit.get('box_bottom')}{risk_txt}",
        f"Score {hit.get('quality')} · {label}",
        "<i>Alert only, not advice. Manage the trade yourself.</i>",
    ]
    return "\n".join(lines)


def format_episodic_pivot_alert(hit: dict) -> str:
    """Telegram payload for a fresh Episodic Pivot (delayed EP) trigger —
    a neglected stock's day-0 reaction candle followed by a tight-range
    pullback candle whose high just broke out."""
    symbol = hit["symbol"]
    day0_date = hit.get("day0_date")
    day0_move = hit.get("day0_move_pct")
    rvol = hit.get("day0_rvol_pct")
    pivot_date = hit.get("pivot_date")
    entry = hit.get("entry_price")
    stop = hit.get("stop_loss")
    stop_pct = hit.get("stop_pct")
    target = hit.get("target")
    target_1_3 = hit.get("target_1_3")
    trail_ema = hit.get("trail_ema_period")
    rr = hit.get("risk_reward")
    score = hit.get("score")
    chart_url = public_chart_url(hit.get("tv_chart_url") or symbol)
    kell_stacked = hit.get("kell_trend_stacked")
    is_blowoff = hit.get("is_blowoff")
    is_add_on = hit.get("is_add_on")

    badges = []
    if kell_stacked:
        badges.append("📈 Trend-stacked (10>20 EMA>50 SMA)")
    if is_add_on:
        badges.append("➕ ADD-on (later breakout, same day-0)")
    if is_blowoff:
        badges.append("⚠️ Extended/blow-off risk")

    lines = [f"🚀 <b>{symbol}</b> — Episodic Pivot TRIGGERED"]
    if day0_date is not None:
        lines.append(f"Day-0 reaction: {day0_date}" + (f" (+{day0_move:.1f}%)" if day0_move is not None else ""))
    if rvol is not None:
        lines.append(f"Volume shock: {rvol:.0f}% of 50D avg")
    if pivot_date is not None:
        lines.append(f"Pullback candle: {pivot_date}")
    if entry is not None:
        lines.append(f"Entry (GTT above): ₹{entry:.2f}")
    if stop is not None:
        stop_txt = f"Stop-loss: ₹{stop:.2f}"
        if stop_pct is not None:
            stop_txt += f" ({stop_pct:.1f}%)"
        lines.append(stop_txt)
    if target is not None:
        lines.append(f"Target: ₹{target:.2f}")
    if rr is not None:
        lines.append(f"R:R: {rr:.2f}")
    if target_1_3 is not None:
        lines.append(f"Ankur's 1:3 (book ~50%): ₹{target_1_3:.2f} — trail rest below {trail_ema or 20} EMA")
    if score is not None:
        lines.append(f"Score: {score:.0f}")
    for b in badges:
        lines.append(b)
    lines.append(f"Chart: {chart_url}")
    lines.append("<i>Delayed EP — do not chase if it's already gapped up big. Alert only, manage the trade yourself.</i>")
    return "\n".join(lines)


def format_wsb_alert(sig: dict) -> str:
    """Telegram payload for a confirmed Wick Sequence Breakout (WSB) —
    either direction. Sent only for config.WSB_ALERT_UNIVERSE (Nifty 50
    by default), independent of whichever universe the dashboard tab is
    currently showing."""
    symbol = sig["symbol"]
    direction = sig.get("direction", "?")
    emoji = "🟢" if direction == "BUY" else "🔴"
    chart_url = public_chart_url(sig.get("chart_url") or tradingview_chart_url(symbol))
    trend = sig.get("trend_aligned")
    trend_line = (
        "Trend: aligned ✅\n" if trend is True
        else "Trend: counter-trend ⚠️\n" if trend is False
        else ""
    )
    mixed_line = "Mixed formation (no clear dominant side)\n" if sig.get("mixed_formation") else ""

    return (
        f"{emoji} <b>{symbol}</b> — Wick Sequence Breakout <b>{direction}</b>\n"
        f"Box: ₹{sig['box_bottom']:.2f} – ₹{sig['box_top']:.2f} ({sig.get('box_height_pct')}%)\n"
        f"{mixed_line}"
        f"Entry: ₹{sig['entry_price']:.2f}\n"
        f"Stop-loss: ₹{sig['stop_loss']:.2f}\n"
        f"TP1/TP2/TP3: ₹{sig['target1']:.2f} / ₹{sig['target2']:.2f} / ₹{sig['target3']:.2f}\n"
        f"Bull volume: {sig.get('bull_volume_pct')}% · Bear volume: {sig.get('bear_volume_pct')}%\n"
        f"{trend_line}"
        f"Time: {sig.get('breakout_date', '')}\n"
        f"Chart: {chart_url}\n"
        f"<i>Alert only — no auto-order. Manage the trade yourself.</i>"
    )


def format_breakout_radar_alert(r: dict, sig: dict, kind: str = "setup") -> str:
    """Telegram payload for a Breakout Radar GBB VWAP/EMA alert. `sig` is one
    entry of r["gbb_signals"] (kind="setup"), or None for kind="strong"
    (a newly Strong intraday score)."""
    import html
    bull = (sig["dir"] == "long") if sig else (r.get("im_direction") == "bullish")
    emoji, side = ("🟢", "LONG") if bull else ("🔴", "SHORT")
    names = {"VWAP": "VWAP reclaim", "EMA": "EMA pullback", "B&R": "Break & retest",
             "SWEEP": "Liquidity sweep", "DIV": "RSI divergence", "ORB": "Opening range break"}
    title = names.get(sig["setup"], sig["setup"]) if sig else "Strong VWAP + EMA momentum"
    lines = [f"{emoji} <b>{html.escape(r['symbol'])}</b> — Breakout Radar {side}: {title}"]
    if r.get("sector"):
        lines.append(f"Sector: {html.escape(str(r['sector']))}")
    if sig:
        lines.append(f"Signal bar: {sig['time']} · entry ₹{sig['entry']:.2f}")
        lines.append(f"Stop (1.2 ATR): ₹{sig['stop']:.2f}")
        lines.append(f"TP1/TP2/TP3 (1R/2R/3R): ₹{sig['t1']:.2f} / ₹{sig['t2']:.2f} / ₹{sig['t3']:.2f}")
    elif r.get("gbb_trade"):
        g = r["gbb_trade"]
        lines.append(f"Price: ₹{r['close']:.2f} · GBB {g['setup']} trade {g['dir']} since {g['time']}: "
                     f"entry ₹{g['entry']:.2f} · stop ₹{g['stop']:.2f} · "
                     f"TP ₹{g['t1']:.2f}/{g['t2']:.2f}/{g['t3']:.2f}")
    score = r.get("im_score")
    if score is not None:
        lines.append(f"Intraday score: {score:+d} ({r.get('im_direction')}{', strong' if r.get('im_strong') else ''})")
    vw = r.get("vwap_dist_pct")
    if vw is not None:
        lines.append(f"VWAP ₹{r.get('vwap')} ({vw:+.2f}%, price {r.get('vwap_side')}) · "
                     f"EMA 9/21/50: {r.get('ema9')} / {r.get('ema21')} / {r.get('ema50')}")
    if r.get("ema_cross") and r.get("ema_cross_bars_ago") is not None and r["ema_cross_bars_ago"] <= 12:
        lines.append(f"EMA 9/21 cross: {r['ema_cross']} at {r.get('ema_cross_time')}")
    vol = []
    if r.get("im_vol_ratio") is not None:
        vol.append(f"last bar {r['im_vol_ratio']}x SMA20")
    if r.get("rvol") is not None:
        vol.append(f"RVOL {r['rvol']}x")
    if vol:
        lines.append("Volume: " + " · ".join(vol))
    if r.get("vwap_extended"):
        lines.append("⚠️ Price is over 3 ATR from VWAP (extended)")
    opt = r.get("option_suggestion")
    if opt:
        lines.append(f"Option: {html.escape(opt.get('contract') or opt.get('tradingsymbol', ''))} "
                     f"({opt.get('strike')} {opt.get('type')}"
                     f"{', LTP ' + str(opt['ltp']) if opt.get('ltp') is not None else ''})")
    lines.append("<i>Alert only — no auto-order. Manage the trade yourself.</i>")
    return "\n".join(lines)


if __name__ == "__main__":
    ok = send_telegram_message("✅ Test message from kite_scanner_bot — Telegram alerts are wired up correctly.",
                               bypass_pause=True)
    print("Sent OK" if ok else "Failed — check TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID in .env")
