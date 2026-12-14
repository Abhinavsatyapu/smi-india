"""Publish gate: refuse to replace good data with a broken scan (the previous data keeps being served)."""
from __future__ import annotations

import json
import sys
from pathlib import Path


def check(new: Path, prev: Path | None) -> list[str]:
    errs = []
    try:
        meta = json.load(open(new / "meta.json"))
        scan = json.load(open(new / "scan.json"))
    except Exception as e:  # noqa: BLE001
        return [f"unreadable output: {e}"]
    rows = scan.get("rows", [])
    min_rows = int(sys.argv[3]) if len(sys.argv) > 3 else 300
    if len(rows) < min_rows:
        errs.append(f"only {len(rows)} stocks in scan (< {min_rows})")
    if rows:
        cols = scan["cols"]
        px = [r[cols.index("px")] for r in rows]
        if sum(1 for x in px if x is None) > 0.05 * len(px):
            errs.append("too many missing prices")
    if not (new / "watch.json").exists():
        errs.append("watch.json missing (live monitor input)")
    if prev and (prev / "meta.json").exists():
        try:
            pm = json.load(open(prev / "meta.json"))
            if meta["asof_bar"] < pm["asof_bar"]:
                errs.append(f"as-of date went backwards {pm['asof_bar']} -> {meta['asof_bar']}")
            pr = len(json.load(open(prev / "scan.json"))["rows"])
            if pr and len(rows) < 0.6 * pr:
                errs.append(f"stock count dropped {pr} -> {len(rows)}")
        except Exception:  # noqa: BLE001
            pass
    return errs


def main(argv) -> int:
    new = Path(argv[1])
    prev = Path(argv[2]) if len(argv) > 2 and argv[2] and Path(argv[2]).exists() else None
    errs = check(new, prev)
    for e in errs:
        print("VALIDATION:", e)
    print("validation", "FAILED" if errs else "ok")
    return 1 if errs else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
