"""Stage 2 / AVWAP / Martin Luk web app (Yahoo Finance or Kite data).
Run: python stage2_app.py  ->  http://127.0.0.1:5002
Data source: DATA_SOURCE_STAGE2 / DATA_SOURCE in scanner/.env, or add
?source=yahoo|kite to any /api/... URL."""
from pathlib import Path
from flask import Flask, jsonify, request, send_file
import stage2_scanner
from stage2_chart import bp as s2chart_bp, _source_arg, _fresh_arg

app = Flask(__name__)
app.register_blueprint(s2chart_bp)
_cache = {}


@app.route("/")
def index():
    return send_file(Path(__file__).resolve().parent / "stage2.html")


@app.route("/api/stage2")
def api_stage2():
    mode = (request.args.get("universe") or "nifty200").lower()
    if mode not in stage2_scanner.INDEX_URLS:
        return jsonify({"error": "bad universe"}), 400
    refresh = request.args.get("refresh") == "1" or _fresh_arg()
    src = _source_arg()
    key = (mode, src)
    if refresh or key not in _cache:
        try:
            _cache[key] = stage2_scanner.scan_stage2(mode, src, fresh_data=_fresh_arg())
        except Exception as e:
            return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify(_cache[key])


if __name__ == "__main__":
    import os
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5002)), debug=False)
