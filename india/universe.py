"""NSE universe: every EQ/BE-series listing (NSE EQUITY_L master) + industry and size bucket from NSE index lists.

Sources (free, official NSE archives):
  EQUITY_L.csv                    all listed equities (symbol, name, series, ISIN)
  ind_niftytotalmarket_list.csv   ~750 names with NSE industry (fallback: Nifty 500 list)
  ind_nifty100list / midcap150 / smallcap250 / microcap250  -> SEBI-style size buckets
Falls back to the last good universe in the cache if NSE is unreachable.
"""
from __future__ import annotations

import io

import pandas as pd

from .util import CACHE, http_get, log

ARCH = "https://nsearchives.nseindia.com"
EQUITY_L = ARCH + "/content/equities/EQUITY_L.csv"
IDX = ARCH + "/content/indices/{f}"
SIZE_LISTS = [("Large", "ind_nifty100list.csv"), ("Mid", "ind_niftymidcap150list.csv"),
              ("Small", "ind_niftysmallcap250list.csv"), ("Micro", "ind_niftymicrocap250_list.csv")]
INDUSTRY_LISTS = ["ind_niftytotalmarket_list.csv", "ind_nifty500list.csv"]
# rough INR market caps used only for size buckets in the backtest (look-ahead in bucketing only, flagged)
BUCKET_MCAP = {"Large": 2e12, "Mid": 5e11, "Small": 1.5e11, "Micro": 3e10, "Unlisted in indices": 1e10}
SERIES_OK = {"EQ", "BE", "BZ"}


def _csv(url: str) -> pd.DataFrame:
    r = http_get(url, headers={"Referer": "https://www.nseindia.com/"}, timeout=30)
    if r is None or r.status_code != 200 or not r.content:
        raise RuntimeError(f"{url} -> {getattr(r, 'status_code', 'no response')}")
    df = pd.read_csv(io.BytesIO(r.content))
    df.columns = [str(c).strip() for c in df.columns]
    for c in df.columns:
        if pd.api.types.is_object_dtype(df[c]) or pd.api.types.is_string_dtype(df[c]):
            df[c] = df[c].astype(str).str.strip()
    return df


def parse_equity_l(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns={c: c.strip().upper() for c in df.columns})
    name_col = next((c for c in df.columns if "NAME" in c), None)
    out = pd.DataFrame({"symbol": df["SYMBOL"].astype(str).str.strip(),
                        "name": df[name_col].astype(str).str.strip() if name_col else "",
                        "series": df["SERIES"].astype(str).str.strip() if "SERIES" in df else "EQ",
                        "isin": df["ISIN NUMBER"].astype(str).str.strip() if "ISIN NUMBER" in df else None})
    out = out[out["series"].isin(SERIES_OK)]
    return out.drop_duplicates("symbol")


def yahoo_symbol(sym: str) -> str:
    return sym.replace(" ", "") + ".NS"


def load_universe() -> tuple[pd.DataFrame, dict]:
    st: dict = {}
    path = CACHE / "universe.parquet"
    try:
        u = parse_equity_l(_csv(EQUITY_L))
        st["source"] = "NSE EQUITY_L.csv"
    except Exception as e:  # noqa: BLE001
        if path.exists():
            log.warning("EQUITY_L failed (%s) - using cached universe", e)
            u = pd.read_parquet(path)
            st["source"] = f"cache (NSE unreachable: {str(e)[:80]})"
            return u, st
        raise
    ind = {}
    for f in INDUSTRY_LISTS:
        try:
            d = _csv(IDX.format(f=f))
            for s_, i_ in zip(d["Symbol"], d["Industry"]):
                ind.setdefault(s_, i_)
            st[f] = len(d)
        except Exception as e:  # noqa: BLE001
            st[f] = f"failed: {str(e)[:60]}"
    size = {}
    for b, f in SIZE_LISTS:
        try:
            d = _csv(IDX.format(f=f))
            for s_ in d["Symbol"]:
                size.setdefault(s_, b)
            st[f] = len(d)
        except Exception as e:  # noqa: BLE001
            st[f] = f"failed: {str(e)[:60]}"
    u["sector"] = u["symbol"].map(ind).fillna("Unclassified")
    u["industry"] = u["sector"]
    u["size"] = u["symbol"].map(size).fillna("Unlisted in indices")
    u["mcap_bucket"] = u["size"].map(BUCKET_MCAP)
    u["yahoo"] = u["symbol"].map(yahoo_symbol)
    u["exchange"] = "NSE"
    st["listings"] = int(len(u))
    st["series"] = u["series"].value_counts().to_dict()
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        u.to_parquet(path, index=False)
    except Exception:  # noqa: BLE001
        pass
    return u.reset_index(drop=True), st


def diff_universe(now: list[str], prev: list[str] | None) -> dict:
    if not prev:
        return {"added": [], "removed": []}
    a, b = set(now), set(prev)
    return {"added": sorted(a - b)[:200], "removed": sorted(b - a)[:200]}
