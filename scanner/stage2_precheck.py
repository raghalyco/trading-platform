"""Pre-entry checks for a Stage 2 candidate: position size (with charges),
next results date, bulk/block deals and insider (SEBI PIT) activity.
All data lookups are best-effort: any failure returns a note instead of raising."""
import csv, io, math, time
from datetime import datetime, timedelta

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
      "Accept-Language": "en-US,en;q=0.9"}


# ---------- position sizing ----------
def delivery_charges(buy_value, sell_value):
    """Approx. Zerodha equity-delivery round-trip charges (Rs)."""
    stt = 0.001 * (buy_value + sell_value)
    exch = 0.0000297 * (buy_value + sell_value)
    sebi = 0.000001 * (buy_value + sell_value)
    stamp = 0.00015 * buy_value
    gst = 0.18 * (exch + sebi)
    dp = 13.5 * 1.18
    return round(stt + exch + sebi + stamp + gst + dp, 2)


def position_size(capital, risk_pct, entry, sl):
    risk_per_share = entry - sl
    if not (capital and entry and sl) or risk_per_share <= 0:
        return {"note": "need entry above SL"}
    risk_amt = capital * risk_pct / 100.0
    qty = int(risk_amt // risk_per_share)
    qty = min(qty, int(capital // entry))
    if qty < 1:
        return {"qty": 0, "note": "capital/risk too small for 1 share"}
    cost = qty * entry
    ch = delivery_charges(cost, qty * sl)
    return {"qty": qty, "cost": round(cost, 2), "pct_of_capital": round(cost / capital * 100, 1),
            "risk_per_share": round(risk_per_share, 2), "max_loss": round(qty * risk_per_share + ch, 2),
            "charges_roundtrip": ch, "target_1to4": round(entry + 4 * risk_per_share, 2),
            "book_third_qty": qty // 3}


# ---------- results date ----------
def next_results(sym):
    try:
        import yfinance as yf
        t = yf.Ticker(f"{sym}.NS")
        now = datetime.now()
        try:
            ed = t.get_earnings_dates(limit=8)
            if ed is not None and len(ed):
                dates = sorted(i.to_pydatetime().replace(tzinfo=None) for i in ed.index)
                fut = [d for d in dates if d >= now - timedelta(days=1)]
                past = [d for d in dates if d < now - timedelta(days=1)]
                return {"next": fut[0].date().isoformat() if fut else None,
                        "last": past[-1].date().isoformat() if past else None,
                        "days_to_next": (fut[0].date() - now.date()).days if fut else None}
        except Exception:
            pass
        cal = t.calendar
        v = cal.get("Earnings Date") if isinstance(cal, dict) else None
        if v:
            d = v[0] if isinstance(v, (list, tuple)) else v
            return {"next": str(d), "days_to_next": (d - now.date()).days}
    except Exception as e:
        return {"note": f"unavailable ({type(e).__name__})"}
    return {"note": "no date found - check NSE announcements"}


# ---------- bulk / block deals (latest session files) ----------
_deal_cache = {"t": 0, "rows": []}


def _fetch_deals():
    import requests
    if time.time() - _deal_cache["t"] < 1800:
        return _deal_cache["rows"]
    rows = []
    for kind, url in (("BULK", "https://archives.nseindia.com/content/equities/bulk.csv"),
                      ("BLOCK", "https://archives.nseindia.com/content/equities/block.csv")):
        try:
            r = requests.get(url, headers=UA, timeout=15)
            r.raise_for_status()
            for row in csv.DictReader(io.StringIO(r.text)):
                row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
                row["kind"] = kind
                rows.append(row)
        except Exception:
            continue
    _deal_cache.update(t=time.time(), rows=rows)
    return rows


def deals(sym):
    try:
        rows = [r for r in _fetch_deals() if r.get("Symbol", "").upper() == sym.upper()]
        out = [{"kind": r["kind"], "date": r.get("Date"), "client": r.get("Client Name"),
                "side": r.get("Buy/Sell") or r.get("Buy/ Sell"), "qty": r.get("Quantity Traded"),
                "price": r.get("Trade Price / Wght. Avg. Price") or r.get("Trade Price")} for r in rows]
        return {"deals": out[:10], "note": None if out else "none in the latest bulk/block file"}
    except Exception as e:
        return {"deals": [], "note": f"unavailable ({type(e).__name__})"}


# ---------- insider trading (SEBI PIT via NSE) ----------
def insiders(sym, days=90):
    import requests
    try:
        s = requests.Session(); s.headers.update(UA)
        s.get("https://www.nseindia.com/", timeout=15)
        to = datetime.now(); fr = to - timedelta(days=days)
        url = ("https://www.nseindia.com/api/corporate-insider-trading?index=equities&symbol="
               f"{sym}&from_date={fr:%d-%m-%Y}&to_date={to:%d-%m-%Y}")
        r = s.get(url, headers={"Referer": "https://www.nseindia.com/companies-listing/corporate-filings-insider-trading"}, timeout=15)
        r.raise_for_status()
        data = r.json().get("data", [])
        buy = sell = 0.0; n = 0
        for d in data:
            try:
                val = float(d.get("secVal") or 0)
            except ValueError:
                val = 0.0
            kind = (d.get("tdpTransactionType") or "").lower()
            if "buy" in kind or "acquisition" in kind: buy += val
            elif "sell" in kind or "dispos" in kind: sell += val
            n += 1
        return {"window_days": days, "filings": n, "buy_value_cr": round(buy / 1e7, 2),
                "sell_value_cr": round(sell / 1e7, 2),
                "note": None if n else "no insider filings in window"}
    except Exception as e:
        return {"note": f"unavailable ({type(e).__name__})"}


def precheck(sym, entry, sl, capital, risk_pct):
    res = next_results(sym)
    flags = []
    if res.get("days_to_next") is not None and res["days_to_next"] <= 7:
        flags.append(f"Results in {res['days_to_next']} day(s) - gap risk")
    ins = insiders(sym)
    if ins.get("sell_value_cr", 0) > ins.get("buy_value_cr", 0) and ins.get("sell_value_cr", 0) > 1:
        flags.append("Net insider selling (90d)")
    dl = deals(sym)
    if dl.get("deals"):
        flags.append("Bulk/block deal in latest file")
    return {"symbol": sym, "size": position_size(capital, risk_pct, entry, sl),
            "results": res, "insiders": ins, "deals": dl, "flags": flags,
            "asof": datetime.now().isoformat(timespec="seconds")}
