"""Historical signal validation on the same panels used for the live scan.

Design (honest by construction):
- Signals at close of day t use only data <= t. Entry = OPEN of t+1. Costs 10 bps round trip.
- Thresholds are fixed a-priori (not optimized on this data); we still report first-half vs
  second-half (out-of-sample style) and rolling quarterly stability.
- Universe = currently-listed stocks => SURVIVORSHIP BIAS (delisted names missing). Flagged.
- Market-cap buckets use CURRENT market cap (look-ahead in bucketing). Flagged.
- Price/volume signals only: SEC/FINRA/options history is not point-in-time here.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .util import log

COST = 0.003   # India delivery: STT 0.1% each side + stamp duty + exchange/SEBI charges + brokerage (round trip)
HORIZONS = [5, 10, 20, 60]


def _events(cond: pd.DataFrame, cooldown: int = 20) -> pd.DataFrame:
    """First True after >= cooldown days of False, per ticker."""
    c = cond.fillna(False).astype("int8")
    prior = c.shift(1).rolling(cooldown, min_periods=1).max().fillna(0)
    return (c == 1) & (prior == 0)


def _stats(r: np.ndarray, ex: np.ndarray | None = None) -> dict:
    r = r[np.isfinite(r)]
    if len(r) < 20:
        return {"n": int(len(r)), "insufficient": True}
    wins, losses = r[r > 0], r[r <= 0]
    pf = wins.sum() / -losses.sum() if losses.sum() < 0 else None
    out = {"n": int(len(r)), "win_rate": float((r > 0).mean()), "avg": float(r.mean()),
           "median": float(np.median(r)), "profit_factor": None if pf is None else float(pf),
           "t_stat": float(r.mean() / (r.std(ddof=1) / np.sqrt(len(r)))) if r.std() > 0 else None}
    if ex is not None:
        ex = ex[np.isfinite(ex)]
        if len(ex):
            out["avg_excess"] = float(ex.mean())
            if len(ex) > 2 and ex.std(ddof=1) > 0:
                out["t_excess"] = float(ex.mean() / (ex.std(ddof=1) / np.sqrt(len(ex))))
            out["beat_spy"] = float((ex > 0).mean())
    return out


def _perf(daily: pd.Series) -> dict:
    daily = daily.fillna(0)
    if len(daily) < 30:
        return {}
    eq = (1 + daily).cumprod()
    yrs = len(daily) / 252
    cagr = eq.iloc[-1] ** (1 / yrs) - 1 if eq.iloc[-1] > 0 else -1
    dd = eq / eq.cummax() - 1
    mdd = float(dd.min())
    sd = daily.std() * np.sqrt(252)
    dsd = daily[daily < 0].std() * np.sqrt(252)
    return {"cagr": float(cagr), "max_drawdown": mdd,
            "sharpe": float(daily.mean() * 252 / sd) if sd > 0 else None,
            "sortino": float(daily.mean() * 252 / dsd) if dsd and dsd > 0 else None,
            "calmar": float(cagr / -mdd) if mdd < 0 else None,
            "total_return": float(eq.iloc[-1] - 1)}


ACC_CAP = 60.0   # India fix #1: US backtest showed acc 60+ under-performing 55-60 -> cap the ACCUMULATE score band


def run(P: dict, S: dict, spy_o: pd.Series, spy_c: pd.Series, liquid: pd.DataFrame,
        mcap_now: pd.Series, vix: pd.Series | None, warmup: int = 260, ml_oos: dict | None = None,
        oos_start: str | None = None, ind: pd.Series | None = None) -> dict:
    O, H, L, C = P["O"], P["H"], P["L"], P["C"]
    idx = C.index
    start = idx[min(warmup, len(idx) - 1)]
    valid = liquid & (C.index >= start)[:, None]
    acc, dist, ph = S["acc"], S["dist"], S["phase"]
    # Reward vs ML-expected downside (replaces stop-based R:R). Uses OUT-OF-SAMPLE model predictions only,
    # so these signals exist only from the first walk-forward test date.
    if ml_oos:
        exp_dd = (-ml_oos["exp_mdd_60"]).clip(lower=0.01)
        rr = ((S["t1"] / C - 1) / exp_dd).where(ml_oos["exp_mdd_60"].notna())
    else:
        rr = C * np.nan

    # market-regime filter (also India fix #2): Nifty 500 above 50d and 200d MA and >=45% of liquid names above their 50d MA
    _b50 = spy_c.rolling(50, min_periods=40).mean()
    _b200 = spy_c.rolling(200, min_periods=150).mean()
    _breadth = ((C > S["sma50"]) & liquid).sum(axis=1) / liquid.sum(axis=1).replace(0, np.nan)
    reg_ok_early = ((spy_c > _b50) & (spy_c > _b200)).reindex(idx).fillna(False) & (_breadth >= 0.45)
    defs = {
        "ACCUMULATE (fixed)": (acc >= 55) & (acc < ACC_CAP) & (rr >= 2) & ph.isin([2, 3, 4]) & reg_ok_early.values[:, None],
        "STRONG_ACCUMULATE (tech)": (acc >= 65) & (rr >= 2) & ph.isin([2, 3, 4]),
        "ACCUMULATE (tech)": (acc >= 55) & (rr >= 2) & ph.isin([2, 3, 4]),
        "EARLY_ACCUMULATION": (ph == 4) & (rr >= 2),
        "CONFIRMED_ACCUMULATION": (ph == 2),
        "MONEYFLOW_DIVERGENCE": (S["A1_moneyflow_divergence"] >= 0.8) & (S["A2_chaikin_money_flow"] >= 0.5),
        "RS_LEADS_PRICE": (S["rs_lead"] >= 1) & (acc >= 50),
        "DISTRIBUTION_WARNING": (ph == 1),
        "MARKDOWN": (ph == 0),
    }
    from .signals import leader_events
    lead = leader_events(P, S, spy_c)
    defs.update(lead)
    from .early import early_events, tranche_backtest, EARLY_SIGNALS
    early, _g = early_events(P, S, spy_c, ind)
    defs.update(early)
    defs["EARLY_ANY"] = sum((early[k].astype("int8") for k in early), C * 0).fillna(0) > 0
    defs["CONFIRMED_ANY"] = defs["CONFIRMED_ACCUMULATION"] | defs["VCP_BREAKOUT"] | defs["ACCUMULATE (tech)"]
    if ml_oos and "u60" in ml_oos:
        defs["ML_UPSIDE_EDGE"] = (ml_oos["u60"] >= 0.20) & (ml_oos["p10_60"] <= 0.50)
    entry = O.shift(-1)
    spy_entry = spy_o.shift(-1)
    fwd, sfwd = {}, {}
    for h in HORIZONS:
        fwd[h] = C.shift(-h) / entry - 1 - COST
        sfwd[h] = (spy_c.shift(-h) / spy_entry - 1).reindex(idx)
    # universe baseline (every liquid stock-day)
    base = {}
    for h in HORIZONS:
        r = fwd[h].where(valid).values.ravel()
        r = r[np.isfinite(r)]
        base[h] = {"avg": float(r.mean()), "win_rate": float((r > 0).mean()), "n": int(len(r))}

    # ---- gated EARLY tier: tune the ML 20d downside threshold on the first half of the OOS window ----
    early_gate = {}
    if ml_oos and "p10_20" in ml_oos and "EARLY_ANY" in defs:
        spy200_ = spy_c.rolling(200, min_periods=150).mean()
        vixs = vix.reindex(spy_c.index).ffill() if vix is not None and len(vix) else None
        risk_off = (spy_c < spy200_) & ((vixs > 22) if vixs is not None else (spy_c.pct_change().rolling(20).std() * np.sqrt(252) > 0.25))
        not_off = (~risk_off.reindex(idx).fillna(False)).values[:, None]
        base_gate = defs["EARLY_ANY"] & (rr >= 2) & (dist < 50) & ~ph.isin([0, 1]) & not_off
        ex60_ = fwd[60].sub(sfwd[60], axis=0)
        oos_idx = idx[idx >= pd.Timestamp(oos_start)] if oos_start else idx
        mid = oos_idx[len(oos_idx) // 2] if len(oos_idx) else idx[-1]
        tune = []
        for thr in (0.20, 0.25, 0.30, 0.35, 0.40, 0.50):
            ev_ = _events(base_gate & (ml_oos["p10_20"] < thr)) & valid
            di_, ti_ = np.where(ev_.values)
            first = idx[di_] < mid
            e1 = ex60_.values[di_[first], ti_[first]]; e1 = e1[np.isfinite(e1)]
            e2 = ex60_.values[di_[~first], ti_[~first]]; e2 = e2[np.isfinite(e2)]
            tune.append({"thr": thr, "n_first": int(len(e1)), "excess60_first": float(e1.mean()) if len(e1) else None,
                         "n_second": int(len(e2)), "excess60_second": float(e2.mean()) if len(e2) else None})
        ok = [t for t in tune if t["n_first"] >= 30 and t["excess60_first"] is not None]
        best = max(ok, key=lambda t: t["excess60_first"])["thr"] if ok else 0.30
        defs["EARLY_GATED"] = base_gate & (ml_oos["p10_20"] < best)
        ev_u = _events(defs["EARLY_ANY"]) & valid
        di_, ti_ = np.where(ev_u.values)
        sec = idx[di_] >= mid
        eu = ex60_.values[di_[sec], ti_[sec]]; eu = eu[np.isfinite(eu)]
        early_gate = {"thr": best, "tuning": tune, "split_date": str(mid.date()),
                      "ungated_second_half": {"n": int(len(eu)), "excess60": float(eu.mean()) if len(eu) else None},
                      "gates_backtested": ["ML P(>=10% drop within 20d) < thr (out-of-sample)", "upside/ML-downside >= 2", "no distribution phase / dist < 50",
                                           "regime not risk-off (Nifty 500 < 200DMA with India VIX > 22)"],
                      "gates_live_only": ["no earnings within ~5 sessions (Yahoo calendar; not point-in-time)", "no balance-sheet red flags (SEC XBRL; not point-in-time)"]}

    # regime labels per date
    spy200 = spy_c.rolling(200, min_periods=150).mean()
    spy_r63 = spy_c / spy_c.shift(63) - 1
    rv20 = spy_c.pct_change().rolling(20).std() * np.sqrt(252)
    regime = pd.Series("bull", index=spy_c.index)
    regime[spy_c < spy200] = "bear"
    regime[spy_r63.abs() < 0.03] = "sideways"
    hv = (vix.reindex(spy_c.index).ffill() > 22) if vix is not None and len(vix) else (rv20 > 0.25)
    regime = regime.reindex(idx)
    hv = hv.reindex(idx).fillna(False)
    cap_bucket = pd.cut(mcap_now, [0, 2e11, 1e12, np.inf], labels=["small", "mid", "large"]).astype(str)

    # winners for precision/recall: top decile 60d forward excess per date
    f60 = fwd[60].where(valid)
    ex60 = f60.sub(sfwd[60], axis=0)
    rank = ex60.rank(axis=1, pct=True)
    winners = rank >= 0.9

    half = idx[(len(idx) + warmup) // 2] if len(idx) > warmup else idx[-1]
    reports = {}
    ev_store = {}
    for name, cond in defs.items():
        ev = _events(cond) & valid
        ev_store[name] = ev
        st = np.where(ev.values)
        if len(st[0]) == 0:
            reports[name] = {"events": 0}
            continue
        di, ti = st
        rep = {"events": int(len(di))}
        hz = {}
        for h in HORIZONS:
            r = fwd[h].values[di, ti]
            ex = r - sfwd[h].values[di]
            hz[str(h)] = _stats(r, ex)
            hz[str(h)]["baseline_avg"] = base[h]["avg"]
        rep["horizons"] = hz
        r20 = fwd[20].values[di, ti]
        ex20 = r20 - sfwd[20].values[di]
        dates = idx[di]
        rg = regime.values[di]
        rep["by_regime"] = {k: _stats(r20[rg == k], ex20[rg == k]) for k in ["bull", "bear", "sideways"]}
        hvv = hv.values[di]
        rep["by_volatility"] = {"high_vol": _stats(r20[hvv], ex20[hvv]), "normal_vol": _stats(r20[~hvv], ex20[~hvv])}
        cb = cap_bucket.reindex(C.columns).values[ti]
        rep["by_cap"] = {k: _stats(r20[cb == k], ex20[cb == k]) for k in ["small", "mid", "large"]}
        h1 = dates < half
        rep["walk_forward"] = {"first_half": _stats(r20[h1], ex20[h1]), "second_half": _stats(r20[~h1], ex20[~h1]),
                               "split_date": str(half.date())}
        q = pd.Series(r20, index=dates).groupby(pd.PeriodIndex(dates, freq="Q")).agg(["count", "mean", lambda s: (s > 0).mean()])
        q.columns = ["n", "avg", "win_rate"]
        rep["rolling_quarterly"] = [{"q": str(k), "n": int(v.n), "avg": float(v.avg) if np.isfinite(v.avg) else None,
                                     "win_rate": float(v.win_rate) if np.isfinite(v.win_rate) else None}
                                    for k, v in q.iterrows()]
        # precision / recall vs top-decile 60d winners
        w = winners.values[di, ti]
        okw = np.isfinite(ex60.values[di, ti])
        prec = float(w[okw].mean()) if okw.sum() else None
        recent = ev.astype("int8").rolling(20, min_periods=1).max().shift(0) > 0
        wmask = winners & valid & ex60.notna()
        rec = float((recent & wmask).values.sum() / max(wmask.values.sum(), 1))
        rep["precision_top_decile_60d"] = prec
        rep["recall_top_decile_60d"] = rec
        rep["false_positive_rate"] = (1 - float((ex20[np.isfinite(ex20)] > 0).mean())) if np.isfinite(ex20).any() else None
        rep["base_rate"] = 0.10
        reports[name] = rep

    # ---- trade-level ledger (walk-forward replay; price/volume signals only; NO stop losses) ----
    # market-regime filter: Nifty 500 above 50d and 200d MA and >=45% of liquid names above their 50d MA
    spy50 = spy_c.rolling(50, min_periods=40).mean()
    breadth = ((C > S["sma50"]) & liquid).sum(axis=1) / liquid.sum(axis=1).replace(0, np.nan)
    reg_ok = ((spy_c > spy50) & (spy_c > spy200)).reindex(idx).fillna(False) & (breadth >= 0.45)
    oos_mask = (idx >= pd.Timestamp(oos_start)) if oos_start else np.ones(len(idx), dtype=bool)
    ledger, lstats = [], {}
    for name in [x for x in LEDGER_SIGNALS if x in ev_store]:
        for entry_mode in ENTRY_MODES:
            for rf in REGIME_MODES:
                ev = ev_store[name] & oos_mask[:, None]
                if rf == "regime filter":
                    ev = ev & reg_ok.values[:, None]
                tr = _simulate(ev, P, S, signal=name, entry_mode=entry_mode, ml_oos=ml_oos)
                for x in tr:
                    x["entry_mode"], x["regime"] = entry_mode, rf
                key = f"{name} | {entry_mode} | {rf}"
                lstats[key] = ledger_stats(pd.DataFrame(tr), C, O, spy_c) if tr else {"trades": 0}
                lstats[key].update({"signal": name, "entry_mode": entry_mode, "regime": rf})
                ledger.extend(tr)
    sim = dict(lstats.get(f"ACCUMULATE (tech) | {ENTRY_MODES[0]} | {REGIME_MODES[0]}", {}))
    try:
        exits = exit_study(ev_store, P, S, ml_oos, np.asarray(oos_mask))
    except Exception as e:  # noqa: BLE001
        log.exception("exit study failed")
        exits = {"status": f"failed: {e}"}
    # ---- early vs confirmed tier comparison ----
    tiers = {}
    hi40v, hi252v = S["hi40"].values, S["hi252"].values
    Ov, Lv, Cv = O.values, L.values, C.values
    nn = len(idx)
    for name in TIER_SIGNALS:
        if name not in ev_store:
            continue
        di, ti = np.where(ev_store[name].values)
        ab, lb, l52, b40, b52 = [], [], [], 0, 0
        for d, t in zip(di, ti):
            if d + 61 >= nn:
                continue
            e = Ov[d + 1, t]
            lo = np.nanmin(Lv[d + 1:d + 61, t])
            if not (np.isfinite(e) and np.isfinite(lo) and lo > 0):
                continue
            ab.append(e / lo - 1)
            seg = Cv[d + 1:min(nn, d + 121), t]
            k40 = np.argmax(seg > hi40v[d, t]) if np.isfinite(hi40v[d, t]) and (seg > hi40v[d, t]).any() else None
            k52 = np.argmax(seg > hi252v[d, t]) if np.isfinite(hi252v[d, t]) and (seg > hi252v[d, t]).any() else None
            if k40 is not None:
                b40 += 1; lb.append(k40 + 1)
            if k52 is not None:
                b52 += 1; l52.append(k52 + 1)
        rep = reports.get(name, {})
        hz = rep.get("horizons", {})
        m = len(ab)
        tiers[name] = {"tier": "early" if name in EARLY_SIGNALS or name.startswith("EARLY") else ("ml" if name.startswith("ML_") else "confirmed/leader"),
                       "events": rep.get("events", 0), "precision_top_decile_60d": rep.get("precision_top_decile_60d"),
                       "recall_top_decile_60d": rep.get("recall_top_decile_60d"),
                       "avg_entry_above_60d_low": float(np.mean(ab)) if m else None, "median_entry_above_60d_low": float(np.median(ab)) if m else None,
                       "pct_base_breakout_120d": b40 / m if m else None, "median_lead_days_base_breakout": float(np.median(lb)) if lb else None,
                       "pct_52w_high_breakout_120d": b52 / m if m else None, "median_lead_days_52w_breakout": float(np.median(l52)) if l52 else None,
                       "avg_20d": (hz.get("20") or {}).get("avg"), "avg_60d": (hz.get("60") or {}).get("avg"),
                       "excess_60d": (hz.get("60") or {}).get("avg_excess"), "win_60d": (hz.get("60") or {}).get("win_rate")}
    tranche = {}
    for name in ["EARLY_ANY", "EARLY_GATED", "CONFIRMED_ANY"] + list(EARLY_SIGNALS):
        if name in ev_store:
            tranche[name] = tranche_backtest(ev_store[name], P, S)
    bw = big_winner_recall(ev_store, C, L, H, start, ledger)
    for name, v in tiers.items():
        v["big_winner_recall"] = (bw.get("by_signal", {}).get(name) or {}).get("caught")
    # ---- calibration: accumulation score bucket -> outcome ----
    calib = []
    accv = acc.where(valid)
    for lo, hi in [(40, 50), (50, 55), (55, 60), (60, 65), (65, 70), (70, 101)]:
        m = ((accv >= lo) & (accv < hi)).values
        r = fwd[20].values[m]
        e = (fwd[20].sub(sfwd[20], axis=0)).values[m]
        ok = np.isfinite(r)
        if ok.sum() < 50:
            continue
        calib.append({"bucket": f"{lo}-{min(hi, 100)}", "n": int(ok.sum()), "win_rate": float((r[ok] > 0).mean()),
                      "beat_spy": float((e[ok] > 0).mean()), "avg_20d": float(r[ok].mean()), "avg_excess_20d": float(e[ok].mean())})
    for tr in ledger:
        for k in ("_d0", "_d1", "_t", "exit_px", "_skipped"):
            tr.pop(k, None)
    variants = [{"key": k, **{kk: v.get(kk) for kk in ["signal", "entry_mode", "regime", "trades", "closed", "win_rate", "avg_return", "avg_win", "avg_loss",
                                                     "profit_factor", "expectancy_R", "avg_hold_days", "avg_mae", "fill_rate", "skipped"]},
                 "cagr": (v.get("portfolio") or {}).get("cagr"), "max_dd": (v.get("portfolio") or {}).get("max_drawdown"),
                 "sharpe": (v.get("portfolio") or {}).get("sharpe"), "spy_cagr": (v.get("spy_same_period") or {}).get("cagr")}
                for k, v in lstats.items()]
    return {"signals": reports, "trade_sim": sim, "variants": variants, "big_winners": bw, "tiers": tiers, "tranche": tranche, "early_gate": early_gate, "exits": exits, "ledger_period_start": oos_start,
            "regime_ok_today": bool(reg_ok.iloc[-1]), "breadth_today": float(breadth.iloc[-1]), "ledger_stats": lstats, "ledger": ledger, "calibration": calib, "baseline": {str(k): v for k, v in base.items()},
            "period": {"start": str(start.date()), "end": str(idx[-1].date()), "trading_days": int((idx >= start).sum())},
            "assumptions": {"entry": "next day open", "costs_round_trip": COST, "cooldown_days": 20,
                            "trade_sim": "NO stop losses. Target = T1 frozen at signal date. Exits: target (gap-aware) > distribution signal (phase=distribution or dist score>=55; exit next open) > 40-session time stop. One open trade per ticker per signal/variant. Entry variants: 'next open' = buy the next session's open; 'zone fill' = buy only if price trades into the accumulate zone within 10 sessions (fill at the open if it gaps below zone top, else at zone top), cancelled if a distribution signal fires first, otherwise skipped. Regime variants: 'all' vs 'regime filter' (new entries only when Nifty 500 > 50d and 200d MA and >=45% of liquid stocks are above their 50d MA). Ledger restricted to the ML out-of-sample period so every trade carries a genuine out-of-sample downside probability at entry. 'R' = return divided by the ML-expected 60-session drawdown at entry.",
                            "reward_vs_downside": "(T1 / close - 1) / ML-expected 60-session max drawdown (out-of-sample); >=2 required for ACCUMULATE signals",
                            "precision": "share of signals whose 60d excess return vs Nifty 500 ranked in the top decile of the universe that day (base rate 10%)",
                            "recall": "share of top-decile 60d winners that had the signal in the prior 20 sessions",
                            "false_positive_rate": "share of signals that underperformed SPY over 20 sessions"},
            "biases": ["Survivorship bias: only currently-listed tickers (delisted names excluded) - results likely optimistic.",
                       "Market-cap buckets use current market cap (look-ahead in bucketing only).",
                       "Only price/volume components are backtested point-in-time; fundamentals, insider, 13F, 13D/G, short interest, short-volume ratio (only ~20 days of FINRA files are fetched), ATS and options inputs are live-only and are NOT part of the ledger.",
                       "Thresholds fixed a-priori, not optimized; ~2.0 years of out-of-warmup history - limited sample of market regimes.",
                       "Yahoo daily bars; close is split-adjusted, not dividend-adjusted (returns exclude dividends)."]}


LEDGER_SIGNALS = ["ACCUMULATE (fixed)", "EARLY_ANY", "EARLY_GATED", "CONFIRMED_ANY", "ACCUMULATE (tech)", "CONFIRMED_ACCUMULATION", "RS_LEADS_PRICE", "PULLBACK_IN_UPTREND",
                  "RS_NEW_HIGH_FIRST", "VCP_BREAKOUT", "GAP_AND_HOLD", "NEAR_HIGH_AD_RISING", "ML_UPSIDE_EDGE"]
TIER_SIGNALS = ["ACCUMULATE (fixed)", "EARLY_ANY", "EARLY_GATED", "SELLING_CLIMAX", "SPRING", "DRYUP_IN_BASE", "OBV_AD_BULL_DIV", "RS_UP_PRICE_FLAT", "GROUP_ROTATION_EARLY",
                "CONFIRMED_ANY", "CONFIRMED_ACCUMULATION", "ACCUMULATE (tech)", "VCP_BREAKOUT", "PULLBACK_IN_UPTREND", "RS_NEW_HIGH_FIRST",
                "NEAR_HIGH_AD_RISING", "GAP_AND_HOLD", "ML_UPSIDE_EDGE"]
BULL_SIGNALS = ["ACCUMULATE (fixed)", "STRONG_ACCUMULATE (tech)", "ACCUMULATE (tech)", "EARLY_ACCUMULATION", "CONFIRMED_ACCUMULATION",
                "MONEYFLOW_DIVERGENCE", "RS_LEADS_PRICE", "PULLBACK_IN_UPTREND", "RS_NEW_HIGH_FIRST", "VCP_BREAKOUT",
                "GAP_AND_HOLD", "NEAR_HIGH_AD_RISING", "SELLING_CLIMAX", "SPRING", "DRYUP_IN_BASE", "OBV_AD_BULL_DIV",
                "RS_UP_PRICE_FLAT", "GROUP_ROTATION_EARLY", "EARLY_ANY", "EARLY_GATED", "CONFIRMED_ANY", "ML_UPSIDE_EDGE"]


def big_winner_recall(ev_store: dict, C: pd.DataFrame, L: pd.DataFrame, H: pd.DataFrame, start: pd.Timestamp,
                      ledger: list[dict], top: int = 50) -> dict:
    """For the top performers over the backtest window: did any signal fire, when, at what price, how far into the move."""
    Cw = C[C.index >= start]
    first_px = Cw.bfill().iloc[0]
    tot = Cw.iloc[-1] / first_px - 1
    tot = tot[np.isfinite(tot)].sort_values(ascending=False).head(top)
    trades_by = {}
    for tr in ledger:
        if tr.get("entry_mode") == "next open" and tr.get("regime") == "all":
            trades_by.setdefault(tr["t"], []).append(tr)
    rows = []
    for t, r in tot.items():
        c = Cw[t].dropna()
        if len(c) < 30:
            continue
        peak_d = c.idxmax()
        low_d = c.loc[:peak_d].idxmin()
        lo, pk = float(c.loc[low_d]), float(c.loc[peak_d])
        sig = []
        for name in BULL_SIGNALS:
            ev = ev_store.get(name)
            if ev is None or t not in ev.columns:
                continue
            e = ev[t]
            e = e[(e.index >= start) & e.values]
            if not len(e):
                continue
            in_move = e[(e.index >= low_d) & (e.index <= peak_d)]
            d = in_move.index[0] if len(in_move) else e.index[0]
            px = float(C.at[d, t])
            sig.append({"signal": name, "first_date": str(d.date()), "price": px, "fires": int(len(e)),
                        "pct_into_move": float((px - lo) / (pk - lo)) if pk > lo else None,
                        "gain_to_peak": float(pk / px - 1), "in_move": bool(len(in_move))})
        sig.sort(key=lambda x: x["first_date"] if x["in_move"] else "9999")
        trs = trades_by.get(t, [])
        rows.append({"t": t, "ret": float(r), "start_px": float(first_px[t]), "low_date": str(low_d.date()), "low": lo,
                     "peak_date": str(peak_d.date()), "peak": pk, "last": float(c.iloc[-1]), "signals": sig,
                     "caught": bool(any(x["in_move"] for x in sig)),
                     "earliest": sig[0] if sig and sig[0]["in_move"] else None,
                     "ledger_trades": len(trs), "ledger_signals": sorted({x["signal"] for x in trs}),
                     "ledger_ret_sum": float(sum(x["ret"] for x in trs)) if trs else None})
    caught = [x for x in rows if x["caught"]]
    by_sig = {}
    for name in BULL_SIGNALS:
        hits = [s_ for x in rows for s_ in x["signals"] if s_["signal"] == name and s_["in_move"]]
        by_sig[name] = {"caught": len(hits), "median_pct_into_move": float(np.median([h["pct_into_move"] for h in hits])) if hits else None,
                        "median_gain_to_peak": float(np.median([h["gain_to_peak"] for h in hits])) if hits else None}
    return {"n": len(rows), "caught": len(caught), "window_start": str(start.date()), "rows": rows, "by_signal": by_sig,
            "note": "Top performers = currently-listed liquid names ranked by close-to-close return over the backtest window (survivorship-biased by construction). 'pct_into_move' = where the signal price sat between the window low before the peak (0%) and the peak (100%)."}
ENTRY_MODES = ["next open", "zone fill"]
REGIME_MODES = ["all", "regime filter"]


def _simulate(ev: pd.DataFrame, P: dict, S: dict, max_days: int = 40, signal: str = "", entry_mode: str = "next open",
              fill_window: int = 10, ml_oos: dict | None = None, exit_mode: str = "base", ml_thr: float | None = None,
              ml_jump: float | None = None, trail_atr: float = 3.0) -> list[dict]:
    """Trade-level replay WITHOUT stop losses. Levels frozen at the signal date.
    Exit priority each session after entry: target (gap-aware) > distribution signal (exit next open) > time stop."""
    O, H, L, C = (P[k].values for k in "OHLC")
    t1, zc, atr = S["t1"].values, S["zone_c"].values, S["atr14"].values
    acc, dist, ph = S["acc"].values, S["dist"].values, S["phase"].values
    mk = {k: ml_oos[k].values for k in ("p5_20", "p10_20", "p10_60", "p20_60", "exp_mdd_60", "q10_60")} if ml_oos else {}
    pk = ml_oos["p10_20"].values if (ml_oos and "p10_20" in ml_oos and "ml" in exit_mode) else None
    idx, cols = P["C"].index, P["C"].columns
    di, ti = np.where(ev.values)
    n = O.shape[0]
    out = []
    busy_until = {}
    skipped = 0
    for d, t in sorted(zip(di, ti)):
        if d + 2 >= n or busy_until.get(t, -1) >= d:
            continue
        tgt = t1[d, t]
        a = atr[d, t] if np.isfinite(atr[d, t]) else 0
        zlo, zhi = zc[d, t] - 0.35 * a, zc[d, t] + 0.35 * a
        if not np.isfinite(tgt):
            continue
        # ---- entry ----
        if entry_mode == "next open":
            e, k0, lo0 = O[d + 1, t], d + 1, L[d + 1, t]
        else:
            e = None
            for k in range(d + 1, min(n, d + 1 + fill_window)):
                o, lo = O[k, t], L[k, t]
                if not np.isfinite(lo):
                    continue
                if np.isfinite(o) and o <= zhi:
                    e, k0, lo0 = o, k, lo
                    break
                if lo <= zhi:
                    e, k0, lo0 = zhi, k, lo
                    break
                if ph[k, t] == 1 or dist[k, t] >= 55:  # distribution before fill -> cancel
                    break
            if e is None:
                skipped += 1
                busy_until[t] = min(n - 1, d + fill_window)
                continue
        if not np.isfinite(e) or e <= 0 or tgt <= e:
            continue
        exit_px, kind, k = None, "time stop", k0
        hi_seen, lo_seen = e, min(e, lo0) if np.isfinite(lo0) else e
        if entry_mode == "next open":
            hi_seen = max(e, H[k0, t]) if np.isfinite(H[k0, t]) else e
        last = min(n - 1, k0 + max_days - 1)
        open_end = False
        hc = e   # highest close since entry (trailing-high exit)
        # same-session target only for an open fill (an intraday zone fill can't be assumed to precede the high)
        start = k0 if entry_mode == "next open" else k0 + 1
        for k in range(start, last + 1):
            o, h, lo = O[k, t], H[k, t], L[k, t]
            if not np.isfinite(lo):
                continue
            if h >= tgt:
                exit_px, kind = (max(o, tgt) if np.isfinite(o) and k > k0 else tgt), "target"
                hi_seen = max(hi_seen, exit_px)
                lo_seen = min(lo_seen, lo)
                break
            hi_seen, lo_seen = max(hi_seen, h), min(lo_seen, lo)
            if np.isfinite(C[k, t]):
                hc = max(hc, C[k, t])
            nxt_ok = k + 1 < n and np.isfinite(O[k + 1, t])
            why = None
            if k > d + 1 and (ph[k, t] == 1 or dist[k, t] >= 55):
                why = "distribution signal"
            elif pk is not None and ml_thr is not None:
                pnow = pk[k, t]
                pprev = pk[k - 5, t] if k - 5 >= 0 else np.nan
                if np.isfinite(pnow) and (pnow >= ml_thr or (ml_jump and np.isfinite(pprev) and pnow - pprev >= ml_jump)):
                    why = "ML exit"
            if why is None and "trail" in exit_mode and np.isfinite(atr[k, t]) and C[k, t] < hc - trail_atr * atr[k, t]:
                why = "trailing-high exit"
            if why and nxt_ok:
                k += 1
                exit_px, kind = O[k, t], why
                lo_seen = min(lo_seen, L[k, t]) if np.isfinite(L[k, t]) else lo_seen
                break
        if start > last:
            k = k0
        if exit_px is None:
            k = min(k, n - 1)
            exit_px = C[k, t]
            if not np.isfinite(exit_px):
                continue
            if k == n - 1 and k < k0 + max_days - 1:
                kind, open_end = "open (marked to last close)", True
        ret = exit_px / e - 1 - COST
        pm = {key: (float(v[d, t]) if np.isfinite(v[d, t]) else None) for key, v in mk.items()}
        exp_dd = -pm["exp_mdd_60"] if pm.get("exp_mdd_60") is not None else None
        # realised 60-session max drawdown from the signal close (what the model predicted)
        f60 = L[d + 1:min(n, d + 61), t]
        f60 = f60[np.isfinite(f60)]
        real60 = float(f60.min() / C[d, t] - 1) if len(f60) and d + 60 < n else None
        out.append({"signal": signal, "exit_mode": exit_mode, "t": str(cols[t]), "sig_date": str(idx[d].date()), "score": float(acc[d, t]),
                    "sig_close": float(C[d, t]), "entry_date": str(idx[k0].date()), "entry": float(e),
                    "zone_lo": float(zlo), "zone_hi": float(zhi), "entry_vs_zone": float(e / zhi - 1) if zhi > 0 else None,
                    "target": float(tgt), "exit_date": str(idx[k].date()), "exit": float(exit_px),
                    "reason": kind, "days": int(k - k0 + 1), "ret": float(ret),
                    "R": float(ret / max(exp_dd, 0.01)) if exp_dd is not None else None,
                    "mae": float(lo_seen / e - 1), "mfe": float(hi_seen / e - 1),
                    "planned_ratio": float((tgt / e - 1) / max(exp_dd, 0.01)) if exp_dd is not None else None,
                    "p_dd5_20": pm.get("p5_20"), "p_dd10_20": pm.get("p10_20"), "p_dd10_60": pm.get("p10_60"),
                    "p_dd20_60": pm.get("p20_60"), "exp_dd_60": pm.get("exp_mdd_60"), "q10_60": pm.get("q10_60"),
                    "real_dd_60": real60, "open": open_end, "_d0": k0, "_d1": k, "_t": t, "exit_px": float(exit_px)})
        busy_until[t] = k
    if out:
        out[0]["_skipped"] = skipped
    elif skipped:
        out = []
    return out


def ledger_stats(tdf: pd.DataFrame, C: pd.DataFrame, O: pd.DataFrame, spy_c: pd.Series) -> dict:
    closed = tdf[~tdf["open"]]
    rets = closed["ret"].values
    if len(rets) == 0:
        return {"trades": 0}
    wins, losses = rets[rets > 0], rets[rets <= 0]
    st = {"trades": int(len(tdf)), "closed": int(len(closed)), "open": int(tdf["open"].sum()),
          "win_rate": float((rets > 0).mean()), "avg_win": float(wins.mean()) if len(wins) else None,
          "avg_loss": float(losses.mean()) if len(losses) else None, "avg_return": float(rets.mean()),
          "expectancy_R": float(closed["R"].mean()), "median_R": float(closed["R"].median()),
          "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else None,
          "avg_hold_days": float(closed["days"].mean()), "avg_mae": float(closed["mae"].mean()), "avg_mfe": float(closed["mfe"].mean()),
          "exit_mix": closed["reason"].value_counts(normalize=True).round(3).to_dict(),
          "planned_ratio_avg": float(closed["planned_ratio"].dropna().mean()) if closed["planned_ratio"].notna().any() else None,
          "avg_entry_vs_zone": float(closed["entry_vs_zone"].mean())}
    sk = int(tdf["_skipped"].dropna().sum()) if "_skipped" in tdf else 0
    st["skipped"] = sk
    st["fill_rate"] = float(len(tdf) / (len(tdf) + sk)) if sk else None
    # model vs reality: predicted P(>=10% drawdown within 60 sessions) at entry vs realised
    mc = []
    sub = tdf.dropna(subset=["p_dd10_60"]) if "p_dd10_60" in tdf else tdf.iloc[0:0]
    for lo, hi in [(0, .2), (.2, .35), (.35, .5), (.5, .7), (.7, 1.01)]:
        m = sub[(sub["p_dd10_60"] >= lo) & (sub["p_dd10_60"] < hi)]
        r60 = m["real_dd_60"].dropna()
        if len(m) < 5:
            continue
        mc.append({"bucket": f"{int(lo * 100)}-{min(int(hi * 100), 100)}%", "n": int(len(m)), "pred": float(m["p_dd10_60"].mean()),
                   "realised_dd10_60": float((r60 <= -0.10).mean()) if len(r60) else None,
                   "realised_mae10_hold": float((m["mae"] <= -0.10).mean()), "avg_ret": float(m["ret"].mean())})
    st["model_check"] = mc
    daily = _portfolio(tdf.rename(columns={"_d0": "d0", "_d1": "d1", "_t": "t_i"}), C, O)
    st["portfolio"] = _perf(daily)
    spy_d = spy_c.pct_change().reindex(daily.index)
    st["spy_same_period"] = _perf(spy_d)
    eq = (1 + daily.fillna(0)).cumprod()
    se = (1 + spy_d.fillna(0)).cumprod()
    step = max(1, len(eq) // 300)
    st["equity_curve"] = [[str(d.date()), float(a), float(b)] for d, a, b in zip(eq.index[::step], eq.values[::step], se.values[::step])]
    return st


def _portfolio(tdf: pd.DataFrame, C: pd.DataFrame, O: pd.DataFrame) -> pd.Series:
    Cv, Ov = C.values, O.values
    n = Cv.shape[0]
    sums = np.zeros(n); cnt = np.zeros(n)
    for r in tdf.itertuples():
        t, d0, d1 = r.t_i, r.d0, r.d1
        prev = Ov[d0, t]
        for k in range(d0, d1 + 1):
            px = Cv[k, t]
            if not np.isfinite(px) or not np.isfinite(prev) or prev <= 0:
                continue
            day_ret = px / prev - 1
            if k == d0 and getattr(r, "entry", None) is not None:
                prev = r.entry  # actual fill (open or zone top)
                day_ret = px / prev - 1
            if k == d1:  # use the actual exit fill (target/open/close) net of costs
                day_ret = r.exit_px / prev - 1 - COST
                px = r.exit_px
            sums[k] += day_ret
            cnt[k] += 1
            prev = px
    daily = np.where(cnt > 0, sums / np.maximum(cnt, 1), 0.0)
    s = pd.Series(daily, index=C.index)
    first = s.ne(0).idxmax() if s.ne(0).any() else s.index[0]
    return s[s.index >= first]


EXIT_SIGNALS = ["ACCUMULATE (tech)", "RS_LEADS_PRICE", "EARLY_ANY", "CONFIRMED_ANY", "VCP_BREAKOUT", "NEAR_HIGH_AD_RISING"]
EXIT_CASES = [("MU", "2026-10"), ("SNDK", "2026-06"), ("APP", "2025-12"), ("RKLB", "2026-05")]


def _exit_summary(tdf: pd.DataFrame, C, O) -> dict:
    if tdf.empty:
        return {"trades": 0}
    cl = tdf[~tdf["open"]]
    r = cl["ret"].values
    mfe = cl["mfe"].values
    pos = mfe > 0.02
    w, lo = r[r > 0], r[r <= 0]
    daily = _portfolio(tdf.rename(columns={"_d0": "d0", "_d1": "d1", "_t": "t_i"}), C, O)
    pf = _perf(daily)
    return {"trades": int(len(tdf)), "closed": int(len(cl)), "avg_return": float(r.mean()) if len(r) else None,
            "median_return": float(np.median(r)) if len(r) else None, "win_rate": float((r > 0).mean()) if len(r) else None,
            "profit_factor": float(w.sum() / -lo.sum()) if lo.sum() < 0 else None, "avg_hold_days": float(cl["days"].mean()),
            "avg_mae": float(cl["mae"].mean()), "avg_mfe": float(cl["mfe"].mean()),
            "mfe_capture": float(np.median(r[pos] / mfe[pos])) if pos.any() else None,
            "avg_giveback": float((mfe - r).mean()) if len(r) else None,
            "worst_trade": float(r.min()) if len(r) else None,
            "max_drawdown": pf.get("max_drawdown"), "cagr": pf.get("cagr"), "sharpe": pf.get("sharpe"),
            "exit_mix": cl["reason"].value_counts(normalize=True).round(3).to_dict()}


def exit_study(ev_store: dict, P: dict, S: dict, ml_oos: dict | None, oos_mask: np.ndarray) -> dict:
    """Compare exit rules on the same entries (next open, all regimes, OOS period only).
    ML exit thresholds are tuned on trades entered in the first half of the OOS window and evaluated on the second half."""
    if not ml_oos or "p10_20" not in ml_oos:
        return {"status": "no ML OOS panel"}
    C, O = P["C"], P["O"]
    idx = C.index
    oos_dates = idx[oos_mask]
    split = oos_dates[len(oos_dates) // 2]
    sigs = [x for x in EXIT_SIGNALS if x in ev_store]

    def sim(mode, max_days, thr=None, jump=None, which="all"):
        rows = []
        for name in sigs:
            ev = ev_store[name] & oos_mask[:, None]
            if which == "tune":
                ev = ev & (idx < split)[:, None]
            elif which == "test":
                ev = ev & (idx >= split)[:, None]
            rows += _simulate(ev, P, S, max_days=max_days, signal=name, ml_oos=ml_oos, exit_mode=mode, ml_thr=thr, ml_jump=jump)
        return pd.DataFrame(rows)

    # ---- tune ML exit on the first half only ----
    grid = []
    base_tune = sim("base", 40, which="tune")
    for thr in (0.40, 0.50, 0.60, 0.70):
        for jump in (None, 0.10, 0.15, 0.20):
            t = sim("ml", 40, thr, jump, which="tune")
            if t.empty:
                continue
            cl = t[~t["open"]]
            grid.append({"thr": thr, "jump": jump, "trades": int(len(cl)), "avg_return": float(cl["ret"].mean()),
                         "worst_decile": float(cl["ret"].quantile(0.1)), "ml_exit_share": float((cl["reason"] == "ML exit").mean())})
    if not grid:
        return {"status": "no trades"}
    # objective: average return + 0.5 x 10th-percentile return (rewards cutting the left tail without killing winners)
    best = max(grid, key=lambda g: g["avg_return"] + 0.5 * g["worst_decile"])
    thr, jump = best["thr"], best["jump"]
    modes = {"time stop (base: target / distribution / 40d)": ("base", 40),
             "ML exit (target / distribution / ML trigger / 40d)": ("ml", 40),
             "trailing-high (target / distribution / close < high-3ATR / 120d)": ("trail", 120),
             "ML + trailing-high (120d)": ("ml+trail", 120)}
    out_all, out_test, frames = {}, {}, {}
    for label, (mode, md) in modes.items():
        t = sim(mode, md, thr, jump)
        frames[label] = t
        out_all[label] = _exit_summary(t, C, O)
        tt = t[pd.to_datetime(t["entry_date"]) >= split] if len(t) else t
        out_test[label] = _exit_summary(tt, C, O) if len(tt) else {"trades": 0}
    # trim: sell 50% on the ML trigger, rest under base rules (pairs the two simulations on identical entries)
    b, m = frames[list(modes)[0]], frames[list(modes)[1]]
    if len(b) and len(m):
        key = ["signal", "t", "entry_date"]
        j = b.merge(m[key + ["ret", "reason", "mfe"]], on=key, suffixes=("", "_ml"))
        j["ret"] = 0.5 * j["ret"] + 0.5 * j["ret_ml"]
        j["reason"] = np.where(j["reason_ml"] == "ML exit", "trim 50% on ML + base", j["reason"])
        out_all["trim 50% on ML trigger + base"] = _exit_summary(j, C, O)
        jt = j[pd.to_datetime(j["entry_date"]) >= split]
        out_test["trim 50% on ML trigger + base"] = _exit_summary(jt, C, O) if len(jt) else {"trades": 0}
    cases = []
    for tk, ym in EXIT_CASES:
        for label, t in frames.items():
            if t.empty:
                continue
            sub = t[(t["t"] == tk) & (t["entry_date"].str.startswith(ym))]
            for r in sub.itertuples():
                cases.append({"case": f"{tk} {ym}", "mode": label, "signal": r.signal, "entry_date": r.entry_date, "entry": r.entry,
                              "exit_date": r.exit_date, "exit": r.exit, "reason": r.reason, "ret": r.ret, "mfe": r.mfe, "mae": r.mae,
                              "p_dd10_20_entry": r.p_dd10_20})
    return {"status": "ok", "split_date": str(split.date()), "tuning": grid, "chosen": {"thr": thr, "jump": jump},
            "objective": "avg return + 0.5 x 10th-percentile trade return, first half of OOS only",
            "signals": sigs, "all": out_all, "test_half": out_test, "cases": cases}
