"""Aggregate health report of the cached price file (counts only, no prices)."""
import json, sys
import pandas as pd
df = pd.read_parquet(sys.argv[1] if len(sys.argv) > 1 else "datacache/prices.parquet")
out = {"rows": len(df), "tickers": int(df.ticker.nunique()), "min_date": str(df.date.min().date()), "max_date": str(df.date.max().date())}
per_date = df.groupby("date").ticker.nunique()
out["tickers_per_date_last40"] = {str(k.date()): int(v) for k, v in per_date.iloc[-40:].items()}
out["weekday_counts"] = df.date.dt.dayofweek.value_counts().sort_index().to_dict()
out["dates_with_time"] = int((df.date != df.date.dt.normalize()).sum())
P = df.pivot_table(index="date", columns="ticker", values="Close")
last50 = P.iloc[-50:].notna().sum()
out["bars_in_last50_hist"] = pd.cut(last50, [-1, 0, 10, 20, 29, 40, 49, 50]).value_counts().sort_index().astype(int).rename(str).to_dict()
yr = P.notna().groupby(P.index.year).sum().median().to_dict() if False else P.notna().groupby(P.index.year).sum().T.median().to_dict()
out["median_bars_per_year"] = {int(k): float(v) for k, v in yr.items()}
vol = df.groupby("ticker").Volume.apply(lambda s: float((s.fillna(0) == 0).mean()))
out["share_zero_volume_median"] = float(vol.median())
print(json.dumps(out, indent=1))
