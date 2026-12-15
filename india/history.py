"""Point-in-time history of India-only flow data, for the ML model.

Backfills (once, then incrementally) the same NSE daily archive files the scanner already reads:
- sec_bhavdata_full   -> delivery % / delivery quantity per stock (all years)
- F&O UDiFF bhavcopy  -> futures open interest per stock (UDiFF format exists from 2024-07-08;
                         earlier days are left empty - tree models handle the gap)
- fao_participant_oi  -> FII / client index-futures positioning (market-wide)

Every daily file is cached as parquet in datacache/nse (shared with nse.py), and days with no file
(holidays) get a marker so they are not requested again. A time budget per run keeps CI short; the
backfill walks newest -> oldest so the most recent training data is always complete first.

Features for day t use only files dated <= t (published the same evening, before the 20:00 IST scan).
"""
from __future__ import annotations

import time

import numpy as np
import pandas as pd

from . import nse
from .util import log, now_ist

UDIFF_START = pd.Timestamp("2024-07-08")
FLOW = ["dp", "dp_rel60", "dp5_rel60", "dq_rel60", "dist_deliv10", "acc_deliv10", "dp_down_minus_up20",
        "fo_oi_chg5", "fo_oi_chg20", "fo_short_build5", "fo_long_unwind5", "fo_pcr",
        "fii_idx_long", "fii_idx_long_chg5", "client_idx_long"]
FLOW_MARKET = ["fii_idx_long", "fii_idx_long_chg5", "client_idx_long"]

KINDS = {
    "deliv": (lambda s, d: s.file(f"{nse.ARCH}/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv"), nse.parse_delivery, None),
    "poi": (lambda s, d: s.file(f"{nse.ARCH}/content/nsccl/fao_participant_oi_{d:%d%m%Y}.csv"), nse.parse_participant, None),
    "fo": (lambda s, d: s.file(f"{nse.ARCH}/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"), nse.parse_fo, UDIFF_START),
}


def _paths(kind, day):
    return nse.NSE_DIR / f"{kind}_{day:%Y%m%d}.parquet", nse.NSE_DIR / f"{kind}_{day:%Y%m%d}.none"


def backfill(sess, dates: pd.DatetimeIndex, budget_s: float = 1500.0) -> dict:
    """Fetch missing daily files for the given trading dates (newest first) within a time budget."""
    nse.NSE_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    today = pd.Timestamp(now_ist().date())
    st = {}
    days = sorted(set(pd.DatetimeIndex(dates).normalize()), reverse=True)
    todo = []
    for kind, (_, _, start) in KINDS.items():
        n_have = 0
        for d in days:
            if start is not None and d < start:
                continue
            p, nn = _paths(kind, d)
            if p.exists() or nn.exists():
                n_have += 1
            else:
                todo.append((d, kind))
        st[kind] = {"cached": n_have}
    todo.sort(key=lambda x: x[0], reverse=True)
    fetched = {k: 0 for k in KINDS}
    missing = {k: 0 for k in KINDS}
    fails = 0
    for d, kind in todo:
        if time.time() - t0 > budget_s:
            break
        fetch, parse, _ = KINDS[kind]
        p, nn = _paths(kind, d)
        try:
            raw = fetch(sess, d)
        except Exception:  # noqa: BLE001
            raw = None
        if raw is None:
            missing[kind] += 1
            fails += 1
            if (today - d).days > 5:       # old day with no file: holiday / not published -> remember
                nn.touch()
            if fails >= 60 and sum(fetched.values()) == 0:
                log.warning("history: NSE archives not answering - stopping backfill this run")
                break
            continue
        try:
            df = parse(raw, d)
            if df is not None and len(df):
                df.to_parquet(p, index=False)
                fetched[kind] += 1
            else:
                nn.touch()
        except Exception as e:  # noqa: BLE001
            log.warning("history %s %s parse failed: %s", kind, d.date(), e)
            nn.touch()
    for k in KINDS:
        st[k].update({"fetched": fetched[k], "no_file": missing[k]})
    st["remaining"] = max(0, len(todo) - sum(fetched.values()) - sum(missing.values()))
    st["secs"] = round(time.time() - t0, 1)
    return st


def _load(kind: str, dates) -> pd.DataFrame:
    frames = []
    for d in dates:
        p, _ = _paths(kind, d)
        if p.exists():
            try:
                frames.append(pd.read_parquet(p))
            except Exception:  # noqa: BLE001
                pass
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def flow_panels(index: pd.DatetimeIndex, columns: pd.Index) -> tuple[dict[str, pd.DataFrame], dict]:
    """Feature panels (dates x yahoo tickers), float32, NaN where no data."""
    sym = pd.Index([c[:-3] if c.endswith(".NS") else c for c in columns])
    mapc = dict(zip(sym, columns))
    empty = lambda: pd.DataFrame(np.nan, index=index, columns=columns, dtype="float32")  # noqa: E731
    F = {k: empty() for k in FLOW}
    info = {}

    def piv(df, val):
        x = df.pivot_table(index="date", columns="symbol", values=val, aggfunc="last")
        x = x.reindex(columns=[s for s in x.columns if s in mapc]).rename(columns=mapc)
        return x.reindex(index=index, columns=columns).astype("float32")

    dl = _load("deliv", index)
    info["deliv_days"] = int(dl["date"].nunique()) if len(dl) else 0
    if len(dl):
        dl["date"] = pd.to_datetime(dl["date"]).dt.normalize()
        dp, dq, q, cl, pv = piv(dl, "deliv_pct"), piv(dl, "deliv_qty"), piv(dl, "qty"), piv(dl, "close"), piv(dl, "prev")
        m60 = dp.rolling(60, min_periods=20).mean()
        F["dp"] = dp
        F["dp_rel60"] = dp / m60
        F["dp5_rel60"] = dp.rolling(5, min_periods=3).mean() / m60
        F["dq_rel60"] = dq / dq.rolling(60, min_periods=20).mean()
        up = (cl > pv).where(cl.notna() & pv.notna())
        hi_dp = dp >= 1.2 * dp.shift(1).rolling(20, min_periods=5).mean()
        hi_q = q >= 1.3 * q.shift(1).rolling(20, min_periods=5).mean()
        F["dist_deliv10"] = ((hi_dp & hi_q & (up == 0)).astype("float32").where(dp.notna())).rolling(10, min_periods=5).sum()
        F["acc_deliv10"] = ((hi_dp & hi_q & (up == 1)).astype("float32").where(dp.notna())).rolling(10, min_periods=5).sum()
        dn_dp = dp.where(up == 0).rolling(20, min_periods=5).mean()
        up_dp = dp.where(up == 1).rolling(20, min_periods=5).mean()
        F["dp_down_minus_up20"] = dn_dp - up_dp

    fo = _load("fo", index[index >= UDIFF_START])
    info["fo_days"] = int(fo["date"].nunique()) if len(fo) else 0
    if len(fo):
        fo["date"] = pd.to_datetime(fo["date"]).dt.normalize()
        fo = fo[~fo["is_index"].astype(bool)]
        oi = piv(fo, "fut_oi")
        px = piv(fo.assign(px=fo["und"].fillna(fo["fut_close"])), "px")
        oi5, px5 = oi / oi.shift(5) - 1, px / px.shift(5) - 1
        F["fo_oi_chg5"] = oi5
        F["fo_oi_chg20"] = oi / oi.shift(20) - 1
        F["fo_short_build5"] = ((px5 < 0) & (oi5 > 0.05)).astype("float32").where(oi5.notna() & px5.notna())
        F["fo_long_unwind5"] = ((px5 < 0) & (oi5 < -0.05)).astype("float32").where(oi5.notna() & px5.notna())
        F["fo_pcr"] = piv(fo, "put_oi") / piv(fo, "call_oi").replace(0, np.nan)

    po = _load("poi", index)
    info["poi_days"] = int(po["date"].nunique()) if len(po) else 0
    if len(po):
        po["date"] = pd.to_datetime(po["date"]).dt.normalize()
        for who, key in (("FII", "fii_idx_long"), ("CLIENT", "client_idx_long")):
            g = po[po["who"].str.startswith(who)].groupby("date").agg(fil=("fil", "sum"), fis=("fis", "sum"))
            s = (g["fil"] / (g["fil"] + g["fis"])).reindex(index)
            F[key] = pd.DataFrame(np.repeat(s.values[:, None], len(columns), axis=1), index=index, columns=columns, dtype="float32")
        s = F["fii_idx_long"].iloc[:, 0]
        F["fii_idx_long_chg5"] = pd.DataFrame(np.repeat((s - s.shift(5)).values[:, None], len(columns), axis=1),
                                              index=index, columns=columns, dtype="float32")
    for k in FLOW:
        F[k] = F[k].replace([np.inf, -np.inf], np.nan).astype("float32")
    return F, info
