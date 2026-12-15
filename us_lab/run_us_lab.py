"""US model lab: the same walk-forward model contest as SMI India, on US stocks.

Read-only research run on the free public runner. It does not touch the private US SMI repo or its
dashboard. Universe = NASDAQ Trader symbol directories (common stocks, no ETFs/test issues/warrants),
same liquidity rules as US SMI ($3 price, $2M median dollar volume, 150 bars). Features = the US v1
signal set (the India copy of the same code); "hgb_raw" reproduces the US production v1 design.
Sector RS uses the market median (no free point-in-time sector map), which is the only difference.
Output: aggregate scores only (no prices), pushed to the us-lab-status branch.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from india import ml, model_lab, signals  # noqa: E402
from india.history import FLOW  # noqa: E402
from india.prices import _download, _drop_thin_last_bars, _repair_gaps, to_panels  # noqa: E402

YEARS = int(os.environ.get("US_YEARS", "8"))
T0 = time.time()


def log(*a):
    print(f"[{time.time() - T0:7.0f}s]", *a, flush=True)


def universe() -> list[str]:
    out = []
    for url, sym_col in (("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt", "Symbol"),
                         ("https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt", "ACT Symbol")):
        txt = requests.get(url, timeout=60).text
        df = pd.read_csv(io.StringIO(txt), sep="|", dtype=str, keep_default_na=False)   # "NA" is a real ticker
        df = df[~df[sym_col].astype(str).str.startswith("File Creation")]
        df = df[(df["ETF"] == "N") & (df["Test Issue"] == "N")]
        bad = df["Security Name"].astype(str).str.contains(
            r"Warrant|\bUnits?\b|\bRights?\b|Preferred|Depositary Shares? Representing|Notes due|Debentures|%", case=False, regex=True)
        df = df[~bad]
        syms = df[sym_col].astype(str)
        syms = syms[~syms.str.contains(r"[\$\^=]")]
        out += syms.str.replace(".", "-", regex=False).tolist()
    return sorted(set(out))


def prepare():
    tick = universe()
    log("universe", len(tick))
    long = _download(tick, f"{YEARS}y", chunk=150, pause=1.0)
    long, rep = _repair_gaps(long, tick, f"{YEARS}y")
    long, thin = _drop_thin_last_bars(long)
    # drop a still-forming US session (before 16:30 New York time)
    ny = pd.Timestamp.now(tz="America/New_York")
    if ny.hour * 60 + ny.minute < 16 * 60 + 30:
        long = long[long["date"] < pd.Timestamp(ny.date())]
    log("prices", long["ticker"].nunique(), "tickers; repair", rep, "thin", thin)
    bench = _download(["SPY", "^VIX"], f"{YEARS}y", chunk=2, pause=1.0)
    bc = bench.pivot_table(index="date", columns="ticker", values="Close")
    P = to_panels(long)
    idx = P["C"].index.intersection(bc.index)
    P = {k: v.reindex(idx) for k, v in P.items()}
    spy, vix = bc["SPY"].reindex(idx), (bc["^VIX"].reindex(idx) if "^VIX" in bc else None)
    C, V = P["C"], P["V"]
    dv50 = (C * V).rolling(50, min_periods=30).median()
    bars = C.notna().sum()
    keep = C.columns[(C.iloc[-1] >= 3) & (dv50.iloc[-1] >= 2e6) & (bars >= 150)]
    P = {k: v[keep].astype("float32") for k, v in P.items()}
    C, V = P["C"], P["V"]
    valid = (C >= 3) & ((C * V).rolling(50, min_periods=30).median() >= 2e6)
    log("liquid", len(keep), "of", len(bars), "| days", len(idx), idx[0].date(), "->", idx[-1].date())
    r63 = C / C.shift(63) - 1
    sec = pd.DataFrame(np.repeat(r63.median(axis=1).values[:, None], C.shape[1], axis=1), index=idx, columns=C.columns, dtype="float32")
    S = signals.compute(P, spy, sec)
    log("signals done")
    F = ml.build_features(P, S, spy, vix, None)
    for k in FLOW:          # India-only features: not available for the US
        F.pop(k, None)
    LAB = ml.build_labels(P, valid)
    log("features + labels done")
    info = {"listed_common": len(tick), "with_prices": int(len(bars)), "liquid_now": int(len(keep)),
            "days": int(len(idx)), "start": str(idx[0].date()), "end": str(idx[-1].date())}
    return P, S, spy, vix, valid, F, LAB, info


def main():
    P, S, spy, vix, valid, F, LAB, info = prepare()
    C = P["C"]
    names = [n for n in model_lab.available() if model_lab.CANDIDATES[n][0] != "xsf"]
    res = model_lab.run_lab(F, LAB, valid, C, ml.FEATS + ml.EXTRA, [], n_folds=int(os.environ.get("US_FOLDS", "5")),
                            sample_every=int(os.environ.get("US_SAMPLE", "12")), time_budget=float(os.environ.get("US_BUDGET", "12600")),
                            names=names)
    res["universe"] = info
    res["note"] = "hgb_raw = US production v1 design (HistGradientBoosting, raw features). Sector RS = market median."
    res["generated_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    json.dump(res, open("us_lab.json", "w"), indent=1, default=str)
    log("lab done", res.get("status"), (res.get("choice") or {}).get("model"))


if __name__ == "__main__":
    main()
