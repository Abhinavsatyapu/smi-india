"""Daily OHLCV for NSE stocks via yfinance (SYMBOL.NS). Free, unofficial, end-of-day.

Parquet cache (long format) so later runs fetch only recent bars. Close is split-adjusted, not dividend-adjusted
(auto_adjust=False) so cached history stays consistent; tickers whose overlapping closes disagree (new split /
bonus issue - common on NSE) are re-fetched in full.
"""
from __future__ import annotations

import time
from datetime import timedelta

import pandas as pd
import yfinance as yf

from .util import CACHE, log, now_ist

FIELDS = ["Open", "High", "Low", "Close", "Volume"]
SESSION_DONE = (15, 45)   # NSE closes 15:30 IST; give Yahoo 15 min to settle the daily bar


def _download(tickers: list[str], period: str, chunk: int = 100, pause: float = 1.0) -> pd.DataFrame:
    frames = []
    for i in range(0, len(tickers), chunk):
        batch = tickers[i:i + chunk]
        d = None
        for attempt in range(3):
            try:
                d = yf.download(batch, period=period, interval="1d", auto_adjust=False,
                                group_by="ticker", threads=True, progress=False, timeout=30)
                break
            except Exception as e:  # noqa: BLE001
                log.warning("yf batch %d failed (%s), retry %d", i, e, attempt)
                time.sleep(5 * (attempt + 1))
        if d is None or d.empty:
            continue
        if not isinstance(d.columns, pd.MultiIndex):
            d.columns = pd.MultiIndex.from_product([[batch[0]], d.columns])
        long = d.stack(level=0, future_stack=True).reset_index()
        long.columns = ["date", "ticker"] + list(long.columns[2:])
        long = long[["date", "ticker"] + [c for c in FIELDS if c in long.columns]]
        long = long.dropna(subset=["Close"])
        frames.append(long)
        log.info("prices: %d/%d tickers fetched", min(i + chunk, len(tickers)), len(tickers))
        time.sleep(pause)
    if not frames:
        return pd.DataFrame(columns=["date", "ticker"] + FIELDS)
    out = pd.concat(frames, ignore_index=True)
    out["date"] = pd.to_datetime(out["date"]).dt.tz_localize(None).dt.normalize()
    return out


def _repair_gaps(merged: pd.DataFrame, tickers: list[str], period: str) -> tuple[pd.DataFrame, dict]:
    """Yahoo sometimes returns truncated series inside big batches (rate limiting). Re-fetch, in small
    slow batches, every ticker whose last bar lags the market's latest bar by more than a week or that
    came back empty. Genuinely suspended/delisted stocks stay lagging after one retry, which is fine."""
    if merged.empty:
        return merged, {"lagging": 0}
    last = merged.groupby("ticker")["date"].max()
    gmax = merged["date"].max()
    lagging = last[last < gmax - pd.Timedelta(days=7)].index.tolist()
    missing = sorted(set(tickers) - set(last.index))
    todo = lagging + missing
    info = {"lagging": len(lagging), "missing": len(missing)}
    if not todo:
        return merged, info
    log.info("prices: re-fetching %d lagging/missing tickers in small batches", len(todo))
    fix = _download(todo, period, chunk=20, pause=2.0)
    if len(fix):
        flast = fix.groupby("ticker")["date"].max()
        good = flast[flast >= gmax - pd.Timedelta(days=7)].index
        fix = fix[fix["ticker"].isin(good)]
        merged = pd.concat([merged[~merged["ticker"].isin(good)], fix], ignore_index=True)
        info["repaired"] = int(len(good))
    return merged, info


def _drop_thin_last_bars(df: pd.DataFrame, ratio: float = 0.8) -> tuple[pd.DataFrame, list[str]]:
    """Yahoo sometimes publishes the newest daily bar for only part of the market. If the latest date
    covers < 80% of the tickers the previous date covers, drop it everywhere (it is re-fetched next run)."""
    dropped = []
    while len(df):
        cnt = df.groupby("date")["ticker"].nunique().sort_index()
        if len(cnt) < 3 or cnt.iloc[-1] >= ratio * cnt.iloc[-2]:
            break
        d = cnt.index[-1]
        log.warning("prices: latest bar %s covers only %d/%d tickers - using the previous session", d.date(), cnt.iloc[-1], cnt.iloc[-2])
        dropped.append(str(d.date()))
        df = df[df["date"] != d]
    return df, dropped


def drop_incomplete_session(df: pd.DataFrame) -> tuple[pd.DataFrame, str | None]:
    """If run during the NSE session (or before Yahoo settles), drop today's partial bar."""
    now = now_ist()
    today = pd.Timestamp(now.date())
    if now.weekday() < 5 and (now.hour, now.minute) < SESSION_DONE and len(df) and (df["date"] == today).any():
        return df[df["date"] < today], today.date().isoformat()
    return df, None


def load_prices(tickers: list[str], years: int = 5) -> tuple[pd.DataFrame, dict]:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / "prices.parquet"
    status: dict = {"requested": len(tickers)}
    cached = None
    if path.exists():
        try:
            cached = pd.read_parquet(path)
            status["cache_rows"] = len(cached)
        except Exception as e:  # noqa: BLE001
            log.warning("cache unreadable: %s", e)
    full = f"{years}y"
    if cached is not None and not cached.empty:
        stale_days = (pd.Timestamp(now_ist().date()) - cached["date"].max()).days
        have = set(cached["ticker"].unique())
        new_t = [t for t in tickers if t not in have]
        old_t = [t for t in tickers if t in have]
        short_hist = cached["date"].min() > pd.Timestamp(now_ist().date()) - timedelta(days=int(years * 366) - 45)
        if stale_days > 20 or short_hist:
            merged = _download(tickers, full)
            status["mode"] = "full (cache too stale or history shorter than %dy)" % years
        else:
            recent = _download(old_t, "1mo")
            full_new = _download(new_t, full) if new_t else pd.DataFrame(columns=recent.columns)
            ov = recent.merge(cached, on=["date", "ticker"], suffixes=("", "_c"))
            ov["d"] = (ov["Close"] / ov["Close_c"] - 1).abs()
            resplit = sorted(ov.loc[ov["d"] > 0.02, "ticker"].unique().tolist())
            refetch = _download(resplit, full) if resplit else pd.DataFrame(columns=recent.columns)
            base = cached[~cached["ticker"].isin(resplit)]
            merged = pd.concat([base, recent, full_new, refetch], ignore_index=True)
            merged = merged.drop_duplicates(["date", "ticker"], keep="last")
            status["mode"] = f"incremental (new={len(new_t)}, resplit/bonus={len(resplit)})"
    else:
        merged = _download(tickers, full)
        status["mode"] = "full"
    merged, status["gap_repair"] = _repair_gaps(merged, tickers, full)
    cutoff = pd.Timestamp(now_ist().date()) - timedelta(days=int(years * 366))
    merged = merged[(merged["date"] >= cutoff) & merged["ticker"].isin(set(tickers))]
    merged, dropped = drop_incomplete_session(merged)
    merged, status["dropped_thin_bars"] = _drop_thin_last_bars(merged)
    status["dropped_partial_session"] = dropped
    for c in FIELDS:
        merged[c] = merged[c].astype("float32")
    merged = merged.sort_values(["ticker", "date"]).reset_index(drop=True)
    try:
        merged.to_parquet(path, index=False)
    except Exception as e:  # noqa: BLE001
        log.warning("cache write failed: %s", e)
    status["tickers_with_data"] = int(merged["ticker"].nunique())
    status["last_bar"] = merged["date"].max().date().isoformat() if len(merged) else None
    return merged, status


def to_panels(long: pd.DataFrame) -> dict[str, pd.DataFrame]:
    panels = {}
    for f in FIELDS:
        panels[f[0]] = long.pivot(index="date", columns="ticker", values=f).sort_index().astype("float32")
    panels["V"] = panels["V"].fillna(0)
    return panels
