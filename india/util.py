"""Shared helpers (India edition): HTTP with retries, logging, run log, IST time utilities."""
from __future__ import annotations

import json
import logging
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import requests

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parent.parent
OUT = Path(os.environ.get("SMI_OUT", ROOT / "web" / "data"))
CACHE = Path(os.environ.get("SMI_CACHE", ROOT / "datacache"))
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

log = logging.getLogger("smi-india")


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class RunLog:
    """Collects step status so the dashboard can show what worked and what didn't."""

    def __init__(self) -> None:
        self.started = datetime.now(timezone.utc)
        self.steps: list[dict] = []

    def step(self, name: str, status: str, detail: str = "", **extra) -> None:
        entry = {"step": name, "status": status, "detail": detail,
                 "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        entry.update(extra)
        self.steps.append(entry)
        lvl = logging.WARNING if status in ("failed", "partial") else logging.INFO
        log.log(lvl, "[%s] %s %s", status.upper(), name, detail)

    def to_dict(self) -> dict:
        return {"started": self.started.isoformat(timespec="seconds"),
                "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"), "steps": self.steps}


def http_get(url: str, *, headers: dict | None = None, timeout: float = 30, retries: int = 4,
             backoff: float = 1.5, session: requests.Session | None = None) -> requests.Response | None:
    s = session or requests
    h = {"User-Agent": BROWSER_UA}
    if headers:
        h.update(headers)
    for attempt in range(retries):
        try:
            r = s.get(url, headers=h, timeout=timeout)
            if r.status_code in (200, 404):
                return r
            if r.status_code in (401, 403, 429, 500, 502, 503, 504):
                time.sleep(backoff ** (attempt + 1))
                continue
            return r
        except requests.RequestException as e:
            log.debug("http error %s %s", url, e)
            time.sleep(backoff ** (attempt + 1))
    return None


def clean(obj):
    """JSON-safe: NaN/inf -> None, numpy -> python, rounded floats."""
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        if math.isnan(f) or math.isinf(f):
            return None
        return round(f, 4) if abs(f) < 1e6 else round(f, 1)
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return clean(obj.tolist())
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    return obj


def write_json(path: Path, obj, compact: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        if compact:
            json.dump(clean(obj), f, separators=(",", ":"), allow_nan=False)
        else:
            json.dump(clean(obj), f, indent=1, allow_nan=False)


def now_ist() -> datetime:
    return datetime.now(IST)


def num(x, default=None):
    try:
        f = float(x)
        if math.isnan(f) or math.isinf(f):
            return default
        return f
    except (TypeError, ValueError):
        return default
