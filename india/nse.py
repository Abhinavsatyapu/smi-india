"""India smart-money footprints from NSE (all free, official). Every function degrades to an empty result + status.

Archive files (no cookies needed, most reliable from cloud runners):
  sec_bhavdata_full_DDMMYYYY.csv          delivery qty / delivery %, trades, turnover (per stock, per day)
  BhavCopy_NSE_FO_0_0_0_YYYYMMDD_F_0000   F&O bhavcopy (UDiFF): futures/options OI per stock and index
  fao_participant_oi_DDMMYYYY.csv          participant-wise OI (FII / DII / Pro / Client)
  bulk.csv / block.csv                     today's bulk and block deals
nseindia.com JSON API (needs a cookie session; can be blocked for datacenter IPs -> best effort):
  historical/bulk-deals, historical/block-deals, fiidiiTradeReact, corporates-pit (insider / promoter trades),
  corporate-sast-reg29 (substantial acquisitions), corporate-share-holdings-master, corporate-pledgedata
Each day's parsed file is cached so history accumulates even if a later fetch fails.
"""
from __future__ import annotations

import io
import re
import time
import zipfile
from datetime import timedelta

import numpy as np
import pandas as pd
import requests

from .util import BROWSER_UA, CACHE, log, now_ist

ARCH = "https://nsearchives.nseindia.com"
WWW = "https://www.nseindia.com"
NSE_DIR = CACHE / "nse"
HDR = {"User-Agent": BROWSER_UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9", "Referer": WWW + "/"}

# ---------------------------------------------------------------- session / helpers


class NSE:
    """Cookie session for the nseindia.com API (archives work without it)."""

    def __init__(self) -> None:
        self.s = requests.Session()
        self.s.headers.update(HDR)
        self.warm = False
        self.calls = 0
        self.fail = 0

    def _warmup(self) -> None:
        for u in (WWW + "/", WWW + "/market-data/live-equity-market"):
            try:
                self.s.get(u, timeout=20)
            except requests.RequestException:
                pass
        self.warm = True

    def api(self, path: str, tries: int = 3):
        if not self.warm:
            self._warmup()
        url = WWW + "/api/" + path
        for k in range(tries):
            self.calls += 1
            try:
                r = self.s.get(url, timeout=25, headers={"Accept": "application/json, text/plain, */*"})
                if r.status_code == 200 and r.text.strip().startswith(("{", "[")):
                    return r.json()
                if r.status_code in (401, 403):
                    self._warmup()
            except (requests.RequestException, ValueError):
                pass
            time.sleep(1.5 * (k + 1))
        self.fail += 1
        return None

    def file(self, url: str, tries: int = 3) -> bytes | None:
        for k in range(tries):
            try:
                r = self.s.get(url, timeout=30)
                if r.status_code == 200 and r.content:
                    return r.content
                if r.status_code == 404:
                    return None
            except requests.RequestException:
                pass
            time.sleep(1.5 * (k + 1))
        return None


def _num(x):
    try:
        if x is None:
            return np.nan
        s = str(x).replace(",", "").strip()
        if s in ("", "-", "NA", "nan", "None"):
            return np.nan
        return float(s)
    except ValueError:
        return np.nan


def _strip(df: pd.DataFrame) -> pd.DataFrame:
    df.columns = [str(c).strip() for c in df.columns]
    for c in df.columns:
        if pd.api.types.is_object_dtype(df[c]) or pd.api.types.is_string_dtype(df[c]):
            df[c] = df[c].astype(str).str.strip()
    return df


def _pick(d: dict, *keys, default=None):
    """Tolerant getter: exact key, then case-insensitive substring match."""
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    low = {str(k).lower(): v for k, v in d.items()}
    for k in keys:
        kl = k.lower()
        for kk, v in low.items():
            if kl in kk and v not in (None, ""):
                return v
    return default


def trading_days_back(n: int, end=None) -> list[pd.Timestamp]:
    """Last n weekdays up to `end` (holidays are simply missing files and get skipped by callers)."""
    d = pd.Timestamp((end or now_ist()).date())
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= pd.Timedelta(days=1)
    return out


def _cached_daily(kind: str, day: pd.Timestamp, fetch, parse) -> pd.DataFrame | None:
    """Parquet per (kind, day). Returns None if the file does not exist (holiday / not yet published)."""
    NSE_DIR.mkdir(parents=True, exist_ok=True)
    p = NSE_DIR / f"{kind}_{day:%Y%m%d}.parquet"
    if p.exists():
        try:
            return pd.read_parquet(p)
        except Exception:  # noqa: BLE001
            pass
    raw = fetch(day)
    if raw is None:
        return None
    try:
        df = parse(raw, day)
    except Exception as e:  # noqa: BLE001
        log.warning("%s %s parse failed: %s", kind, day.date(), e)
        return None
    if df is not None and len(df):
        df.to_parquet(p, index=False)
    return df


def _collect(kind: str, n_sessions: int, fetch, parse, max_lookback: int = 45) -> tuple[list[pd.DataFrame], list[str]]:
    frames, days = [], []
    for day in trading_days_back(max_lookback):
        if len(frames) >= n_sessions:
            break
        df = _cached_daily(kind, day, fetch, parse)
        if df is not None and len(df):
            frames.append(df)
            days.append(str(day.date()))
    return frames, days


# ---------------------------------------------------------------- delivery (sec_bhavdata_full)


def parse_delivery(raw: bytes, day: pd.Timestamp) -> pd.DataFrame:
    df = _strip(pd.read_csv(io.BytesIO(raw)))
    df = df[df["SERIES"].isin(["EQ", "BE", "BZ"])]
    out = pd.DataFrame({"symbol": df["SYMBOL"], "date": day,
                        "close": df["CLOSE_PRICE"].map(_num), "prev": df["PREV_CLOSE"].map(_num),
                        "qty": df["TTL_TRD_QNTY"].map(_num), "turnover_lacs": df["TURNOVER_LACS"].map(_num),
                        "trades": df["NO_OF_TRADES"].map(_num), "deliv_qty": df["DELIV_QTY"].map(_num),
                        "deliv_pct": df["DELIV_PER"].map(_num)})
    return out.drop_duplicates("symbol")


def delivery(sess: NSE, n: int = 30) -> tuple[pd.DataFrame, dict]:
    fetch = lambda d: sess.file(f"{ARCH}/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv")  # noqa: E731
    frames, days = _collect("deliv", n, fetch, parse_delivery)
    if not frames:
        return pd.DataFrame(), {"status": "failed", "sessions": 0}
    long = pd.concat(frames, ignore_index=True).sort_values("date")
    return features_delivery(long), {"status": "ok" if len(frames) >= 10 else "partial", "sessions": len(frames),
                                      "latest": days[0], "oldest": days[-1]}


def features_delivery(long: pd.DataFrame) -> pd.DataFrame:
    piv = lambda c: long.pivot_table(index="date", columns="symbol", values=c, aggfunc="last").sort_index()  # noqa: E731
    dp, dq, q, cl, pv = piv("deliv_pct"), piv("deliv_qty"), piv("qty"), piv("close"), piv("prev")
    tr, to = piv("trades"), piv("turnover_lacs")
    ats = (to * 1e5) / tr.replace(0, np.nan)                       # average trade size in INR
    up = cl > pv
    base_dp = dp.iloc[:-5].tail(20).mean()
    base_q = q.iloc[:-5].tail(20).mean()
    last10 = slice(-10, None)
    acc_days = ((dp >= 1.2 * dp.shift(1).rolling(20, min_periods=5).mean()) & up &
                (q >= 1.3 * q.shift(1).rolling(20, min_periods=5).mean())).iloc[last10].sum()
    dist_days = ((dp >= 1.2 * dp.shift(1).rolling(20, min_periods=5).mean()) & ~up &
                 (q >= 1.3 * q.shift(1).rolling(20, min_periods=5).mean())).iloc[last10].sum()
    f = pd.DataFrame({
        "deliv_pct": dp.iloc[-1], "deliv_pct5": dp.tail(5).mean(), "deliv_pct20": base_dp,
        "deliv_ratio": dp.tail(5).mean() / base_dp.replace(0, np.nan),
        "deliv_qty_ratio": dq.tail(5).mean() / dq.iloc[:-5].tail(20).mean().replace(0, np.nan),
        "vol_ratio5": q.tail(5).mean() / base_q.replace(0, np.nan),
        "ats_ratio": ats.tail(5).mean() / ats.iloc[:-5].tail(20).mean().replace(0, np.nan),
        "ats_inr": ats.tail(5).mean(),
        "acc_deliv_days10": acc_days, "dist_deliv_days10": dist_days,
        "ret5": cl.iloc[-1] / cl.iloc[-6] - 1 if len(cl) > 6 else np.nan})
    f.attrs["series"] = {s: [None if not np.isfinite(x) else round(float(x), 1) for x in dp[s].values[-30:]] for s in dp.columns}
    f.attrs["dates"] = [str(d.date()) for d in dp.index[-30:]]
    return f


# ---------------------------------------------------------------- bulk / block deals

PROP = re.compile(r"graviton|hrti|qe securities|junomoneta|nk securities|irage|alphagrep|tower research|silverleaf|"
                  r"microcurves|share india|elixir|mansi share|dipan mehta|pace stock|globe capital|kredent|"
                  r"musigma|nuvama.*arbitrage|jump trading|citadel securities|optiver|virtu|xtx|estee|"
                  r"f3 advisors|peak ?xv|sunrise|arthkumbh|mathisys|bmr|nirman|crimson|hftn", re.I)
INST = re.compile(r"mutual fund|\bmf\b|asset management|\bamc\b|insurance|life|pension|provident|fund\b|funds\b|"
                  r"capital|investment|invest|securities|bank|trust|plc|fpi|foreign|portfolio|equity|"
                  r"goldman|morgan stanley|societe generale|citigroup|bnp|nomura|jpmorgan|merrill|hsbc|ubs|"
                  r"abu dhabi|government of singapore|norges|vanguard|blackrock|ishares|fidelity|nippon|kotak|"
                  r"hdfc|icici|sbi|axis|aditya birla|mirae|uti|dsp|tata|franklin|motilal|quant|invesco|"
                  r"edelweiss|bandhan|canara|lic\b|life insurance corporation|ghisallo|copthall|morgan", re.I)


def _norm_deals(rows: list[dict], kind: str) -> pd.DataFrame:
    out = []
    for r in rows:
        out.append({"date": pd.to_datetime(str(_pick(r, "BD_DT_DATE", "Date", "date", "mTIMESTAMP")), errors="coerce", dayfirst=True),
                    "symbol": str(_pick(r, "BD_SYMBOL", "Symbol", "symbol", default="")).strip(),
                    "client": str(_pick(r, "BD_CLIENT_NAME", "Client Name", "clientName", "client", default="")).strip(),
                    "side": str(_pick(r, "BD_BUY_SELL", "Buy/Sell", "buySell", "buy", default="")).strip().upper()[:1],
                    "qty": _num(_pick(r, "BD_QTY_TRD", "Quantity Traded", "quantityTraded", "qty")),
                    "price": _num(_pick(r, "BD_TP_WATP", "Trade Price / Wght. Avg. Price", "tradePrice", "price", "watp")),
                    "kind": kind})
    df = pd.DataFrame(out)
    if df.empty:
        return df
    return df.dropna(subset=["date"]).query("symbol != ''")


def deals(sess: NSE, days: int = 30) -> tuple[pd.DataFrame, dict]:
    NSE_DIR.mkdir(parents=True, exist_ok=True)
    store = NSE_DIR / "deals.parquet"
    old = pd.read_parquet(store) if store.exists() else pd.DataFrame()
    got, st = [], {}
    end = now_ist().date()
    frm = (end - timedelta(days=days)).strftime("%d-%m-%Y")
    to = end.strftime("%d-%m-%Y")
    for kind in ("bulk", "block"):
        j = sess.api(f"historical/{kind}-deals?from={frm}&to={to}")
        rows = (j or {}).get("data") if isinstance(j, dict) else (j if isinstance(j, list) else None)
        if rows:
            got.append(_norm_deals(rows, kind)); st[kind] = f"api {len(rows)} rows"
            continue
        raw = sess.file(f"{ARCH}/content/equities/{kind}.csv")         # today's file only (fallback)
        if raw:
            try:
                d = _strip(pd.read_csv(io.BytesIO(raw)))
                got.append(_norm_deals(d.to_dict("records"), kind)); st[kind] = f"archive (today) {len(d)} rows"
            except Exception as e:  # noqa: BLE001
                st[kind] = f"failed: {str(e)[:60]}"
        else:
            st[kind] = "failed"
    allx = pd.concat([old] + got, ignore_index=True) if (got or len(old)) else pd.DataFrame()
    if allx.empty:
        return allx, {"status": "failed", **st}
    allx = allx.drop_duplicates(["date", "symbol", "client", "side", "qty", "kind"])
    allx = allx[allx["date"] >= pd.Timestamp(end) - pd.Timedelta(days=120)]
    allx.to_parquet(store, index=False)
    status = "ok" if got else "stale (cached history only)"
    return allx, {"status": status, "rows": int(len(allx)), **st}


def deal_features(d: pd.DataFrame, adv_inr: pd.Series, window_days: int = 30) -> dict[str, dict]:
    """Per symbol: directional institutional net buying in bulk/block deals (HFT/prop churn removed)."""
    if d is None or d.empty:
        return {}
    cut = d["date"].max() - pd.Timedelta(days=window_days)
    d = d[d["date"] >= cut].copy()
    d["val"] = d["qty"] * d["price"]
    d["sgn"] = np.where(d["side"] == "B", 1, np.where(d["side"] == "S", -1, 0))
    d["prop"] = d["client"].str.contains(PROP)
    d["inst"] = d["client"].str.contains(INST) & ~d["prop"]
    out: dict[str, dict] = {}
    for sym, g in d.groupby("symbol"):
        per = g.groupby("client").agg(net=("val", lambda v: float((v * g.loc[v.index, "sgn"]).sum())),
                                      gross=("val", "sum"), inst=("inst", "max"), prop=("prop", "max"),
                                      block=("kind", lambda k: (k == "block").any()), last=("date", "max"))
        per = per[~per["prop"] & (per["gross"] > 0)]
        directional = per[per["net"].abs() >= 0.5 * per["gross"]]
        ib = directional[(directional["inst"]) & (directional["net"] > 0)]
        isell = directional[(directional["inst"]) & (directional["net"] < 0)]
        adv = float(adv_inr.get(sym, np.nan)) if adv_inr is not None else np.nan
        out[sym] = {"inst_buyers": int(len(ib)), "inst_sellers": int(len(isell)),
                    "inst_net_inr": float(directional.loc[directional["inst"], "net"].sum()),
                    "net_vs_adv": float(directional.loc[directional["inst"], "net"].sum() / adv) if adv and np.isfinite(adv) else None,
                    "block_buy": bool((ib["block"]).any()),
                    "buyers": "; ".join(ib.sort_values("net", ascending=False).index[:4])[:160],
                    "sellers": "; ".join(isell.sort_values("net").index[:3])[:120],
                    "last": str(g["date"].max().date()),
                    "rows": [{"date": str(r.date.date()), "client": r.client[:60], "side": r.side, "qty": r.qty, "price": r.price,
                              "kind": r.kind, "inst": bool(r.inst), "prop": bool(r.prop)} for r in g.sort_values("date", ascending=False).head(12).itertuples()]}
    return out


# ---------------------------------------------------------------- FII / DII cash flows


def fii_dii(sess: NSE) -> tuple[list[dict], dict]:
    NSE_DIR.mkdir(parents=True, exist_ok=True)
    store = NSE_DIR / "fiidii.parquet"
    hist = pd.read_parquet(store) if store.exists() else pd.DataFrame(columns=["date", "cat", "buy", "sell", "net"])
    j = sess.api("fiidiiTradeReact")
    st = {"status": "failed"}
    if isinstance(j, list) and j:
        rows = []
        for r in j:
            cat = str(_pick(r, "category", default="")).upper()
            rows.append({"date": pd.to_datetime(_pick(r, "date"), errors="coerce", dayfirst=True),
                         "cat": "FII" if "FII" in cat or "FPI" in cat else ("DII" if "DII" in cat else cat[:10]),
                         "buy": _num(_pick(r, "buyValue")), "sell": _num(_pick(r, "sellValue")), "net": _num(_pick(r, "netValue"))})
        new = pd.DataFrame(rows).dropna(subset=["date"])
        hist = pd.concat([hist, new], ignore_index=True).drop_duplicates(["date", "cat"], keep="last")
        hist.to_parquet(store, index=False)
        st = {"status": "ok", "latest": str(new["date"].max().date()) if len(new) else None}
    elif len(hist):
        st = {"status": "stale (cached)", "latest": str(pd.to_datetime(hist["date"]).max().date())}
    hist = hist.sort_values("date")
    out = []
    for d, g in hist.groupby("date"):
        rec = {"date": str(pd.Timestamp(d).date())}
        for _, r in g.iterrows():
            rec[r["cat"]] = r["net"]
        out.append(rec)
    st["days"] = len(out)
    return out[-120:], st


# ---------------------------------------------------------------- participant-wise OI (FII index futures positioning)


def parse_participant(raw: bytes, day: pd.Timestamp) -> pd.DataFrame:
    txt = raw.decode("utf-8", "ignore").splitlines()
    hdr = next(i for i, l in enumerate(txt) if l.lower().startswith("client type"))
    df = _strip(pd.read_csv(io.StringIO("\n".join(txt[hdr:]))))
    df = df.rename(columns={df.columns[0]: "who"})
    keep = {"Future Index Long": "fil", "Future Index Short": "fis", "Future Stock Long": "fsl", "Future Stock Short": "fss",
            "Option Index Call Long": "oicl", "Option Index Put Long": "oipl", "Option Index Call Short": "oics", "Option Index Put Short": "oips"}
    out = pd.DataFrame({"who": df["who"].str.upper(), "date": day})
    for k, v in keep.items():
        col = next((c for c in df.columns if c.lower().replace("  ", " ") == k.lower()), None)
        out[v] = df[col].map(_num) if col else np.nan
    return out


def participant_oi(sess: NSE, n: int = 10) -> tuple[dict, dict]:
    fetch = lambda d: sess.file(f"{ARCH}/content/nsccl/fao_participant_oi_{d:%d%m%Y}.csv")  # noqa: E731
    frames, days = _collect("poi", n, fetch, parse_participant)
    if not frames:
        return {}, {"status": "failed"}
    df = pd.concat(frames).sort_values("date")
    res = {}
    for who in ("FII", "DII", "PRO", "CLIENT"):
        g = df[df["who"].str.startswith(who)]
        if g.empty:
            continue
        lr = (g["fil"] / (g["fil"] + g["fis"])).values
        res[who] = {"idx_fut_long_pct": float(lr[-1]), "idx_fut_long_pct_5d_ago": float(lr[-6]) if len(lr) >= 6 else None,
                    "idx_fut_net": float(g["fil"].iloc[-1] - g["fis"].iloc[-1]),
                    "stk_fut_long_pct": float(g["fsl"].iloc[-1] / (g["fsl"].iloc[-1] + g["fss"].iloc[-1])),
                    "series": [[str(d.date()), round(float(x), 4)] for d, x in zip(g["date"], lr)]}
    return res, {"status": "ok", "sessions": len(frames), "latest": days[0]}


# ---------------------------------------------------------------- F&O bhavcopy: OI buildup per stock + index PCR


def parse_fo(raw: bytes, day: pd.Timestamp) -> pd.DataFrame:
    zf = zipfile.ZipFile(io.BytesIO(raw))
    df = _strip(pd.read_csv(zf.open(zf.namelist()[0])))
    tp = df["FinInstrmTp"].str.upper()
    sym = df["TckrSymb"]
    oi = df["OpnIntrst"].map(_num)
    vol = df["TtlTradgVol"].map(_num)
    opt = df["OptnTp"].astype(str).str.upper()
    fut = tp.isin(["STF", "IDF"])
    optm = tp.isin(["STO", "IDO"])
    fx = pd.DataFrame({"symbol": sym[fut], "oi": oi[fut], "vol": vol[fut], "close": df.loc[fut, "ClsPric"].map(_num),
                       "und": df.loc[fut, "UndrlygPric"].map(_num), "exp": pd.to_datetime(df.loc[fut, "XpryDt"], errors="coerce")})
    agg = fx.groupby("symbol").agg(fut_oi=("oi", "sum"), fut_vol=("vol", "sum"), und=("und", "last"))
    near = fx.sort_values("exp").groupby("symbol").first()["close"].rename("fut_close")
    ox = pd.DataFrame({"symbol": sym[optm], "oi": oi[optm], "t": opt[optm]})
    call = ox[ox["t"] == "CE"].groupby("symbol")["oi"].sum().rename("call_oi")
    put = ox[ox["t"] == "PE"].groupby("symbol")["oi"].sum().rename("put_oi")
    out = pd.concat([agg, near, call, put], axis=1).reset_index().rename(columns={"index": "symbol"})
    out["date"] = day
    out["is_index"] = out["symbol"].isin(set(sym[tp.isin(["IDF", "IDO"])]))
    return out


def fo_oi(sess: NSE, n: int = 7) -> tuple[pd.DataFrame, dict, dict]:
    fetch = lambda d: sess.file(f"{ARCH}/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip")  # noqa: E731
    frames, days = _collect("fo", n, fetch, parse_fo)
    if not frames:
        return pd.DataFrame(), {}, {"status": "failed"}
    df = pd.concat(frames).sort_values("date")
    rows, idx = [], {}
    for sym, g in df.groupby("symbol"):
        g = g.sort_values("date")
        if len(g) < 2:
            continue
        oi, px = g["fut_oi"].values, g["und"].fillna(g["fut_close"]).values
        k = min(5, len(g) - 1)
        oi_chg5 = oi[-1] / oi[-1 - k] - 1 if oi[-1 - k] else np.nan
        px_chg5 = px[-1] / px[-1 - k] - 1 if px[-1 - k] else np.nan
        oi_chg1 = oi[-1] / oi[-2] - 1 if oi[-2] else np.nan
        px_chg1 = px[-1] / px[-2] - 1 if px[-2] else np.nan
        pcr = g["put_oi"].iloc[-1] / g["call_oi"].iloc[-1] if g["call_oi"].iloc[-1] else np.nan
        rec = {"symbol": sym, "oi_chg1": oi_chg1, "oi_chg5": oi_chg5, "px_chg1": px_chg1, "px_chg5": px_chg5, "pcr": pcr,
               "fut_oi": oi[-1], "buildup": buildup(px_chg5, oi_chg5), "buildup1d": buildup(px_chg1, oi_chg1, 0.02)}
        if bool(g["is_index"].iloc[-1]):
            idx[sym] = rec
        else:
            rows.append(rec)
    return pd.DataFrame(rows).set_index("symbol") if rows else pd.DataFrame(), idx, {"status": "ok", "sessions": len(frames), "latest": days[0]}


def buildup(px_chg, oi_chg, oi_thr: float = 0.05) -> str | None:
    if not (np.isfinite(px_chg) and np.isfinite(oi_chg)):
        return None
    if abs(oi_chg) < oi_thr:
        return None
    if px_chg > 0 and oi_chg > 0:
        return "Long buildup"
    if px_chg < 0 and oi_chg > 0:
        return "Short buildup"
    if px_chg > 0 and oi_chg < 0:
        return "Short covering"
    return "Long unwinding"


# ---------------------------------------------------------------- insider (SEBI PIT) and SAST


INSIDER_CAT = re.compile(r"promoter|director|kmp|key managerial|designated|immediate relative", re.I)


def insider_trades(sess: NSE, days: int = 90) -> tuple[pd.DataFrame, dict]:
    end = now_ist().date()
    frames = []
    for k in range(0, days, 30):
        to_ = end - timedelta(days=k)
        fr_ = to_ - timedelta(days=29)
        j = sess.api(f"corporates-pit?index=equities&from_date={fr_:%d-%m-%Y}&to_date={to_:%d-%m-%Y}")
        rows = (j or {}).get("data") if isinstance(j, dict) else None
        if rows:
            frames.extend(rows)
    if not frames:
        return pd.DataFrame(), {"status": "failed"}
    out = []
    for r in frames:
        mode = str(_pick(r, "acqMode", default="")).lower()
        typ = str(_pick(r, "tdpTransactionType", "transactionType", default="")).lower()
        out.append({"symbol": str(_pick(r, "symbol", default="")).strip(), "who": str(_pick(r, "acqName", default=""))[:60],
                    "cat": str(_pick(r, "personCategory", default="")), "mode": mode, "type": typ,
                    "qty": _num(_pick(r, "secAcq", "secQty")), "val": _num(_pick(r, "secVal", "value")),
                    "date": pd.to_datetime(_pick(r, "acqfromDt", "date", "intimDt"), errors="coerce", dayfirst=True),
                    "after_pct": _num(_pick(r, "afterAcqSharesPer", "afterAcqSharesNo"))})
    df = pd.DataFrame(out)
    df = df[df["symbol"] != ""].drop_duplicates(["symbol", "who", "date", "qty", "type"])
    df["market"] = df["mode"].str.contains("market") & ~df["mode"].str.contains("off")
    df["buy"] = df["type"].str.contains("buy|acqui|purchase")
    df["sell"] = df["type"].str.contains("sell|sale|dispos")
    df["insider"] = df["cat"].str.contains(INSIDER_CAT)
    return df, {"status": "ok", "rows": int(len(df))}


def insider_features(df: pd.DataFrame) -> dict[str, dict]:
    if df is None or df.empty:
        return {}
    out = {}
    m = df[df["market"] & df["insider"]]
    for sym, g in m.groupby("symbol"):
        b, s = g[g["buy"]], g[g["sell"]]
        out[sym] = {"buyers": int(b["who"].nunique()), "buy_inr": float(b["val"].sum(skipna=True)),
                    "sellers": int(s["who"].nunique()), "sell_inr": float(s["val"].sum(skipna=True)),
                    "promoter_buy": bool(b["cat"].str.contains("promoter", case=False).any()),
                    "who": "; ".join(b.sort_values("val", ascending=False)["who"].unique()[:4])[:150],
                    "last": str(g["date"].max().date()) if g["date"].notna().any() else None,
                    "rows": [{"date": str(r.date.date()) if pd.notna(r.date) else None, "who": r.who, "cat": r.cat[:30],
                              "type": r.type[:20], "mode": r.mode[:24], "qty": r.qty, "val": r.val}
                             for r in g.sort_values("date", ascending=False).head(10).itertuples()]}
    return out


def sast(sess: NSE, days: int = 60) -> tuple[dict[str, list], dict]:
    end = now_ist().date()
    j = sess.api(f"corporate-sast-reg29?index=equities&from_date={end - timedelta(days=days):%d-%m-%Y}&to_date={end:%d-%m-%Y}")
    rows = (j or {}).get("data") if isinstance(j, dict) else (j if isinstance(j, list) else None)
    if not rows:
        return {}, {"status": "failed"}
    out: dict[str, list] = {}
    for r in rows:
        sym = str(_pick(r, "symbol", default="")).strip()
        if not sym:
            continue
        out.setdefault(sym, []).append({"date": str(_pick(r, "date", "timestamp", "acqSaleDate", default=""))[:11],
                                        "acquirer": str(_pick(r, "acquirerName", "acqName", default=""))[:70],
                                        "type": str(_pick(r, "acqSaleType", "acquisitionSale", "type", default=""))[:20],
                                        "promoter": str(_pick(r, "promoterType", "isPromoter", default=""))[:20],
                                        "after_pct": _num(_pick(r, "totAcqShare", "afterAcqSharesPer", "totalSharesAfter"))})
    return out, {"status": "ok", "symbols": len(out)}


# ---------------------------------------------------------------- shareholding pattern + promoter pledge (shortlist only)


def _shp_row(r: dict) -> dict:
    return {"date": str(_pick(r, "date", "asOnDate", "quarter", default=""))[:11],
            "promoter": _num(_pick(r, "pr_and_prgrp", "promoterAndPromoterGroup", "promoter")),
            "public": _num(_pick(r, "public_val", "public"))}


def holdings(sess: NSE, symbols: list[str], budget_s: float = 420) -> tuple[dict[str, dict], dict]:
    t0, out, ok = time.time(), {}, 0
    for sym in symbols:
        if time.time() - t0 > budget_s or (sess.fail > 25 and ok == 0):
            break
        rec: dict = {}
        j = sess.api(f"corporate-share-holdings-master?index=equities&symbol={requests.utils.quote(sym)}", tries=2)
        if isinstance(j, list) and j:
            q = [x for x in (_shp_row(r) for r in j) if np.isfinite(x["promoter"] or np.nan)]
            if q:
                rec["promoter_pct"] = q[0]["promoter"]
                rec["promoter_chg"] = (q[0]["promoter"] - q[1]["promoter"]) if len(q) > 1 else None
                rec["quarters"] = q[:6]
        j = sess.api(f"corporate-pledgedata?index=equities&symbol={requests.utils.quote(sym)}", tries=2)
        rows = (j or {}).get("data") if isinstance(j, dict) else (j if isinstance(j, list) else None)
        if rows:
            p = [{"date": str(_pick(r, "shp", "date", default=""))[:11],
                  "pledged_pct_of_promoter": _num(_pick(r, "percPromoterShares", "perPromoterShares", "pledgedPromoter")),
                  "pledged_pct_total": _num(_pick(r, "percTotalShares", "perTotalShares"))} for r in rows[:4]]
            rec["pledge"] = p
            rec["pledged_pct"] = p[0]["pledged_pct_of_promoter"]
            rec["pledge_chg"] = (p[0]["pledged_pct_of_promoter"] - p[1]["pledged_pct_of_promoter"]) if len(p) > 1 else None
        if rec:
            out[sym] = rec; ok += 1
        time.sleep(0.35)
    return out, {"status": "ok" if ok else "failed", "symbols": ok, "requested": len(symbols), "secs": round(time.time() - t0)}
