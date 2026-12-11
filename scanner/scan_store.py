"""
Scan results that survive a restart (2026-12-10).

Each pattern scanner (Darvas, Episodic Pivot, WSB, Stock for day, Breakout
Radar, Stage 2, Luk, AVWAP...) keeps its last result in an in-memory dict.
The app is stopped every afternoon and started every morning, so those dicts
used to start empty and the first visit to a pattern had to wait for a full
scan. PersistentCache is a drop-in dict that also writes every entry to
cache/scan_results/<name>/ and reads them back on start, so a pattern page
lists its stocks straight away from the last scan (as swingedge.info does
from its database) while a background refresh brings it up to date.
"""
import datetime as _dt
import json
import math
import os
import re
import threading
from pathlib import Path

STORE_DIR = Path(os.getenv("SCAN_STORE_DIR") or Path(__file__).resolve().parent / "cache" / "scan_results")
_lock = threading.Lock()


def _default(o):
    if isinstance(o, (_dt.date, _dt.datetime)):
        return o.isoformat()
    if hasattr(o, "item"):            # numpy scalars
        try:
            return o.item()
        except Exception:
            pass
    if hasattr(o, "tolist"):          # numpy arrays
        return o.tolist()
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)


def _fname(key) -> str:
    parts = key if isinstance(key, tuple) else (key,)
    raw = "__".join("none" if p is None else str(p) for p in parts)
    return re.sub(r"[^A-Za-z0-9_.-]", "_", raw) or "default"


class PersistentCache(dict):
    """dict whose items are also saved as JSON files and reloaded on start."""

    def __init__(self, name: str, load: bool = True):
        super().__init__()
        self.name = name
        self.dir = STORE_DIR / name
        if load:
            self._load()

    def _load(self):
        if not self.dir.is_dir():
            return
        for f in self.dir.glob("*.json"):
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
                key = doc["key"]
                key = tuple(key) if isinstance(key, list) else key
                dict.__setitem__(self, key, doc["value"])
            except Exception as e:
                print(f"[scan_store] could not read {f}: {e}", flush=True)

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self._save(key, value)

    def _save(self, key, value):
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            doc = {"key": list(key) if isinstance(key, tuple) else key, "value": value}
            body = json.dumps(doc, default=_default, allow_nan=True)
            path = self.dir / (_fname(key) + ".json")
            tmp = path.with_suffix(".tmp")
            with _lock:
                tmp.write_text(body, encoding="utf-8")
                os.replace(tmp, path)
        except Exception as e:
            print(f"[scan_store] could not save {self.name}/{key}: {e}", flush=True)


def generated_at(entry) -> "_dt.datetime | None":
    """generated_at of a cache entry ({generated_at, payload} or a bare payload)."""
    if not isinstance(entry, dict):
        return None
    ts = entry.get("generated_at") or (entry.get("payload") or {}).get("generated_at")
    if not ts:
        return None
    try:
        return _dt.datetime.fromisoformat(str(ts))
    except ValueError:
        return None


def age_minutes(entry) -> float:
    ts = generated_at(entry)
    if ts is None:
        return math.inf
    now = _dt.datetime.now(ts.tzinfo) if ts.tzinfo else _dt.datetime.now()
    return (now - ts).total_seconds() / 60.0
