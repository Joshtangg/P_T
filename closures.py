"""Construction notices: paths that are closed ("closed") or narrow / partly blocked ("slow").
Saved in closures.json so they survive a server restart. Managed by the admin on the /admin map.
An optional end date ("until") reopens the path automatically after that day."""
import json
import os
import threading
from datetime import date, datetime

FILE = "closures.json"
STATUSES = ("closed", "slow")
_lock = threading.Lock()


def _read():
    try:
        with open(FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _write(data):
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, FILE)          # never leaves a half-written file


def active():
    """{edge_id: {"status", "reason", "until", "since"}} for notices that have not expired."""
    today = date.today().isoformat()
    with _lock:
        return {e: c for e, c in _read().items() if not c.get("until") or c["until"] >= today}


def set_closure(edge_id, status, reason="", until=""):
    if status not in STATUSES:
        raise ValueError("status must be 'closed' or 'slow'")
    until = (until or "").strip()
    if until:
        datetime.strptime(until, "%Y-%m-%d")          # raises ValueError if the date is wrong
    with _lock:
        data = _read()
        data[edge_id] = {"status": status, "reason": (reason or "").strip()[:120], "until": until,
                         "since": datetime.now().isoformat(timespec="seconds")}
        _write(data)


def remove(edge_id):
    with _lock:
        data = _read()
        found = data.pop(edge_id, None) is not None
        if found:
            _write(data)
        return found