"""Offline fakes in NSE's real file / API formats, so the whole pipeline runs without network."""
from __future__ import annotations

import io
import zipfile

import numpy as np
import pandas as pd

SYMS = [f"STK{i:03d}" for i in range(140)] + ["M&M", "BAJAJ-AUTO"]
INDS = ["Financial Services", "Information Technology", "Capital Goods", "Healthcare", "Automobile and Auto Components",
        "Fast Moving Consumer Goods", "Metals & Mining", "Chemicals"]
DAYS = pd.bdate_range(end=pd.Timestamp.today().normalize() - pd.Timedelta(days=1), periods=760)
rng = np.random.default_rng(7)


def _paths():
    out = {}
    for k, s in enumerate(SYMS):
        drift = rng.normal(0.0004, 0.0008)
        r = rng.normal(drift, 0.02, len(DAYS))
        if k % 7 == 0:   # accumulation-like base then markup
            r[-120:-40] = rng.normal(0.0, 0.006, 80)
            r[-40:] = rng.normal(0.004, 0.012, 40)
        c = 100 * np.exp(np.cumsum(r)) * (1 + k % 5)
        o = c * (1 + rng.normal(0, 0.004, len(c)))
        h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.008, len(c))))
        lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.008, len(c))))
        v = np.abs(rng.normal(8e5, 2e5, len(c))) * (1 + (k % 3))
        out[s] = pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": v}, index=DAYS)
    nifty = 20000 * np.exp(np.cumsum(rng.normal(0.0005, 0.009, len(DAYS))))
    for sym, scale in [("^CRSLDX", 1), ("^NSEI", 1.1), ("^NSEBANK", 2.4), ("^CNXSC", 0.8), ("^CNXIT", 1.7)]:
        c = nifty * scale
        out[sym] = pd.DataFrame({"Open": c * 0.999, "High": c * 1.005, "Low": c * 0.995, "Close": c, "Volume": 0}, index=DAYS)
    vix = 14 + np.abs(np.cumsum(rng.normal(0, 0.3, len(DAYS)))) % 10
    out["^INDIAVIX"] = pd.DataFrame({"Open": vix, "High": vix, "Low": vix, "Close": vix, "Volume": 0}, index=DAYS)
    return out


PATHS = _paths()


def fake_download(tickers, period, chunk=100, pause=0.0):
    rows = []
    n = 25 if period == "1mo" else len(DAYS)
    for t in tickers:
        s = t[:-3] if t.endswith(".NS") else t
        if s not in PATHS:
            continue
        d = PATHS[s].iloc[-n:].copy()
        d["ticker"] = t
        d["date"] = d.index
        rows.append(d.reset_index(drop=True))
    if not rows:
        return pd.DataFrame(columns=["date", "ticker", "Open", "High", "Low", "Close", "Volume"])
    return pd.concat(rows, ignore_index=True)[["date", "ticker", "Open", "High", "Low", "Close", "Volume"]]


def fake_csv(url: str) -> pd.DataFrame:
    if url.endswith("EQUITY_L.csv"):
        return pd.DataFrame({"SYMBOL": SYMS + ["SMEX"], "NAME OF COMPANY": [f"{s} Limited" for s in SYMS] + ["Sme"],
                             "SERIES": ["EQ"] * len(SYMS) + ["SM"], "DATE OF LISTING": "01-JAN-2000", "PAID UP VALUE": 10,
                             "MARKET LOT": 1, "ISIN NUMBER": "INE000000000", "FACE VALUE": 10})
    if "totalmarket" in url or "nifty500" in url:
        return pd.DataFrame({"Company Name": SYMS[:120], "Industry": [INDS[i % len(INDS)] for i in range(120)], "Symbol": SYMS[:120],
                             "Series": "EQ", "ISIN Code": "x"})
    if "nifty100" in url:
        return pd.DataFrame({"Symbol": SYMS[:20]})
    if "midcap150" in url:
        return pd.DataFrame({"Symbol": SYMS[20:50]})
    if "smallcap250" in url:
        return pd.DataFrame({"Symbol": SYMS[50:100]})
    raise RuntimeError("404 " + url)


def _deliv_csv(day: pd.Timestamp) -> bytes:
    i = DAYS.get_indexer([day])[0]
    if i < 1:
        return None
    lines = ["SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, "
             "TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER"]
    for k, s in enumerate(SYMS):
        p = PATHS[s]
        c, pc, v = p["Close"].iloc[i], p["Close"].iloc[i - 1], p["Volume"].iloc[i]
        dp = 35 + 25 * (k % 7 == 0 and i > len(DAYS) - 8) + rng.normal(0, 5)
        lines.append(f"{s}, EQ, {day:%d-%b-%Y}, {pc:.2f}, {c:.2f}, {c:.2f}, {c:.2f}, {c:.2f}, {c:.2f}, {c:.2f}, "
                     f"{int(v)}, {v * c / 1e5:.2f}, {int(v / 50)}, {int(v * dp / 100)}, {dp:.2f}")
    lines.append("XYZ, BL, 01-Jan-2026, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, -, -")
    return ("\n".join(lines) + "\n").encode()


def _fo_zip(day: pd.Timestamp) -> bytes:
    i = DAYS.get_indexer([day])[0]
    cols = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,"
            "FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,"
            "TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4")
    lines = [cols]
    exp = (day + pd.Timedelta(days=20)).strftime("%Y-%m-%d")
    for k, s in enumerate(SYMS[:60] + ["NIFTY"]):
        tp, otp = ("IDF", "IDO") if s == "NIFTY" else ("STF", "STO")
        c = 22000.0 if s == "NIFTY" else PATHS[s]["Close"].iloc[i]
        oi = 1e6 * (1 + 0.12 * (len(DAYS) - i) * (-1 if k % 2 else 1) / 5)
        lines.append(f"{day:%Y-%m-%d},{day:%Y-%m-%d},FO,NSE,{tp},1,,{s},,{exp},{exp},,,{s}FUT,{c},{c},{c},{c},{c},{c},{c},{c},{int(oi)},0,100,1,1,F1,1,,,,,")
        lines.append(f"{day:%Y-%m-%d},{day:%Y-%m-%d},FO,NSE,{otp},2,,{s},,{exp},{exp},{c:.0f},CE,{s}CE,1,1,1,1,1,1,{c},1,{int(oi * 2)},0,10,1,1,F1,1,,,,,")
        lines.append(f"{day:%Y-%m-%d},{day:%Y-%m-%d},FO,NSE,{otp},3,,{s},,{exp},{exp},{c:.0f},PE,{s}PE,1,1,1,1,1,1,{c},1,{int(oi * 1.5)},0,10,1,1,F1,1,,,,,")
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(f"BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv", "\n".join(lines) + "\n")
    return b.getvalue()


def _poi(day: pd.Timestamp) -> bytes:
    t = (f"\"Participant wise Open Interest (no. of contracts) in Equity Derivatives as on {day:%b %d, %Y}\"\n"
         "Client Type,Future Index Long,Future Index Short,Future Stock Long,Future Stock Short\t,Option Index Call Long,"
         "Option Index Put Long,Option Index Call Short,Option Index Put Short,Option Stock Call Long,Option Stock Put Long,"
         "Option Stock Call Short,Option Stock Put Short,Total Long Contracts\t,Total Short Contracts\n")
    for who, a, b in [("Client", 200000, 150000), ("DII", 50000, 90000), ("FII", 60000, 140000), ("Pro", 40000, 30000), ("TOTAL", 1, 1)]:
        t += f"{who},{a},{b},1000,900,1,1,1,1,1,1,1,1,1,1\n"
    return t.encode()


class FakeNSE:
    def __init__(self):
        self.warm, self.calls, self.fail = True, 0, 0

    def file(self, url, tries=3):
        import re
        if "sec_bhavdata_full_" in url:
            d = pd.to_datetime(re.search(r"_(\d{8})\.csv", url).group(1), format="%d%m%Y")
            return _deliv_csv(d) if d in DAYS else None
        if "BhavCopy_NSE_FO" in url:
            d = pd.to_datetime(re.search(r"_(\d{8})_F_", url).group(1), format="%Y%m%d")
            return _fo_zip(d) if d in DAYS else None
        if "fao_participant_oi_" in url:
            d = pd.to_datetime(re.search(r"_(\d{8})\.csv", url).group(1), format="%d%m%Y")
            return _poi(d) if d in DAYS else None
        if url.endswith("bulk.csv"):
            return (b"Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks\n"
                    + f"{DAYS[-1]:%d-%b-%Y},STK007,Stk7,HDFC MUTUAL FUND,BUY,500000,250.5,-\n".encode())
        return None

    def api(self, path, tries=3):
        last = DAYS[-1]
        if path.startswith("historical/bulk-deals"):
            return {"data": [
                {"BD_DT_DATE": f"{last:%d-%b-%Y}", "BD_SYMBOL": "STK007", "BD_SCRIP_NAME": "x", "BD_CLIENT_NAME": "SBI MUTUAL FUND", "BD_BUY_SELL": "BUY", "BD_QTY_TRD": 900000, "BD_TP_WATP": 300.1, "BD_REMARKS": "-"},
                {"BD_DT_DATE": f"{last:%d-%b-%Y}", "BD_SYMBOL": "STK007", "BD_SCRIP_NAME": "x", "BD_CLIENT_NAME": "GOLDMAN SACHS (SINGAPORE) PTE", "BD_BUY_SELL": "BUY", "BD_QTY_TRD": 400000, "BD_TP_WATP": 301.0, "BD_REMARKS": "-"},
                {"BD_DT_DATE": f"{last:%d-%b-%Y}", "BD_SYMBOL": "STK014", "BD_SCRIP_NAME": "x", "BD_CLIENT_NAME": "GRAVITON RESEARCH CAPITAL LLP", "BD_BUY_SELL": "BUY", "BD_QTY_TRD": 800000, "BD_TP_WATP": 50, "BD_REMARKS": "-"},
                {"BD_DT_DATE": f"{last:%d-%b-%Y}", "BD_SYMBOL": "STK014", "BD_SCRIP_NAME": "x", "BD_CLIENT_NAME": "GRAVITON RESEARCH CAPITAL LLP", "BD_BUY_SELL": "SELL", "BD_QTY_TRD": 790000, "BD_TP_WATP": 50.1, "BD_REMARKS": "-"}]}
        if path.startswith("historical/block-deals"):
            return {"data": []}
        if path.startswith("fiidiiTradeReact"):
            return [{"category": "DII **", "date": f"{last:%d-%b-%Y}", "buyValue": "15000.5", "sellValue": "12000.1", "netValue": "3000.4"},
                    {"category": "FII/FPI *", "date": f"{last:%d-%b-%Y}", "buyValue": "11000", "sellValue": "13500", "netValue": "-2500"}]
        if path.startswith("corporates-pit"):
            return {"data": [{"symbol": "STK021", "company": "x", "acqName": "Promoter Family Trust", "personCategory": "Promoter Group",
                              "secAcq": "100000", "secVal": "25000000", "tdpTransactionType": "Buy", "acqMode": "Market Purchase",
                              "acqfromDt": f"{last:%d-%b-%Y}"},
                             {"symbol": "STK021", "company": "x", "acqName": "A Director", "personCategory": "Director",
                              "secAcq": "5000", "secVal": "1250000", "tdpTransactionType": "Buy", "acqMode": "Market Purchase",
                              "acqfromDt": f"{last:%d-%b-%Y}"}]}
        if path.startswith("corporate-sast-reg29"):
            return {"data": [{"symbol": "STK028", "acquirerName": "Some Capital Fund", "acqSaleType": "Acquisition", "promoterType": "Non-Promoter",
                              "totAcqShare": "5.2", "date": f"{last:%d-%b-%Y}"}]}
        if path.startswith("corporate-share-holdings-master"):
            return [{"date": "30-SEP-2026", "pr_and_prgrp": "55.10", "public_val": "44.90"}, {"date": "30-JUN-2026", "pr_and_prgrp": "53.90", "public_val": "46.10"}]
        if path.startswith("corporate-pledgedata"):
            return {"data": [{"shp": "30-Sep-2026", "percPromoterShares": "4.5", "percTotalShares": "2.4"},
                             {"shp": "30-Jun-2026", "percPromoterShares": "12.0", "percTotalShares": "6.4"}]}
        return None
