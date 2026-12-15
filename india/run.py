"""SMI India - orchestrates a full NSE scan -> web/data/*.json. Partial failures degrade gracefully (runlog.json).

Same engine as the US SMI (signals / ML downside model / early tier / backtest), India inputs:
  benchmark Nifty 500 (^CRSLDX), India VIX, NSE universe, delivery %, bulk/block deals, FII/DII, participant OI,
  F&O OI buildup, SEBI PIT insider trades, SAST, promoter holding + pledge.
Rule fixes vs US (chosen per run from India's own backtest, see choose_rules):
  1. ACCUMULATE score band capped (55 <= acc < 60) - US backtest showed 60+ under-performing.
  2. Regime gate: no NEW accumulate calls unless Nifty 500 > 50/200-DMA and >= 45% of liquid stocks > 50-DMA.
Backtest results are written behind the login (data/_private/) and are NOT shown on the dashboard.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import traceback
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import backtest, early as earlymod, history, ml as ml1, nse, signals, universe
from .prices import _download, drop_incomplete_session, load_prices, to_panels
from .util import IST, OUT, RunLog, log, num, setup_logging, write_json

BENCH_MAIN = "^CRSLDX"          # Nifty 500
INDICES = {"^NSEI": "Nifty 50", "^CRSLDX": "Nifty 500", "^NSEBANK": "Bank Nifty", "^CNXIT": "Nifty IT",
           "^NSMIDCP": "Nifty Next 50", "NIFTY_MIDCAP_100.NS": "Nifty Midcap 100", "^CNXSC": "Nifty Smallcap 100",
           "^CNXAUTO": "Nifty Auto", "^CNXFMCG": "Nifty FMCG", "^CNXPHARMA": "Nifty Pharma", "^CNXMETAL": "Nifty Metal",
           "^CNXREALTY": "Nifty Realty", "^CNXENERGY": "Nifty Energy", "^CNXPSUBANK": "Nifty PSU Bank", "^INDIAVIX": "India VIX"}
VIX = "^INDIAVIX"
PHASE_NAMES = {0: "Markdown", 1: "Distribution", 2: "Confirmed accumulation", 3: "Late accumulation",
               4: "Early accumulation", 5: "Markup", 6: "No clear phase"}
LBL_EARLY = "EARLY ACCUMULATION OPPORTUNITY DETECTED"
LBL_WAIT = "DO NOT ACCUMULATE NOW. WAIT FOR A BETTER PRICE OR CONFIRMATION."
LBL_HOLD = "DO NOT SELL YET. UPSIDE POTENTIAL REMAINS."
PDD_MAX, PDD_STRONG = 0.50, 0.35
MIN_PRICE, MIN_TURNOVER = 20.0, 3e7          # Rs 20 and Rs 3 crore median daily traded value
PRIV = "_private"


def _safe(rl: RunLog, name: str, fn, *a, default=None, **k):
    t = time.time()
    try:
        return fn(*a, **k)
    except Exception as e:  # noqa: BLE001
        rl.step(name, "failed", f"{type(e).__name__}: {e}"[:300])
        log.debug(traceback.format_exc())
        return default
    finally:
        log.info("%s took %.1fs", name, time.time() - t)


def choose_rules(bt: dict | None, prev: dict | None) -> dict:
    """Live rule set: 'fixed' (score cap + regime gate) unless India's own backtest shows it clearly worse."""
    base = {"set": "fixed", "acc_cap": backtest.ACC_CAP, "regime_gate": True, "why": "default (fixes from the US backtest)"}
    if not bt:
        return prev or base
    ls = bt.get("ledger_stats", {})
    f, o = ls.get("ACCUMULATE (fixed) | next open | all", {}), ls.get("ACCUMULATE (tech) | next open | all", {})
    fa, oa = f.get("avg_return"), o.get("avg_return")
    rec = {"fixed_trades": f.get("closed"), "fixed_avg": fa, "fixed_win": f.get("win_rate"),
           "orig_trades": o.get("closed"), "orig_avg": oa, "orig_win": o.get("win_rate")}
    if (f.get("closed") or 0) < 30 or fa is None or oa is None:
        return {**base, **rec, "why": "fixed (too few India trades to override the default)"}
    if fa < oa - 0.005:
        return {"set": "original", "acc_cap": None, "regime_gate": False, **rec,
                "why": "original (India backtest: fixed rules returned less per trade)"}
    return {**base, **rec, "why": "fixed (India backtest confirms)"}


def market_regime(bc: pd.DataFrame, P: dict, S: dict, idx, fii: list, poi: dict, fo_idx: dict) -> dict:
    out: dict = {}
    ser = lambda s: bc[s].dropna() if s in bc else pd.Series(dtype=float)  # noqa: E731
    idxs = {}
    for sym, nm in INDICES.items():
        s = ser(sym)
        if len(s) < 60:
            continue
        idxs[sym] = {"name": nm, "last": float(s.iloc[-1]), "d1": float(s.iloc[-1] / s.iloc[-2] - 1),
                     "d5": float(s.iloc[-1] / s.iloc[-6] - 1), "d21": float(s.iloc[-1] / s.iloc[-22] - 1),
                     "d63": float(s.iloc[-1] / s.iloc[-64] - 1) if len(s) > 64 else None,
                     "above50": bool(s.iloc[-1] > s.rolling(50).mean().iloc[-1]),
                     "above200": bool(s.iloc[-1] > s.rolling(200).mean().iloc[-1]) if len(s) > 200 else None,
                     "spark": [round(float(x), 2) for x in s.iloc[-120:].values]}
    out["indices"] = idxs
    C = P["C"]
    a50 = (C > S["sma50"]).sum(axis=1) / C.notna().sum(axis=1)
    a200 = (C > S["sma200"]).sum(axis=1) / S["sma200"].notna().sum(axis=1).replace(0, np.nan)
    adv = (C > C.shift(1)).sum(axis=1); dec = (C < C.shift(1)).sum(axis=1)
    adl = (adv - dec).cumsum()
    n = 260
    out["breadth"] = {"pct_above50": float(a50.iloc[-1]), "pct_above200": float(a200.iloc[-1]),
                      "adv": int(adv.iloc[-1]), "dec": int(dec.iloc[-1]),
                      "series": [[str(d.date()), round(float(x), 4), round(float(y), 4) if np.isfinite(y) else None, int(z)]
                                 for d, x, y, z in zip(idx[-n:], a50.iloc[-n:], a200.iloc[-n:], adl.iloc[-n:])],
                      "new_highs": int((C.iloc[-1] >= S["hi252"].iloc[-1] * 0.995).sum()),
                      "new_lows": int((C.iloc[-1] <= S["lo252"].iloc[-1] * 1.005).sum())}
    accN = S["phase"].isin([2, 3, 4]).sum(axis=1); distN = S["phase"].isin([0, 1]).sum(axis=1)
    out["acc_dist_series"] = [[str(d.date()), int(a), int(b)] for d, a, b in zip(idx[-n:], accN.iloc[-n:], distN.iloc[-n:])]
    b = ser(BENCH_MAIN)
    if len(b) < 210:
        b = ser("^NSEI")
    lab, why = "Sideways / choppy", []
    vix = float(ser(VIX).iloc[-1]) if len(ser(VIX)) else None
    if len(b) > 200:
        b200 = b.rolling(200).mean().iloc[-1]; b50 = b.rolling(50).mean()
        up = b.iloc[-1] > b200 and b50.iloc[-1] > b50.iloc[-10]
        down = b.iloc[-1] < b200 and b50.iloc[-1] < b50.iloc[-10]
        why.append(f"Nifty 500 {'above' if b.iloc[-1] > b200 else 'below'} 200DMA; 50DMA {'rising' if b50.iloc[-1] > b50.iloc[-10] else 'falling'}")
        if vix is not None:
            why.append(f"India VIX {vix:.1f}")
        why.append(f"Breadth: {a50.iloc[-1]:.0%} of liquid NSE stocks above 50DMA, {a200.iloc[-1]:.0%} above 200DMA")
        sc = idxs.get("^CNXSC", {}).get("d21"); n50 = idxs.get("^NSEI", {}).get("d21")
        if sc is not None and n50 is not None:
            why.append(f"Smallcap 100 vs Nifty 50 (21d): {sc - n50:+.1%}")
        if vix is not None and vix >= 22:
            lab = "High-volatility"
        elif up and a50.iloc[-1] > 0.5:
            lab = "Risk-on"
        elif up:
            lab = "Bullish trend"
        elif down and a50.iloc[-1] < 0.4:
            lab = "Risk-off"
        elif down:
            lab = "Bearish trend"
        b50v = b.rolling(50).mean().iloc[-1]
        out["gate_ok"] = bool(b.iloc[-1] > b50v and b.iloc[-1] > b200 and a50.iloc[-1] >= 0.45)
    else:
        out["gate_ok"] = False
    if fii:
        last = fii[-1]
        f5 = sum((x.get("FII") or 0) for x in fii[-5:]); d5 = sum((x.get("DII") or 0) for x in fii[-5:])
        why.append(f"FII net {last.get('FII', 0):+,.0f} cr / DII {last.get('DII', 0):+,.0f} cr on {last['date']} (5-day: FII {f5:+,.0f}, DII {d5:+,.0f})")
    if poi.get("FII"):
        why.append(f"FII index-futures long share {poi['FII']['idx_fut_long_pct']:.0%}")
    out["label"], out["why"], out["vix"] = lab, why, vix
    out["fii_dii"] = fii
    out["participant_oi"] = poi
    out["index_oi"] = {k: v for k, v in fo_idx.items() if k in ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY")}
    out["guidance"] = {"Risk-on": "Normal accumulation thresholds.", "Bullish trend": "Normal thresholds; favour leaders with RS.",
                       "Sideways / choppy": "Be selective; prefer tight bases with upside vs ML-downside >= 2:1.",
                       "Bearish trend": "Regime gate closed: no new ACCUMULATE calls; watch early-tier names only.",
                       "Risk-off": "Regime gate closed: defensive, no new ACCUMULATE calls.",
                       "High-volatility": "Smaller size; downside probabilities run higher."}[lab]
    return out


def flow_score(t: str, c: float, dl: pd.DataFrame, dealf: dict, insf: dict, sastd: dict, hold: dict, fo: pd.DataFrame,
               absorb: list, gaps: list, ret20: float) -> tuple[float, list[dict]]:
    """0-100 'smart-money footprint' score from NSE flows (India equivalent of the US whale score)."""
    sym = t[:-3] if t.endswith(".NS") else t
    sc, ev = 0.0, []
    if not dl.empty and sym in dl.index:
        r = dl.loc[sym]
        pts = 0
        if num(r["deliv_ratio"], 0) >= 1.3 and num(r["ret5"], 0) > 0:
            pts += 15
        if num(r["acc_deliv_days10"], 0) >= 3:
            pts += 10
        if num(r["dist_deliv_days10"], 0) >= 3:
            pts -= 10
        if num(r["ats_ratio"], 0) >= 1.3:
            pts += 5
        sc += pts
        ev.append({"type": "Delivery %", "date": None, "source": "NSE sec_bhavdata_full", "delay": "EOD",
                   "text": f"delivery {num(r['deliv_pct'], 0):.0f}% today, 5d avg {num(r['deliv_pct5'], 0):.0f}% vs 20d {num(r['deliv_pct20'], 0):.0f}% "
                           f"({num(r['deliv_ratio'], 0):.2f}x); high-delivery up days (10d) {int(num(r['acc_deliv_days10'], 0))}, down days {int(num(r['dist_deliv_days10'], 0))}; "
                           f"avg trade size {num(r['ats_ratio'], 0):.2f}x", "points": pts})
    d = dealf.get(sym)
    if d:
        pts = (25 if d["inst_buyers"] >= 2 else 15 if d["inst_buyers"] == 1 else 0) + (10 if d["block_buy"] else 0)
        if d["inst_sellers"] >= 1 and d["inst_net_inr"] < 0:
            pts -= 10
        sc += min(pts, 30)
        ev.append({"type": "Bulk / block deals", "date": d["last"], "source": "NSE bulk & block deals", "delay": "same evening",
                   "text": f"30d institutional net {d['inst_net_inr'] / 1e7:+,.1f} cr; buyers: {d['buyers'] or '-'}; sellers: {d['sellers'] or '-'} "
                           f"(HFT/prop churn removed)", "points": pts})
    ia = insf.get(sym)
    if ia:
        pts = 20 if (ia["buyers"] >= 2 or (ia["promoter_buy"] and ia["buy_inr"] >= 1e7)) else (10 if ia["buyers"] == 1 else 0)
        if ia["sell_inr"] > 5e7 and ia["sell_inr"] > 5 * max(ia["buy_inr"], 1):
            pts -= 10
        sc += pts
        ev.append({"type": "Insider / promoter (SEBI PIT)", "date": ia["last"], "source": "NSE corporates-pit", "delay": "filed within 2 trading days",
                   "text": f"90d market buys Rs {ia['buy_inr'] / 1e7:,.2f} cr by {ia['buyers']} ({ia['who'] or '-'}); sells Rs {ia['sell_inr'] / 1e7:,.2f} cr by {ia['sellers']}",
                   "points": pts})
    for x in (sastd.get(sym) or [])[:2]:
        prom = "promoter" in (x.get("promoter") or "").lower()
        pts = 0 if prom else 12
        sc += pts
        ev.append({"type": "SAST (substantial acquisition)", "date": x.get("date"), "source": "NSE SAST Reg 29", "delay": "within 2 working days",
                   "text": f"{x.get('acquirer')} {x.get('type') or ''} -> {x.get('after_pct') or '?'}%", "points": pts})
    h = hold.get(sym)
    if h:
        pts = 0
        ch = h.get("promoter_chg")
        if ch is not None and np.isfinite(ch):
            pts += 10 if ch >= 1 else (-10 if ch <= -2 else 0)
        pl = h.get("pledged_pct")
        if pl is not None and np.isfinite(pl) and pl >= 20:
            pts -= 10
        pc = h.get("pledge_chg")
        if pc is not None and np.isfinite(pc) and pc <= -5:
            pts += 5
        sc += pts
        ev.append({"type": "Promoter holding / pledge", "date": (h.get("quarters") or [{}])[0].get("date"), "source": "NSE shareholding pattern + pledge data",
                   "delay": "quarterly (within 21 days of quarter end)",
                   "text": f"promoter {h.get('promoter_pct', float('nan')):.2f}% ({(ch if ch is not None else float('nan')):+.2f} pp q/q); pledged {(pl if pl is not None else float('nan')):.1f}% of promoter holding",
                   "points": pts})
    if fo is not None and not fo.empty and sym in fo.index:
        r = fo.loc[sym]
        bu = r["buildup"]
        pts = {"Long buildup": 10, "Short covering": 5, "Short buildup": -10, "Long unwinding": -5}.get(bu, 0)
        sc += pts
        ev.append({"type": "F&O open interest", "date": None, "source": "NSE F&O bhavcopy", "delay": "EOD",
                   "text": f"5d futures OI {num(r['oi_chg5'], 0):+.1%} with price {num(r['px_chg5'], 0):+.1%} -> {bu or 'no clear buildup'}; PCR(OI) {num(r['pcr'], float('nan')):.2f}",
                   "points": pts})
    if absorb:
        pts = min(5 * len(absorb), 15); sc += pts
        ev.append({"type": "Absorption volume", "date": absorb[-1], "source": "OHLCV (derived)", "delay": "EOD",
                   "text": f"{len(absorb)} session(s) in 20d with >=2x volume in a narrow range closing mid/high", "points": pts})
    if gaps:
        sc += 8
        ev.append({"type": "Gap volume print", "date": gaps[-1], "source": "OHLCV (derived)", "delay": "EOD",
                   "text": f"gap-up >=3% on >=2.5x volume that held: {', '.join(gaps)}", "points": 8})
    return float(np.clip(sc, 0, 100)), ev


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-tickers", type=int, default=0)
    ap.add_argument("--light", action="store_true", default=os.environ.get("SMI_LIGHT") == "1")
    ap.add_argument("--skip-slow", action="store_true", help="skip per-symbol NSE API enrichment")
    args = ap.parse_args(argv)
    setup_logging()
    rl = RunLog()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "detail").mkdir(exist_ok=True)
    (OUT / PRIV).mkdir(exist_ok=True)

    # ---------------- 1. universe + prices
    uni, ust = universe.load_universe()
    if args.max_tickers:
        uni = uni.head(args.max_tickers)
    prev_syms = None
    try:
        prev_syms = json.load(open(OUT / "universe.json")).get("symbols")
    except Exception:  # noqa: BLE001
        pass
    udiff = universe.diff_universe(uni["yahoo"].tolist(), prev_syms)
    rl.step("universe", "ok", f"{len(uni)} NSE EQ/BE listings", **{k: v for k, v in ust.items() if k != "series"})
    long, pst = load_prices(uni["yahoo"].tolist())
    rl.step("prices", "ok" if pst["tickers_with_data"] > 0.7 * len(uni) else "partial",
            f"{pst['tickers_with_data']}/{len(uni)} tickers with OHLCV, last bar {pst['last_bar']}", **pst)
    bl = _download(list(INDICES), "5y", chunk=5, pause=1.0)
    bl, _ = drop_incomplete_session(bl)
    bc = bl.pivot(index="date", columns="ticker", values="Close").sort_index()
    bo = bl.pivot(index="date", columns="ticker", values="Open").sort_index()
    main_b = BENCH_MAIN if BENCH_MAIN in bc and bc[BENCH_MAIN].notna().sum() > 400 else "^NSEI"
    rl.step("benchmarks", "ok" if main_b in bc else "failed", f"{bc.shape[1]}/{len(INDICES)} index series; benchmark {INDICES.get(main_b)}")
    P = to_panels(long)
    del long
    idx = P["C"].index.intersection(bc.index) if main_b in bc else P["C"].index
    P = {k: v.reindex(idx) for k, v in P.items()}
    b_c, b_o = bc[main_b].reindex(idx).ffill(), bo[main_b].reindex(idx).ffill()
    C, V = P["C"], P["V"]
    tv50 = (C * V).rolling(50, min_periods=30).median()
    bars = C.notna().sum()
    last = C.iloc[-1]
    ok_now = (last >= MIN_PRICE) & (tv50.iloc[-1] >= MIN_TURNOVER) & (bars >= 150)
    keep = ok_now[ok_now].index
    filt = {"with_data": int(C.shape[1]), "price_lt_20": int((last < MIN_PRICE).sum()),
            "turnover_lt_3cr": int((tv50.iloc[-1] < MIN_TURNOVER).sum()), "history_lt_150_bars": int((bars < 150).sum()),
            "passed": int(len(keep))}
    P = {k: v[keep] for k, v in P.items()}
    liquid_pit = (P["C"] >= MIN_PRICE) & ((P["C"] * P["V"]).rolling(50, min_periods=30).median() >= MIN_TURNOVER)
    rl.step("liquidity_filter", "ok", f"{len(keep)} pass price>=Rs20, median turnover>=Rs3 cr, >=150 bars (of {filt['with_data']}: "
            f"{filt['price_lt_20']} under Rs20, {filt['turnover_lt_3cr']} low turnover, {filt['history_lt_150_bars']} short history)", **filt)
    meta_u = uni.set_index("yahoo").reindex(keep)
    # sector RS: each stock vs its NSE-industry median 63d return (equal-weight peer group)
    r63 = P["C"] / P["C"].shift(63) - 1
    sec_r63 = pd.DataFrame(index=idx, columns=keep, dtype="float32")
    for s_, cols_ in meta_u.groupby("sector").groups.items():
        cols_ = list(cols_)
        med = r63[cols_].median(axis=1) if len(cols_) >= 3 else (b_c / b_c.shift(63) - 1)
        sec_r63[cols_] = np.repeat(med.values[:, None], len(cols_), axis=1)

    # ---------------- 2. signals + ML downside model
    S = signals.compute(P, b_c, sec_r63.astype("float32"))
    rl.step("signals", "ok", f"{len(signals.ACC_WEIGHTS)} accumulation + {len(signals.DIST_WEIGHTS)} distribution components")
    vix = bc[VIX] if VIX in bc else None
    ml_oos, ml_info, ml_live, ml_prev = None, {"status": "failed"}, {}, None
    prev_ml = None
    try:
        prev_ml = json.load(open(OUT / "ml.json")) if (OUT / "ml.json").exists() else None
    except Exception:  # noqa: BLE001
        pass
    flow_hist = None
    try:
        hsess = nse.NSE()
        budget = float(os.environ.get("HIST_BUDGET", "300" if args.light else "900"))
        hst = history.backfill(hsess, P["C"].index[-int(os.environ.get("HIST_DAYS", "1100")):], budget_s=budget)
        flow_hist, finfo = history.flow_panels(P["C"].index, P["C"].columns)
        rl.step("flow_history", "ok" if finfo.get("deliv_days", 0) >= 250 else "partial",
                f"delivery {finfo.get('deliv_days')} days, F&O OI {finfo.get('fo_days')} days, participant OI {finfo.get('poi_days')} days; "
                f"backfill {hst.get('secs')}s, {hst.get('remaining')} files left", **{k: v for k, v in hst.items() if k != "secs"})
    except Exception as e:  # noqa: BLE001
        log.exception("flow history failed")
        rl.step("flow_history", "failed", str(e)[:200])
    try:
        res = ml1.run_ml(P, S, b_c, vix, liquid_pit, light=args.light, force=os.environ.get("ML_FORCE_RETRAIN") == "1",
                         prev_info=prev_ml, flow=flow_hist)
        ml_oos, ml_info, ml_live, ml_prev = res["oos"], res["info"], res["live"], res["p20_5ago"]
        ev = ml_info.get("eval", {})
        rl.step("ml_downside", "ok" if ml_info.get("status") == "ok" else "partial",
                f"model {(ml_info.get('model_choice') or {}).get('model')}; OOS P(>=10% drop 20d) AUC {(ev.get('p10_20') or {}).get('auc', float('nan')):.3f}; live model {ml_info.get('live_model', {}).get('status')}")
    except Exception as e:  # noqa: BLE001
        log.exception("ml failed")
        rl.step("ml_downside", "failed", str(e)[:300])
        if prev_ml:
            ml_info = dict(prev_ml); ml_info["stale"] = True
    write_json(OUT / "ml.json", ml_info)

    # ---------------- 3. backtest (private; picks the live rule set)
    prev_rules = None
    try:
        prev_rules = json.load(open(OUT / PRIV / "rules.json"))
    except Exception:  # noqa: BLE001
        pass
    bt = None
    if not args.light:
        bt = _safe(rl, "backtest", backtest.run, P, S, b_o, b_c, liquid_pit, meta_u["mcap_bucket"].astype(float), vix,
                   default=None, ml_oos=ml_oos, oos_start=ml_info.get("oos_start"), ind=meta_u["industry"])
    rules = choose_rules(bt, prev_rules)
    if bt:
        ledger = bt.pop("ledger", [])
        write_json(OUT / PRIV / "backtest.json", bt)
        keys = ["signal", "entry_mode", "regime", "t", "sig_date", "score", "sig_close", "entry_date", "entry", "target",
                "exit_date", "exit", "reason", "days", "ret", "mae", "mfe", "open"]
        write_json(OUT / PRIV / "trades_accumulate.json",
                   {"cols": keys, "rows": [[x.get(k) for k in keys] for x in ledger
                                            if x["signal"] in ("ACCUMULATE (fixed)", "ACCUMULATE (tech)") and x.get("regime") == "all"
                                            and x.get("entry_mode") == "next open"]})
        rl.step("backtest", "ok", "done (private)")
    write_json(OUT / PRIV / "rules.json", rules)
    rl.step("rule_set", "ok", f"live rules: {rules['set']}")

    # ---------------- 4. latest snapshot
    i = len(idx) - 1
    asof = idx[-1]
    cols = list(keep)
    snap = pd.DataFrame(index=cols)
    for k in ["acc", "dist", "t1", "t2", "breakout", "zone_c", "atr14", "sma50", "sma200", "ret63", "ret20", "rs63", "ext",
              "vol50", "hi252", "lo252", "hi40", "lo40", "rsi", "cmf20", "udr"]:
        snap[k] = S[k].iloc[i].values
    snap["phase"] = S["phase"].iloc[i].values
    snap["close"] = P["C"].iloc[i].values
    snap["chg1"] = (P["C"].iloc[i] / P["C"].iloc[i - 1] - 1).values
    snap["chg5"] = (P["C"].iloc[i] / P["C"].iloc[i - 5] - 1).values
    snap["rvol"] = (P["V"].iloc[i] / S["vol50"].iloc[i]).values
    snap["turnover"] = (P["C"] * P["V"]).iloc[-20:].mean().values
    for c in ["name", "symbol", "sector", "industry", "size", "mcap_bucket"]:
        snap[c] = meta_u[c].values
    snap["acc_prev5"] = S["acc"].iloc[i - 5].values
    Hh, Ll, Oo = P["H"], P["L"], P["O"]
    rv = P["V"] / S["vol50"]
    narrow = (Hh - Ll) <= 0.6 * S["atr14"]
    clv = ((P["C"] - Ll) - (Hh - P["C"])) / (Hh - Ll).where(Hh > Ll)
    absorb = (rv >= 2) & narrow & (clv >= 0)
    gap = (Oo / P["C"].shift(1) - 1 >= 0.03) & (rv >= 2.5) & (P["C"] >= Oo)
    last20 = idx[-20:]
    absorb_ev = {t: [str(d.date()) for d in absorb.loc[last20, t][absorb.loc[last20, t]].index] for t in cols}
    gap_ev = {t: [str(d.date()) for d in gap.loc[last20, t][gap.loc[last20, t]].index] for t in cols}

    # ---------------- 5. NSE flows
    sess = nse.NSE()
    dl, dst = _safe(rl, "nse_delivery", nse.delivery, sess, 30, default=(pd.DataFrame(), {"status": "failed"}))
    rl.step("nse_delivery", dst["status"] if dst["status"] != "failed" else "failed", json.dumps(dst))
    deals_df, dlst = _safe(rl, "nse_deals", nse.deals, sess, 30, default=(pd.DataFrame(), {"status": "failed"}))
    rl.step("nse_bulk_block_deals", "ok" if dlst.get("status") == "ok" else ("partial" if len(deals_df) else "failed"), json.dumps(dlst))
    adv_inr = pd.Series({str(meta_u.at[t, "symbol"]): float(snap.at[t, "turnover"]) for t in cols})
    dealf = nse.deal_features(deals_df, adv_inr) if len(deals_df) else {}
    fii, fst = _safe(rl, "nse_fii_dii", nse.fii_dii, sess, default=([], {"status": "failed"}))
    rl.step("nse_fii_dii", "ok" if fst.get("status") == "ok" else ("partial" if fii else "failed"), json.dumps(fst))
    poi, pst2 = _safe(rl, "nse_participant_oi", nse.participant_oi, sess, default=({}, {"status": "failed"}))
    rl.step("nse_participant_oi", pst2.get("status", "failed"), json.dumps(pst2))
    fo, fo_idx, fost = _safe(rl, "nse_fo_oi", nse.fo_oi, sess, default=(pd.DataFrame(), {}, {"status": "failed"}))
    rl.step("nse_fo_oi", fost.get("status", "failed"), json.dumps(fost))
    insd, ist_ = (pd.DataFrame(), {"status": "skipped"})
    sastd, sst = ({}, {"status": "skipped"})
    if not args.skip_slow:
        insd, ist_ = _safe(rl, "nse_insider", nse.insider_trades, sess, 90, default=(pd.DataFrame(), {"status": "failed"}))
        sastd, sst = _safe(rl, "nse_sast", nse.sast, sess, 60, default=({}, {"status": "failed"}))
    rl.step("nse_insider_pit", ist_.get("status", "failed"), json.dumps(ist_))
    rl.step("nse_sast", sst.get("status", "failed"), json.dumps(sst))
    insf = nse.insider_features(insd)

    # ---------------- 6. early events + shortlist + holdings enrichment
    early_ev, ginfo = {}, {}
    try:
        early_ev, ginfo = earlymod.early_events(P, S, b_c, meta_u["industry"])
    except Exception as e:  # noqa: BLE001
        rl.step("early_signals", "failed", str(e)[:300])
    rec_any = None
    for ev_ in early_ev.values():
        r_ = ev_.iloc[-10:].any()
        rec_any = r_ if rec_any is None else (rec_any | r_)
    s_early = []
    if rec_any is not None:
        cand = snap[rec_any.reindex(snap.index).fillna(False).values & ~snap["phase"].isin([0, 1])]
        s_early = list(cand.sort_values("acc", ascending=False).head(60).index)
    s_acc = snap[snap["phase"].isin([2, 3, 4]) | (snap["acc"] >= 50)].sort_values("acc", ascending=False).head(150).index
    s_dist = snap.sort_values("dist", ascending=False).head(40).index
    s_flow = [t for t in cols if str(meta_u.at[t, "symbol"]) in dealf or str(meta_u.at[t, "symbol"]) in insf][:60]
    shortlist = list(dict.fromkeys(list(s_acc[:90]) + s_early[:50] + s_flow + list(s_acc[90:]) + list(s_dist)))
    hold, hst = ({}, {"status": "skipped"})
    if not args.skip_slow:
        hold, hst = _safe(rl, "nse_holdings", nse.holdings, sess, [str(meta_u.at[t, "symbol"]) for t in shortlist[:220]],
                          default=({}, {"status": "failed"}))
    rl.step("nse_shareholding_pledge", hst.get("status", "failed"), json.dumps(hst))

    # ---------------- 7. flow score, regime
    whale, whale_ev = {}, {}
    for t in cols:
        whale[t], whale_ev[t] = flow_score(t, float(snap.at[t, "close"]), dl, dealf, insf, sastd, hold, fo,
                                           absorb_ev[t], gap_ev[t], float(snap.at[t, "ret20"]) if np.isfinite(snap.at[t, "ret20"]) else 0)
    rl.step("flow_scores", "ok", f"{sum(1 for v in whale.values() if v >= 25)} stocks with smart-money flow score >= 25")
    regime = market_regime(bc, P, S, idx, fii or [], poi or {}, fo_idx or {})
    risk_off = regime["label"] in ("Risk-off", "Bearish trend", "High-volatility")
    gate_closed = rules["regime_gate"] and not regime.get("gate_ok", False)

    # ---------------- 8. per-ticker decisions
    lead_ev = _safe(rl, "leader_signals", signals.leader_events, P, S, b_c, default={}) or {}
    lead_active = {}
    for k_, ev_ in lead_ev.items():
        rec = ev_.iloc[-5:]
        for t_ in rec.columns[rec.any().values]:
            last_d = rec.index[rec[t_].values][-1]
            lead_active.setdefault(t_, []).append({"k": k_, "date": str(last_d.date()), "text": signals.LEADER_TEXT[k_],
                                                   "fresh": bool(rec[t_].iloc[-3:].any())})
    try:
        groups = earlymod.group_table(ginfo, P["C"], P["L"], P["H"])
        rl.step("early_signals", "ok", f"{len(early_ev)} early patterns; {sum(g['turning'] for g in groups)} industry groups turning up")
    except Exception as e:  # noqa: BLE001
        groups = []
        rl.step("early_signals", "failed", str(e)[:300])
    early_active = {}
    for k_, ev_ in early_ev.items():
        rec = ev_.iloc[-10:]
        for t_ in rec.columns[rec.any().values]:
            last_d = rec.index[rec[t_].values][-1]
            early_active.setdefault(t_, []).append({"k": k_, "date": str(last_d.date()), "text": earlymod.EARLY_TEXT[k_],
                                                    "fresh": bool(rec[t_].iloc[-3:].any()), "source": "price/volume"})
    hi252_last = S["hi252"].iloc[-1]
    C40 = P["C"].iloc[-40:]

    def spark(tk):
        v = C40[tk].values
        lo, hi = np.nanmin(v), np.nanmax(v)
        return [int(round(99 * (x - lo) / (hi - lo))) if np.isfinite(x) and hi > lo else None for x in v]

    gate_thr, exit_thr, exit_jump = 0.30, 0.55, 0.15
    src_bt = bt
    if src_bt is None:
        try:
            src_bt = json.load(open(OUT / PRIV / "backtest.json"))
        except Exception:  # noqa: BLE001
            src_bt = {}
    try:
        if (src_bt.get("exits") or {}).get("chosen"):
            exit_thr, exit_jump = float(src_bt["exits"]["chosen"]["thr"]), src_bt["exits"]["chosen"].get("jump")
        if (src_bt.get("early_gate") or {}).get("thr"):
            gate_thr = float(src_bt["early_gate"]["thr"])
    except Exception:  # noqa: BLE001
        pass
    acc_min = 55 if rules["set"] == "fixed" else (60 if risk_off else 55)
    acc_cap = rules.get("acc_cap")
    rows, levels = [], {}
    for j, t in enumerate(cols):
        r = snap.loc[t]
        c = float(r["close"])
        if not np.isfinite(c):
            continue
        sym = str(r["symbol"])
        h_, l_, c_, v_ = (P[k][t].values[-120:] for k in "HLCV")
        vp = signals.volume_profile(c_, h_, l_, v_)
        atr = float(r["atr14"]) if np.isfinite(r["atr14"]) else c * 0.03
        lo40 = float(r["lo40"])
        center, zone_src = float(r["zone_c"]), "50d VWAP"
        if vp and lo40 <= vp["poc"] <= c:
            center, zone_src = vp["poc"], "120d volume POC"
        zl, zh = max(center - 0.35 * atr, lo40), center + 0.35 * atr
        t1, t2 = float(r["t1"]), float(r["t2"])
        sec_lo, sec_hi = lo40 - 0.25 * atr, lo40 + 0.4 * atr
        if sec_hi >= zl:
            sec_hi = zl - 0.05 * atr
        mlv = {k: (float(v.get(t)) if np.isfinite(v.get(t, np.nan)) else None) for k, v in ml_live.items()} if ml_live else {}
        pdd = mlv.get("p10_60")
        p20n = mlv.get("p10_20")
        p20o = float(ml_prev.get(t)) if ml_prev is not None and np.isfinite(ml_prev.get(t, np.nan)) else None
        jump = (p20n - p20o) if (p20n is not None and p20o is not None) else None
        exr = None
        if p20n is not None:
            exr = p20n / exit_thr
            if exit_jump and jump is not None:
                exr = max(exr, jump / exit_jump)
        dist_flag = int(r["phase"]) in (0, 1) or float(r["dist"]) >= 55
        exb = "EXIT" if (exr is not None and exr >= 1) or dist_flag else ("WATCH" if exr is not None and exr >= 0.8 else None)
        edd = -mlv["exp_mdd_60"] if mlv.get("exp_mdd_60") is not None else None
        zm = (zl + zh) / 2
        rr_now = ((t1 / c - 1) / max(edd, 0.01)) if edd is not None else None
        rr_zone = ((t1 / zm - 1) / max(edd, 0.01)) if edd is not None and zm > 0 else None
        acc, dist, ph = float(r["acc"]), float(r["dist"]), int(r["phase"])
        w = float(whale.get(t, 0))
        ext = float(r["ext"]) if np.isfinite(r["ext"]) else 0
        sma50 = float(r["sma50"]); sma200 = float(r["sma200"]) if np.isfinite(r["sma200"]) else float("nan")
        acc_ph = ph in (2, 3, 4)
        in_band = acc >= acc_min and (acc_cap is None or acc < acc_cap)
        p_ok = pdd is not None and pdd <= PDD_MAX
        reasons_extra, decision, label = None, "DO NOT ACCUMULATE", None
        base_ok = acc_ph and in_band and (rr_now or 0) >= 2 and dist < 50 and p_ok
        if base_ok and not gate_closed and pdd <= PDD_STRONG and w >= 25 and (rr_now or 0) >= 2.5 and dist < 40:
            decision = "STRONG ACCUMULATE"
        elif base_ok and not gate_closed:
            decision = "ACCUMULATE"
        elif acc_ph and acc >= 55 and dist < 55:
            decision, label = "WAIT FOR BETTER ENTRY", LBL_WAIT
            if base_ok and gate_closed:
                reasons_extra = f"Regime gate closed ({regime['label']}): Nifty 500 must be above its 50/200-DMA with >=45% breadth"
            elif acc_cap is not None and acc >= acc_cap:
                reasons_extra = f"Accumulation score {acc:.0f} is above the {acc_cap:.0f} cap (extended; backtested worse) - wait for a pullback into the zone"
            elif pdd is None:
                reasons_extra = "ML downside model unavailable for this ticker"
            elif (rr_now or 0) < 2:
                reasons_extra = f"Upside to T1 vs ML-expected drawdown {rr_now or 0:.1f}:1 (< 2:1); from the zone {rr_zone or 0:.1f}:1"
            elif not p_ok:
                reasons_extra = f"ML downside too high: P(>=10% drawdown in 60 sessions) {pdd:.0%} > {PDD_MAX:.0%}"
            else:
                reasons_extra = "Distribution does not confirm yet"
        elif ph == 0 and dist >= 35:
            decision = "SELL / EXIT"
        elif ph == 1 or (ext > 0.30 and dist >= 35):
            decision = "PARTIAL PROFIT BOOKING"
        elif (ph == 5 or (c > sma50 and sma50 > sma200 and acc >= 50)) and dist < 45 and t1 > c * 1.05:
            decision, label = "HOLD / DO NOT SELL YET", LBL_HOLD
        elif np.isfinite(sma200) and c > sma200 and dist < 55:
            decision = "HOLD"
        la = lead_active.get(t, [])
        ea = list(early_active.get(t, []))
        # live-only India early evidence
        dlr = dl.loc[sym] if not dl.empty and sym in dl.index else None
        if dlr is not None and num(dlr["deliv_ratio"], 0) >= 1.4 and num(dlr["acc_deliv_days10"], 0) >= 2 and abs(num(r["ret20"], 0)) < 0.08:
            ea.append({"k": "DELIVERY_SURGE_IN_BASE", "date": str(asof.date()), "fresh": True, "source": "NSE delivery data (live only)",
                       "text": f"Delivery % surging in a flat base: 5d {num(dlr['deliv_pct5'], 0):.0f}% vs 20d {num(dlr['deliv_pct20'], 0):.0f}%"})
        ia_ = insf.get(sym) or {}
        dd52 = c / float(hi252_last[t]) - 1 if np.isfinite(hi252_last[t]) and hi252_last[t] > 0 else 0
        if ia_ and (ia_.get("buyers", 0) >= 2 or ia_.get("promoter_buy")) and dd52 <= -0.25:
            ea.append({"k": "PROMOTER_INSIDER_BUY_AFTER_DRAWDOWN", "date": ia_.get("last"), "fresh": True, "source": "SEBI PIT disclosures (live only)",
                       "text": f"Promoter/insider market buying (Rs {ia_['buy_inr'] / 1e7:,.2f} cr, 90d) with price {dd52:.0%} below its 52-week high"})
        df_ = dealf.get(sym) or {}
        if df_.get("inst_buyers", 0) >= 1 and (df_.get("inst_net_inr") or 0) > 0:
            ea.append({"k": "INSTITUTIONAL_BULK_BLOCK_BUY", "date": df_.get("last"), "fresh": True, "source": "NSE bulk/block deals (live only)",
                       "text": f"Institutional net buying in bulk/block deals: {df_.get('buyers')}"})
        if fo is not None and not fo.empty and sym in fo.index and fo.at[sym, "buildup"] == "Long buildup" and acc_ph:
            ea.append({"k": "FNO_LONG_BUILDUP", "date": str(asof.date()), "fresh": True, "source": "NSE F&O bhavcopy (live only)",
                       "text": f"Futures long buildup over 5 sessions: OI {num(fo.at[sym, 'oi_chg5'], 0):+.0%}, price {num(fo.at[sym, 'px_chg5'], 0):+.1%}"})
        if decision not in ("STRONG ACCUMULATE", "ACCUMULATE") and any(x["fresh"] for x in la) and (rr_now or 0) >= 2 \
                and p_ok and dist < 50 and not gate_closed:
            decision, label = "ACCUMULATE", None
            reasons_extra = "Leader setup: " + "; ".join(x["text"] for x in la if x["fresh"])
        tier = None
        p20 = mlv.get("p10_20")
        hd = hold.get(sym) or {}
        gates = [{"k": "ML P(>=10% drop in 20d)", "ok": (p20 is not None and p20 < gate_thr), "hard": True,
                  "v": f"{p20:.0%} vs < {gate_thr:.0%}" if p20 is not None else "n/a"},
                 {"k": "Upside / ML-downside >= 2", "ok": (rr_now or 0) >= 2, "hard": True, "v": f"{rr_now:.1f}:1" if rr_now else "n/a"},
                 {"k": "No distribution flag", "ok": ph not in (0, 1) and dist < 50, "hard": True, "v": f"dist {dist:.0f}, {PHASE_NAMES[ph]}"},
                 {"k": "Regime not risk-off", "ok": not risk_off, "hard": True, "v": regime["label"]}]
        pl = hd.get("pledged_pct")
        if pl is not None and np.isfinite(pl):
            gates.append({"k": "Promoter pledge < 20%", "ok": pl < 20, "hard": True, "v": f"{pl:.1f}% pledged"})
        else:
            gates.append({"k": "Promoter pledge < 20%", "ok": None, "hard": False, "v": "not checked"})
        if dlr is not None:
            gates.append({"k": "No high-delivery selling", "ok": num(dlr["dist_deliv_days10"], 0) < 3, "hard": False,
                          "v": f"{int(num(dlr['dist_deliv_days10'], 0))} high-delivery down days (10d)"})
        starter_ok = all(g["ok"] for g in gates if g["hard"])
        if decision not in ("STRONG ACCUMULATE", "ACCUMULATE") and any(x["fresh"] for x in ea) and starter_ok and p_ok:
            decision, label, tier = "ACCUMULATE", LBL_EARLY, "EARLY"
            reasons_extra = "Early tier (starter tranche only): " + "; ".join(x["text"] for x in ea if x["fresh"])[:400]
        elif decision in ("STRONG ACCUMULATE", "ACCUMULATE"):
            tier = "CONFIRMED"
        if decision in ("STRONG ACCUMULATE", "ACCUMULATE") and ph == 4:
            label = LBL_EARLY
        if decision == "DO NOT ACCUMULATE" and acc < acc_min:
            label = LBL_WAIT if acc >= 45 else None
        if tier == "EARLY":
            holder = "STARTER 25% / LADDER"
        elif decision in ("STRONG ACCUMULATE", "ACCUMULATE"):
            holder = "ADD" if zl <= c <= zh * 1.01 else "HOLD"
        elif decision in ("SELL / EXIT", "PARTIAL PROFIT BOOKING", "HOLD / DO NOT SELL YET", "HOLD"):
            holder = decision
        else:
            holder = "HOLD" if np.isfinite(sma200) and c > sma200 and dist < 50 else "REDUCE / REVIEW"
        comps = {k: float(S[k].iat[i, j]) for k in signals.ACC_WEIGHTS}
        dcomps = {k: float(S[k].iat[i, j]) for k in signals.DIST_WEIGHTS}
        top_a = sorted(comps.items(), key=lambda x: -x[1] * signals.ACC_WEIGHTS[x[0]])[:4]
        reasons = [signals.COMPONENT_TEXT[k] for k, v in top_a if v >= 0.5]
        if reasons_extra:
            reasons.append(reasons_extra)
        if w >= 20:
            reasons.append(f"Smart-money flow score {w:.0f}")
        composite = 0.60 * acc + 0.25 * w + 10 * min(max((rr_now or 0) - 1, 0), 2) / 2
        if pdd is not None:
            composite -= 25 * max(pdd - 0.30, 0)
        pu60 = mlv.get("u60")
        if pu60 is not None:
            composite += 40 * (pu60 - 0.10)
        composite -= 0.25 * max(dist - 40, 0)
        fo_r = fo.loc[sym] if fo is not None and not fo.empty and sym in fo.index else None
        row = {"t": sym, "n": str(r["name"])[:60], "sec": r["sector"], "sz": r["size"], "px": c, "c1": r["chg1"], "c5": r["chg5"],
               "r63": r["ret63"], "rs63": r["rs63"], "rvol": r["rvol"], "tv": r["turnover"], "acc": acc,
               "acc_d5": acc - float(r["acc_prev5"]) if np.isfinite(r["acc_prev5"]) else None, "dist": dist, "flow": w,
               "ph": ph, "dec": decision, "lbl": label, "hold": holder, "rr": rr_now, "rrz": rr_zone, "zl": zl, "zh": zh,
               "bo": float(r["breakout"]), "t1": t1, "t2": t2, "pd10_20": p20n, "pd10_60": pdd, "pd20_60": mlv.get("p20_60"),
               "edd": edd, "q90": mlv.get("q90_60"), "pu60": pu60, "lead": [x["k"] for x in la], "early": [x["k"] for x in ea],
               "tier": tier, "exr": exr, "exb": exb, "score": composite, "rsi": r["rsi"], "ext": ext, "sl": t in shortlist,
               "dp": num(dlr["deliv_pct"]) if dlr is not None else None, "dpr": num(dlr["deliv_ratio"]) if dlr is not None else None,
               "oib": fo_r["buildup"] if fo_r is not None else None, "oi5": num(fo_r["oi_chg5"]) if fo_r is not None else None,
               "pcr": num(fo_r["pcr"]) if fo_r is not None else None, "fno": fo_r is not None,
               "ibuy": (df_.get("inst_buyers") or 0), "insb": (ia_.get("buyers") or 0) if ia_ else 0,
               "prom": hd.get("promoter_pct"), "promc": hd.get("promoter_chg"), "pled": pl,
               "gates_ok": starter_ok if ea else None, "gates_fail": [g["k"] for g in gates if g["ok"] is False] if ea else None, "size": earlymod.size_multiplier(p20, gate_thr) if ea else None, "sp": spark(t)}
        rows.append(row)
        levels[sym] = {"y": t, "dec": decision, "tier": tier, "zl": round(zl, 2), "zh": round(zh, 2), "bo": round(float(r["breakout"]), 2),
                       "t1": round(t1, 2), "sup": round(lo40, 2), "c": round(c, 2), "v50": float(r["vol50"]) if np.isfinite(r["vol50"]) else None,
                       "exb": exb, "flow": round(w)}
        n_bars = 260
        dates = [str(d.date()) for d in idx[-n_bars:]]
        ohlcv = np.column_stack([P[k][t].values[-n_bars:] for k in "OHLCV"])
        det = {"t": sym, "row": row, "asof": str(asof.date()), "name": str(r["name"]), "sector": r["sector"], "size": r["size"],
               "bars": [[dt] + [None if not np.isfinite(x) else round(float(x), 2) for x in b] for dt, b in zip(dates, ohlcv)],
               "sma50": [None if not np.isfinite(x) else round(float(x), 2) for x in S["sma50"][t].values[-n_bars:]],
               "sma200": [None if not np.isfinite(x) else round(float(x), 2) for x in S["sma200"][t].values[-n_bars:]],
               "acc_hist": [None if not np.isfinite(x) else round(float(x), 1) for x in S["acc"][t].values[-n_bars:]],
               "dist_hist": [None if not np.isfinite(x) else round(float(x), 1) for x in S["dist"][t].values[-n_bars:]],
               "levels": {"price": c, "zone": [zl, zh], "zone_source": zone_src, "secondary": [sec_lo, sec_hi],
                          "breakout": float(r["breakout"]), "support": [lo40, float(r["lo252"])],
                          "ml_expected_low_60d": c * (1 - edd) if edd is not None else None,
                          "ml_p90_level_60d": c * (1 + mlv["q90_60"]) if mlv.get("q90_60") is not None else None,
                          "t1": t1, "t2": t2, "vwap50": float(S["vwap50"][t].iat[i]), "rr_now": rr_now, "rr_zone": rr_zone, "atr": atr},
               "volume_profile": vp,
               "components": [{"k": k, "w": signals.ACC_WEIGHTS[k], "v": v, "text": signals.COMPONENT_TEXT[k]} for k, v in comps.items()],
               "dcomponents": [{"k": k, "w": signals.DIST_WEIGHTS[k], "v": v, "text": signals.COMPONENT_TEXT[k]} for k, v in dcomps.items()],
               "reasons": reasons, "phase_name": PHASE_NAMES[ph], "ml": mlv, "leader_signals": la, "early_signals": ea,
               "exit_risk": {"score": exr, "badge": exb, "p10_20": p20n, "p10_20_5d_ago": p20o, "jump_5d": jump, "thr": exit_thr,
                             "jump_thr": exit_jump, "distribution_flag": bool(dist_flag)},
               "tranche": earlymod.tranche_plan(c, zl, zh, float(r["breakout"]), p20, gate_thr, starter_ok), "gates": gates,
               "risk_rule": ("No stop loss. Downside is managed with the ML model: "
                             + (f"P(>=10% drawdown within 20 / 60 sessions) {p20n or 0:.0%} / {pdd:.0%}; expected 60-session max drawdown {edd:.1%}. "
                                f"Re-evaluate on a distribution signal or if P(>=10% in 60d) rises above {PDD_MAX:.0%}."
                                if pdd is not None and edd is not None else "ML downside estimate unavailable.")),
               "flow_evidence": whale_ev.get(t, []),
               "delivery_series": (dl.attrs.get("series") or {}).get(sym) if not dl.empty else None,
               "delivery_dates": dl.attrs.get("dates") if not dl.empty else None,
               "deals": (dealf.get(sym) or {}).get("rows"), "insider": (insf.get(sym) or {}).get("rows"),
               "sast": sastd.get(sym), "holding": hd or None,
               "fno": {k: (num(v) if not isinstance(v, str) else v) for k, v in fo_r.to_dict().items()} if fo_r is not None else None}
        write_json(OUT / "detail" / f"{sym}.json", det)

    df = pd.DataFrame(rows)
    write_json(OUT / "early.json", {"asof": str(asof.date()), "groups": groups[:60], "text": {**earlymod.EARLY_TEXT,
               "DELIVERY_SURGE_IN_BASE": "Delivery % surging in a flat base (live only)",
               "PROMOTER_INSIDER_BUY_AFTER_DRAWDOWN": "Promoter / insider market buying after a >25% drawdown (live only)",
               "INSTITUTIONAL_BULK_BLOCK_BUY": "Institutional net buying in bulk / block deals (live only)",
               "FNO_LONG_BUILDUP": "Futures long buildup in an accumulation phase (live only)"}})
    sectors = []
    above50 = (P["C"].iloc[-1] > S["sma50"].iloc[-1])
    for s_, g in df.groupby("sec"):
        m = [t for t in cols if meta_u.at[t, "sector"] == s_]
        sectors.append({"sector": s_, "n": int(len(g)), "acc_avg": float(g["acc"].mean()), "dist_avg": float(g["dist"].mean()),
                        "pct_acc": float(g["ph"].isin([2, 3, 4]).mean()), "pct_dist": float(g["ph"].isin([0, 1]).mean()),
                        "above50": float(above50[m].mean()) if m else None, "c5_med": float(g["c5"].median()),
                        "r63_med": float(g["r63"].median()), "flow_avg": float(g["flow"].mean()),
                        "deliv_med": float(g["dp"].median()) if g["dp"].notna().any() else None,
                        "n_acc": int(g["dec"].isin(["STRONG ACCUMULATE", "ACCUMULATE"]).sum())})
    cols_order = list(rows[0].keys()) if rows else []
    write_json(OUT / "scan.json", {"cols": cols_order, "rows": [[rw.get(c) for c in cols_order] for rw in rows]})
    # market-wide flow board
    deal_rows = []
    if len(deals_df):
        recent = deals_df[deals_df["date"] >= deals_df["date"].max() - pd.Timedelta(days=10)].copy()
        recent["prop"] = recent["client"].str.contains(nse.PROP)
        recent["inst"] = recent["client"].str.contains(nse.INST) & ~recent["prop"]
        recent = recent[~recent["prop"]].sort_values(["date", "qty"], ascending=[False, False]).head(250)
        deal_rows = [{"date": str(x.date.date()), "t": x.symbol, "client": x.client[:60], "side": x.side, "qty": x.qty, "price": x.price,
                      "val_cr": (x.qty * x.price / 1e7) if np.isfinite(x.qty * x.price) else None, "kind": x.kind, "inst": bool(x.inst)}
                     for x in recent.itertuples()]
    ins_rows = []
    if len(insd):
        m = insd[insd["market"] & insd["insider"]].sort_values("date", ascending=False).head(200)
        ins_rows = [{"date": str(x.date.date()) if pd.notna(x.date) else None, "t": x.symbol, "who": x.who, "cat": x.cat[:28],
                     "side": "BUY" if x.buy else ("SELL" if x.sell else x.type[:8]), "qty": x.qty, "val_cr": (x.val / 1e7) if np.isfinite(x.val) else None}
                    for x in m.itertuples()]
    oi_rows = []
    if fo is not None and not fo.empty:
        for sym, x in fo.iterrows():
            if x["buildup"]:
                oi_rows.append({"t": sym, "b": x["buildup"], "oi5": num(x["oi_chg5"]), "px5": num(x["px_chg5"]), "pcr": num(x["pcr"]),
                                "b1": x["buildup1d"], "oi1": num(x["oi_chg1"]), "px1": num(x["px_chg1"])})
    write_json(OUT / "flows.json", {"deals": deal_rows, "insider": ins_rows, "oi": oi_rows,
                                    "sast": [{"t": k, **v} for k, vs in sastd.items() for v in vs][:150],
                                    "status": {"delivery": dst, "deals": dlst, "fii_dii": fst, "participant_oi": pst2, "fo": fost,
                                               "insider": ist_, "sast": sst, "holdings": hst}})
    write_json(OUT / "regime.json", regime)
    write_json(OUT / "sectors.json", sectors)
    # live-monitor inputs for the Cloudflare cron (watchlist + frozen levels)
    pri = {"STRONG ACCUMULATE": 0, "ACCUMULATE": 1, "SELL / EXIT": 2, "WAIT FOR BETTER ENTRY": 3, "PARTIAL PROFIT BOOKING": 4, "HOLD / DO NOT SELL YET": 5}
    ranked = sorted(rows, key=lambda x: (pri.get(x["dec"], 9), -(x["score"] or 0)))
    watch = [x["t"] for x in ranked if x["dec"] in pri][:260]
    watch += [x["t"] for x in sorted(rows, key=lambda x: -(x["flow"] or 0))[:60] if x["t"] not in watch]
    watch = watch[:300]
    write_json(OUT / "watch.json", {"asof": str(asof.date()), "indices": ["^NSEI", "^NSEBANK", "^CRSLDX", "^INDIAVIX", "^CNXIT", "^CNXSC"],
                                    "symbols": [levels[s]["y"] for s in watch], "levels": {s: levels[s] for s in watch}})
    counts = df["dec"].value_counts().to_dict() if len(df) else {}
    finished = datetime.now(timezone.utc)
    meta = {"generated_utc": finished.isoformat(timespec="seconds"), "generated_ist": finished.astimezone(IST).strftime("%Y-%m-%d %H:%M IST"),
            "asof_bar": str(asof.date()), "universe": {"discovered": int(len(uni)), **filt, "changes": udiff},
            "shortlist": len(shortlist), "decision_counts": counts,
            "phase_counts": {PHASE_NAMES[int(k)]: int(v) for k, v in df["ph"].value_counts().items()} if len(df) else {},
            "regime_label": regime["label"], "gate_ok": regime.get("gate_ok"), "mode": "light" if args.light else "full",
            "exit_rule": {"thr": exit_thr, "jump": exit_jump}, "early_gate_thr": gate_thr,
            "ml_trained_utc": (ml_info.get("live_model") or {}).get("trained_utc"),
            "rules": {"set": rules["set"], "acc_band": f"{acc_min}-{int(acc_cap)}" if acc_cap else f">= {acc_min}", "regime_gate": rules["regime_gate"]},
            "sources": source_table(pst, dst, dlst, fst, pst2, fost, ist_, sst, hst, asof),
            "disclaimer": ("Institutional accumulation is ESTIMATED from price/volume, delivery, deal, disclosure and derivatives "
                           "footprints - it is not observed. Shareholding is quarterly; FII/DII is market-wide. "
                           "End-of-day data, live prices delayed. Research tool, not investment advice.")}
    write_json(OUT / "meta.json", meta)
    write_json(OUT / "universe.json", {"symbols": uni["yahoo"].tolist(), "asof": str(asof.date())})
    write_json(OUT / "runlog.json", rl.to_dict(), compact=False)
    log.info("done: %d tickers, decisions %s", len(rows), counts)
    return 0


def source_table(pst, dst, dlst, fst, pst2, fost, ist_, sst, hst, asof) -> list[dict]:
    return [
        {"source": "NSE EQUITY_L + index constituent lists", "use": "Universe, NSE industry, size bucket", "freshness": "daily", "status": "ok"},
        {"source": "Yahoo Finance (yfinance, .NS)", "use": "Daily OHLCV, Nifty indices, India VIX", "freshness": f"EOD, last bar {asof.date()}", "status": "ok", "reliability": "unofficial"},
        {"source": "NSE sec_bhavdata_full", "use": "Delivery %, trades, avg trade size", "freshness": f"latest {dst.get('latest')}", "status": dst.get("status"), "reliability": "official"},
        {"source": "NSE bulk & block deals", "use": "Institutional deal footprints", "freshness": "daily", "status": dlst.get("status"), "reliability": "official"},
        {"source": "NSE FII/DII cash activity", "use": "Market-wide institutional flows", "freshness": f"latest {fst.get('latest')}", "status": fst.get("status"), "reliability": "provisional (NSE)"},
        {"source": "NSE participant-wise OI", "use": "FII / DII / Pro index-futures positioning", "freshness": f"latest {pst2.get('latest')}", "status": pst2.get("status"), "reliability": "official"},
        {"source": "NSE F&O bhavcopy", "use": "Stock futures OI buildup, PCR", "freshness": f"latest {fost.get('latest')}", "status": fost.get("status"), "reliability": "official"},
        {"source": "NSE SEBI PIT disclosures", "use": "Promoter / director / KMP trades", "freshness": "within 2 trading days", "status": ist_.get("status"), "reliability": "primary"},
        {"source": "NSE SAST Reg 29", "use": "Substantial acquisitions (5%+)", "freshness": "within 2 working days", "status": sst.get("status"), "reliability": "primary"},
        {"source": "NSE shareholding pattern + pledge", "use": "Promoter holding trend, pledge", "freshness": "quarterly", "status": hst.get("status"), "reliability": "primary, quarterly"},
    ]


if __name__ == "__main__":
    raise SystemExit(main())
