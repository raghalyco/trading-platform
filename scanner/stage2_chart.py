"""Local chart page for Stage 2 results (Yahoo or Kite data + LuxAlgo Vela charts).
Register with:  from stage2_chart import bp; app.register_blueprint(bp)
Routes: /s2chart/<SYMBOL>  (page)   /api/s2chart/<SYMBOL>  (data)"""
import pandas as pd
from flask import Blueprint, jsonify, request, Response

bp = Blueprint("s2chart", __name__)


def _source_arg():
    """?source=kite|yahoo|auto on any of these URLs; None = use scanner/.env."""
    s = (request.args.get("source") or "").strip().lower()
    return s if s in ("auto", "kite", "yahoo") else None

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__SYM__ chart</title>
<script src="https://cdn.jsdelivr.net/npm/@luxalgo/vela@0.11.0/dist/vela.global.min.js"></script>
<script src="/static/velakit.js"></script>
<style>body{margin:0;font:14px system-ui,Segoe UI,sans-serif;background:#0f1218;color:#e6e9ef}
header{padding:10px 16px;display:flex;gap:16px;align-items:center;flex-wrap:wrap}a{color:#6aa8ff}
#c{height:calc(100vh - 56px)}.k{font-size:12px;color:#8a93a3}</style></head><body>
<header><b style="font-size:18px">__SYM__</b><span class="k" id="info">loading…</span>
<span class="k"><span style="color:#2a6fdb">&#9632;</span> 10 EMA &nbsp;<span style="color:#e08a00">&#9632;</span> 20 EMA &nbsp;<span style="color:#b36bff">&#9632;</span> AVWAP (<span id="anc">anchor</span>) &nbsp;
<a href="https://chartink.com/stocks/__SYM__.html" target="_blank">Chartink</a> ·
<a href="https://www.screener.in/company/__SYM__/" target="_blank">Screener</a></span></header>
<div id="c"></div>
<script>
const q=new URLSearchParams(location.search);
fetch('/api/s2chart/__SYM__'+(q.get('anchor')?'?anchor='+q.get('anchor'):'')).then(r=>r.json()).then(async d=>{
 if(d.error){document.getElementById('info').textContent=d.error;return;}
 let k;
 try{
   k=await VelaKit.create(document.getElementById('c'),{candles:d.candles,volume:d.volume,timeframe:'1D',
     theme:{background:'#0f1218',textColor:'#c8ceda',gridColor:'#1b212c',borderColor:'#333'},upColor:'#1a9e6e',downColor:'#d9453d'});
 }catch(e){document.getElementById('info').textContent=e.message||String(e);return;}
 k.line(d.ema10,{color:'#2a6fdb',lineWidth:2});
 k.line(d.ema20,{color:'#e08a00',lineWidth:2});
 if(d.avwap&&d.avwap.length){
   k.line(d.avwap,{color:'#b36bff',lineWidth:2});
   k.markers([{time:d.anchor,position:'aboveBar',color:'#b36bff',shape:'arrowDown',text:'AVWAP anchor'}]);
   document.getElementById('anc').textContent='anchored '+d.anchor;
 }
 [['entry','#1a9e6e','Entry'],['sl','#d9453d','SL'],['target','#8e5de0','1:4 Target']].forEach(([key,c,t])=>{
   const v=parseFloat(q.get(key)); if(v) k.priceLine(v,{color:c,dashed:true,title:t});});
 const l=d.candles[d.candles.length-1];
 document.getElementById('info').textContent='Daily · Yahoo Finance · last '+l.time+' close '+l.close;
 k.fit();
});
</script></body></html>"""


@bp.route("/s2chart/<symbol>")
def s2chart_page(symbol):
    sym = "".join(c for c in symbol.upper() if c.isalnum() or c in "-&_")
    return Response(PAGE.replace("__SYM__", sym), mimetype="text/html")


@bp.route("/api/s2chart/<symbol>")
def s2chart_data(symbol):
    import stage2_scanner
    sym = "".join(c for c in symbol.upper() if c.isalnum() or c in "-&_")
    try:
        d, used = stage2_scanner.fetch_symbol_daily(sym, period="1y", scanner="stage2",
                                                    source=_source_arg())
        if d.empty:
            return jsonify({"error": f"no {used} data for {sym}"})
        d = d.copy()
        d.index = pd.to_datetime(d.index).tz_localize(None)
        d["e10"] = d["close"].ewm(span=10, adjust=False).mean()
        d["e20"] = d["close"].ewm(span=20, adjust=False).mean()
        t = [i.strftime("%Y-%m-%d") for i in d.index]
        r = lambda x: round(float(x), 2)
        # anchored VWAP: from ?anchor=YYYY-MM-DD, else the swing high of the last ~45 sessions
        n = len(d)
        pos = None
        a = request.args.get("anchor")
        if a and a in t:
            pos = t.index(a)
        elif n > 60:
            w = d["high"].iloc[max(0, n - 50): n - 3]
            pos = t.index(w.idxmax().strftime("%Y-%m-%d"))
        avwap = []
        if pos is not None:
            tp = (d["high"] + d["low"] + d["close"]) / 3.0
            sub = d.iloc[pos:]
            av = (tp.iloc[pos:] * sub["volume"]).cumsum() / sub["volume"].cumsum()
            avwap = [{"time": x, "value": r(v)} for x, v in zip(t[pos:], av)]
        return jsonify({
            "avwap": avwap, "anchor": t[pos] if pos is not None else None,
            "candles": [{"time": a, "open": r(o), "high": r(h), "low": r(l), "close": r(c)}
                        for a, o, h, l, c in zip(t, d.open, d.high, d.low, d.close)],
            "ema10": [{"time": a, "value": r(v)} for a, v in zip(t, d.e10)],
            "ema20": [{"time": a, "value": r(v)} for a, v in zip(t, d.e20)],
            "volume": [{"time": a, "value": int(v)} for a, v in zip(t, d.volume)],
        })
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"})


@bp.route("/api/s2precheck/<symbol>")
def s2precheck(symbol):
    import stage2_precheck
    sym = "".join(c for c in symbol.upper() if c.isalnum() or c in "-&_")
    try:
        f = lambda k, d=0.0: float(request.args.get(k) or d)
        return jsonify(stage2_precheck.precheck(sym, f("entry"), f("sl"), f("capital", 500000), f("risk", 1)))
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


_avwap_cache = {}


@bp.route("/avwap")
def avwap_page():
    from pathlib import Path
    return Response((Path(__file__).resolve().parent / "avwap.html").read_text(encoding="utf-8"), mimetype="text/html")


@bp.route("/api/avwap")
def api_avwap():
    import avwap_scanner
    mode = (request.args.get("universe") or "nifty200").lower()
    if mode not in avwap_scanner.s2.INDEX_URLS:
        return jsonify({"error": "bad universe"}), 400
    src = _source_arg()
    key = (mode, src)
    if request.args.get("refresh") == "1" or key not in _avwap_cache:
        try:
            _avwap_cache[key] = avwap_scanner.scan(mode, src)
        except Exception as e:
            return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify(_avwap_cache[key])


_luk_cache = {}


@bp.route("/luk")
def luk_page():
    from pathlib import Path
    return Response((Path(__file__).resolve().parent / "luk.html").read_text(encoding="utf-8"), mimetype="text/html")


@bp.route("/api/luk")
def api_luk():
    import luk_scanner
    mode = (request.args.get("universe") or "nifty500").lower()
    if mode not in luk_scanner.s2.INDEX_URLS:
        return jsonify({"error": "bad universe"}), 400
    src = _source_arg()
    key = (mode, src)
    if request.args.get("refresh") == "1" or key not in _luk_cache:
        try:
            _luk_cache[key] = luk_scanner.scan(mode, src)
        except Exception as e:
            return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify(_luk_cache[key])
