"""ML downside-risk model (replaces stop losses).

Predicts, per ticker per day, calibrated probabilities that price trades >=5% / >=10% / >=20%
below the current close within the next 20 and 60 sessions (using future LOWS), plus:
- expected max drawdown over 60 sessions (regression)  -> "ML-expected downside"
- 10th / 90th percentile 60-session forward return (quantile regression)

No look-ahead:
- features at date t use data <= t (same panels as the signal engine)
- walk-forward expanding-window folds with an embargo of 60 sessions between the end of the
  training labels and the test fold; sigmoid (Platt) calibration fitted on the most recent slice
  of each training window (never on test data)
- the classifier family is chosen by model_lab.py (walk-forward comparison of several models)
- out-of-sample (OOS) predictions are produced for every day in each test fold and are what
  the backtest/ledger uses; the live model is retrained on all labelled history (weekly).

Features are price/volume/accumulation based. The FINRA short-volume ratio is NOT a feature:
only ~20 days of daily files are fetched, so there is no point-in-time history to train on.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import brier_score_loss, roc_auc_score

import os

from . import model_lab
from .history import FLOW
from .model_lab import Platt, load_choice, make, run_lab, to_xs
from .util import CACHE, OUT, log, write_json

THRESH = [0.05, 0.10, 0.20]
HORIZ = [20, 60]
TARGETS = [f"p{int(t * 100)}_{h}" for h in HORIZ for t in THRESH]
UP_TARGETS = ["u60", "u120"]   # P(forward 60/120-session return ranks in the top decile of the liquid universe that day)
CLF_TARGETS = TARGETS + UP_TARGETS
FEATS = ["acc", "dist", "A1_moneyflow_divergence", "A2_chaikin_money_flow", "A3_up_down_volume",
         "A4_volatility_contraction", "A5_dryup_expansion", "A6_support_absorption", "A7_relative_strength",
         "A8_trend_structure", "D1_churn_no_progress", "D2_negative_divergence", "D3_lower_highs",
         "D4_rs_deterioration", "D5_down_up_volume", "D6_trend_breakdown", "D7_exhaustion", "D8_failed_breakouts",
         "ret20", "ret63", "rs63", "rs21", "ext", "rsi", "mfi", "cmf20", "obv_s", "ad_s", "udr", "atr_ratio", "bbw_n",
         "phase"]
EXTRA = ["atr_pct", "dd_hi252", "up_lo252", "ldv", "ret5", "vol_rv20", "spy_r63", "spy_vs200", "spy_rv20", "vix"]
MODEL_PATH = CACHE / "mlstore" / "v1_downside_model.joblib"   # persisted with the rest of the ML store (ml-store branch)


def build_features(P: dict, S: dict, spy: pd.Series, vix: pd.Series | None, flow: dict | None = None) -> dict[str, pd.DataFrame]:
    C, V = P["C"], P["V"]
    F = {k: S[k] for k in FEATS}
    F["phase"] = S["phase"].astype("float32")
    F["atr_pct"] = (S["atr14"] / C).astype("float32")
    F["dd_hi252"] = (C / S["hi252"] - 1).astype("float32")
    F["up_lo252"] = (C / S["lo252"] - 1).astype("float32")
    F["ldv"] = np.log1p((C * V).rolling(20, min_periods=10).mean()).astype("float32")
    F["ret5"] = (C / C.shift(5) - 1).astype("float32")
    F["vol_rv20"] = (C.pct_change().rolling(20, min_periods=15).std() * np.sqrt(252)).astype("float32")
    spy = spy.reindex(C.index).ffill()
    mk = {"spy_r63": spy / spy.shift(63) - 1, "spy_vs200": spy / spy.rolling(200, min_periods=150).mean() - 1,
          "spy_rv20": spy.pct_change().rolling(20).std() * np.sqrt(252),
          "vix": (vix.reindex(C.index).ffill() if vix is not None and len(vix) else spy * np.nan)}
    for k, s in mk.items():
        F[k] = pd.DataFrame(np.repeat(s.values[:, None], C.shape[1], axis=1), index=C.index, columns=C.columns, dtype="float32")
    for k in FLOW:   # India flow features (history.py); all-NaN if the archive history is unavailable
        F[k] = (flow[k].reindex(index=C.index, columns=C.columns).astype("float32") if flow and k in flow
                else pd.DataFrame(np.nan, index=C.index, columns=C.columns, dtype="float32"))
    return F


def build_labels(P: dict, valid: pd.DataFrame | None = None) -> dict[str, pd.DataFrame]:
    C, L = P["C"], P["L"]
    lab = {}
    for h in (60, 120):
        fr = (C.shift(-h) / C - 1)
        if valid is not None:
            fr = fr.where(valid)
        rk = fr.rank(axis=1, pct=True)
        lab[f"u{h}"] = (rk >= 0.9).astype("float32").where(fr.notna())
    for h in HORIZ:
        # min low over (t+1 .. t+h) relative to close at t
        fmin = L[::-1].rolling(h, min_periods=max(5, h // 2)).min()[::-1].shift(-1)
        mdd = fmin / C - 1
        complete = C.shift(-h).notna()
        mdd = mdd.where(complete)
        lab[f"mdd_{h}"] = mdd
        for t in THRESH:
            lab[f"p{int(t * 100)}_{h}"] = (mdd <= -t).astype("float32").where(mdd.notna())
    lab["fret_60"] = (C.shift(-60) / C - 1)
    # excess drawdown: worst 20% of the day's stocks by drawdown measured in units of their OWN volatility
    # (sigma * sqrt(h)); plain volatility has ~no skill here by construction, so this isolates real signal
    sig = C.pct_change().rolling(20, min_periods=15).std()
    for h in HORIZ:
        z = lab[f"mdd_{h}"] / (sig * np.sqrt(h))
        if valid is not None:
            z = z.where(valid)
        rk = z.rank(axis=1, pct=True)
        lab[f"ex{h}"] = (rk <= 0.2).astype("float32").where(z.notna())
    return lab


def cols_for(choice: dict) -> list[str]:
    return FEATS + EXTRA + (FLOW if choice.get("features") == "xsf" else [])


def _stack(F: dict, rows_mask: np.ndarray) -> np.ndarray:
    cols = cols_for(CHOICE)
    return np.column_stack([F[c].values[rows_mask] for c in cols]).astype("float32")


CHOICE = load_choice()   # model picked by the walk-forward model lab (model_lab.py)


def _clf():
    return make(CHOICE["model"], cols_for(CHOICE))


def _reg(loss="squared_error", q=None):
    kw = {"loss": loss}
    if q is not None:
        kw["quantile"] = q
    return HistGradientBoostingRegressor(max_iter=200, learning_rate=0.06, max_leaf_nodes=31,
                                         min_samples_leaf=200, l2_regularization=1.0, random_state=7, **kw)


def _fit_set(X, Y: dict, dates: np.ndarray):
    """Fit all models; sigmoid calibration on the most recent 20% of training dates."""
    dead = np.isnan(X).all(axis=0)
    if dead.any():   # e.g. VIX unavailable: constant column (never used for splits) instead of crashing the binner
        X = X.copy(); X[:, dead] = 0.0
    ud = np.unique(dates)
    cut = ud[int(len(ud) * 0.8)]
    tr, ca = dates < cut, dates >= cut
    models = {}
    for k in CLF_TARGETS:
        y = Y[k]
        ok = ~np.isnan(y)
        if ok.any():   # calibrate on the latest 20% of the dates that actually have this label (u120 ends earlier)
            udk = np.unique(dates[ok])
            ck = udk[int(len(udk) * 0.8)]
            tr, ca = dates < ck, dates >= ck
        if (tr & ok).sum() < 500 or (ca & ok).sum() < 100 or len(np.unique(y[tr & ok])) < 2:
            log.warning("ml: not enough labelled rows for %s; skipped", k)
            models[k] = (None, None)
            continue
        m = _clf().fit(X[tr & ok], y[tr & ok])
        raw = m.predict_proba(X[ca & ok])[:, 1]
        models[k] = (m, Platt().fit(raw, y[ca & ok]))   # sigmoid: monotone, never flattens the ranking
    for k, (loss, q, tgt) in {"exp_mdd_60": ("squared_error", None, "mdd_60"),
                              "q10_60": ("quantile", 0.10, "fret_60"), "q90_60": ("quantile", 0.90, "fret_60")}.items():
        y = Y[tgt]
        ok = ~np.isnan(y)
        if ok.sum() < 500:
            models[k] = (None, None); continue
        models[k] = (_reg(loss, q).fit(X[ok], y[ok]), None)
    return models


def _predict(models, X) -> dict[str, np.ndarray]:
    out = {}
    for k, (m, iso) in models.items():
        if m is None:
            out[k] = np.full(len(X), np.nan, dtype="float32")
        elif iso is not None:
            out[k] = iso.predict(m.predict_proba(X)[:, 1])
        else:
            out[k] = m.predict(X)
    # enforce monotonicity across thresholds (P(>=20%) <= P(>=10%) <= P(>=5%))
    for h in HORIZ:
        a, b, c = out[f"p5_{h}"], out[f"p10_{h}"], out[f"p20_{h}"]
        b = np.minimum(b, a); c = np.minimum(c, b)
        out[f"p10_{h}"], out[f"p20_{h}"] = b, c
    return out


def _training_matrix(F, LAB, valid: pd.DataFrame, date_idx: np.ndarray, sample_every: int = 3):
    n_d = len(valid.index)
    sel_dates = np.zeros(n_d, dtype=bool)
    sel_dates[date_idx[::sample_every]] = True
    mask = valid.values.astype(bool) & sel_dates[:, None] & LAB["mdd_60"].notna().values
    X = _stack(F, mask)
    Y = {k: LAB[k].values[mask].astype("float32") for k in CLF_TARGETS + ["mdd_60", "fret_60"]}
    d = np.repeat(np.arange(n_d)[:, None], valid.shape[1], axis=1)[mask]
    return X, Y, d


def walk_forward(F, LAB, valid: pd.DataFrame, warmup: int = 260, min_train: int = 250, n_folds: int = 4,
                 embargo: int = 60) -> tuple[dict[str, pd.DataFrame], dict]:
    """Expanding-window OOS predictions for every day in the test folds."""
    idx = valid.index
    n = len(idx)
    first_test = warmup + min_train + embargo
    if first_test >= n - 5:
        return {}, {"status": "insufficient history"}
    edges = np.linspace(first_test, n, n_folds + 1).astype(int)
    arrs = {k: np.full(valid.shape, np.nan, dtype="float32") for k in CLF_TARGETS + ["exp_mdd_60", "q10_60", "q90_60"]}
    folds = []
    for f in range(n_folds):
        a, b = edges[f], edges[f + 1]
        train_end = a - embargo  # labels for dates < train_end end before the test fold starts
        t0 = time.time()
        X, Y, d = _training_matrix(F, LAB, valid, np.arange(warmup, train_end))
        Y["u120"][d >= train_end - 60] = np.nan   # 120-session labels need a 120-session embargo
        log.info("ml fold %d matrix %s (%.1fs)", f + 1, X.shape, time.time() - t0)
        if len(X) < 5000:
            continue
        t0 = time.time()
        models = _fit_set(X, Y, d)
        test_mask = valid.values[a:b]
        rows = np.zeros(valid.shape, dtype=bool); rows[a:b] = test_mask
        Xt = _stack(F, rows)
        pr = _predict(models, Xt)
        for k, v in pr.items():
            arrs[k][rows] = v
        folds.append({"fold": f + 1, "train": f"{idx[warmup].date()}..{idx[train_end - 1].date()}", "test": f"{idx[a].date()}..{idx[b - 1].date()}",
                      "train_rows": int(len(X)), "secs": round(time.time() - t0, 1)})
        log.info("ml fold %d trained on %d rows (%.0fs)", f + 1, len(X), time.time() - t0)
    oos = {k: pd.DataFrame(v, index=idx, columns=valid.columns) for k, v in arrs.items()}
    # OOS evaluation (only where labels are complete)
    ev = {}
    for k in CLF_TARGETS:
        p = oos[k].values; y = LAB[k].values
        ok = ~np.isnan(p) & ~np.isnan(y)
        if ok.sum() < 1000 or len(np.unique(y[ok])) < 2:
            continue
        pp, yy = p[ok], y[ok]
        bins = np.clip((pp * 10).astype(int), 0, 9)
        rel = []
        for bi in range(10):
            m = bins == bi
            if m.sum() >= 50:
                rel.append({"bin": f"{bi * 10}-{bi * 10 + 10}%", "n": int(m.sum()), "pred": float(pp[m].mean()), "actual": float(yy[m].mean())})
        # skill: AUC, Brier vs climatology
        base = float(yy.mean())
        brier = float(brier_score_loss(yy, pp)); brier0 = float(brier_score_loss(yy, np.full_like(pp, base)))
        ev[k] = {"n": int(ok.sum()), "auc": float(roc_auc_score(yy, pp)), "brier": brier, "brier_climatology": brier0,
                 "brier_skill": 1 - brier / brier0 if brier0 > 0 else None, "base_rate": base, "mean_pred": float(pp.mean()),
                 "reliability": rel}
    for k, tgt in [("exp_mdd_60", "mdd_60"), ("q10_60", "fret_60"), ("q90_60", "fret_60")]:
        p = oos[k].values; y = LAB[tgt].values
        ok = ~np.isnan(p) & ~np.isnan(y)
        if ok.sum() < 1000:
            continue
        e = {"n": int(ok.sum()), "mae": float(np.abs(p[ok] - y[ok]).mean())}
        if k.startswith("q"):
            q = 0.10 if k == "q10_60" else 0.90
            e["coverage"] = float((y[ok] <= p[ok]).mean())
            e["target_coverage"] = q
        else:
            e["corr"] = float(np.corrcoef(p[ok], y[ok])[0, 1])
        ev[k] = e
    oos_start = str(idx[edges[0]].date())
    return oos, {"status": "ok", "folds": folds, "oos_start": oos_start, "eval": ev, "embargo": embargo,
                 "features": cols_for(CHOICE)}


def live_model(F, LAB, valid: pd.DataFrame, warmup: int = 260, max_age_days: int = 6, force: bool = False):
    """Load cached live model if fresh (< max_age_days), else retrain on all labelled history."""
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    if MODEL_PATH.exists() and not force:
        try:
            obj = joblib.load(MODEL_PATH)
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(obj["trained_utc"])).days
            if (age < max_age_days and obj.get("features") == cols_for(CHOICE) and set(CLF_TARGETS) <= set(obj["models"])
                    and obj.get("model_name") == CHOICE["model"] and obj.get("calibration") == "sigmoid"):
                return obj, {"status": "loaded", "trained_utc": obj["trained_utc"], "age_days": age, "train_rows": obj["rows"]}
        except Exception as e:  # noqa: BLE001
            log.warning("cached model unusable: %s", e)
    n = len(valid.index)
    X, Y, d = _training_matrix(F, LAB, valid, np.arange(warmup, n), sample_every=2)
    models = _fit_set(X, Y, d)
    obj = {"models": models, "trained_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "rows": int(len(X)),
           "model_name": CHOICE["model"], "calibration": "sigmoid",
           "features": cols_for(CHOICE), "label_end": str(valid.index[int(d.max())].date())}
    joblib.dump(obj, MODEL_PATH, compress=3)
    return obj, {"status": "retrained", "trained_utc": obj["trained_utc"], "age_days": 0, "train_rows": obj["rows"],
                 "label_end": obj["label_end"]}


def predict_latest(obj, F, valid_last: np.ndarray) -> dict[str, np.ndarray]:
    n = next(iter(F.values())).shape[0]
    rows = np.zeros((n, len(valid_last)), dtype=bool)
    rows[-1] = valid_last
    X = _stack(F, rows)
    return _predict(obj["models"], X)


def run_ml(P: dict, S: dict, spy: pd.Series, vix: pd.Series | None, valid: pd.DataFrame, light: bool = False,
           force: bool = False, prev_info: dict | None = None, flow: dict | None = None) -> dict:
    """Production downside model (v1). Returns {"oos", "info", "live", "p20_5ago"} (same contract as ml2.run_ml).

    Full mode: walk-forward OOS (4 expanding folds, 60-session embargo) + live model (reloaded if < 6 days old).
    Light mode: no walk-forward (no backtest in light runs); the previous run's validation block is reused.
    """
    global CHOICE
    t0 = time.time()
    F = build_features(P, S, spy, vix, flow)
    LAB = build_labels(P, valid)
    lab_info = None
    if not light and os.environ.get("ML_LAB") == "1":
        try:
            lab = run_lab(F, LAB, valid, P["C"], FEATS + EXTRA, FLOW)
            write_json(OUT / "_private" / "model_lab.json", lab)
            lab_info = {"status": lab.get("status"), "choice": lab.get("choice"), "secs": lab.get("secs")}
        except Exception as e:  # noqa: BLE001
            log.exception("model lab failed")
            lab_info = {"status": "failed", "error": str(e)[:200]}
    CHOICE = load_choice()
    if CHOICE.get("features") in ("xs", "xsf"):
        F = to_xs(F)
    oos, info = None, None
    if not light:
        oos, info = walk_forward(F, LAB, valid)
    elif prev_info and prev_info.get("status") == "ok":
        info = {k: v for k, v in prev_info.items() if k not in ("v2", "stale")}
    if not info or info.get("status") != "ok":
        info = info or {"status": "no validation available"}
    obj, lm = live_model(F, LAB, valid, force=force)
    cols = valid.columns
    m_now, m_prev = valid.iloc[-1].values.astype(bool), valid.iloc[-6].values.astype(bool)
    live = {k: pd.Series(v, index=cols[m_now]).reindex(cols) for k, v in predict_latest(obj, F, m_now).items()}
    F5 = {k: v.iloc[:-5] for k, v in F.items()}
    prev = pd.Series(predict_latest(obj, F5, m_prev)["p10_20"], index=cols[m_prev]).reindex(cols)
    info["live_model"] = lm
    info["model_version"] = "v2"
    info["model_choice"] = {k: CHOICE.get(k) for k in ("model", "features", "calibration", "selected_utc", "source", "beats_baseline")}
    info["model"] = (f"{model_lab.CANDIDATES[CHOICE['model']][1]}; picked by walk-forward model lab; sigmoid calibration; "
                     "drives downside probabilities, gates, ranking and exit risk")
    if lab_info:
        info["lab"] = {"status": lab_info.get("status"), "secs": lab_info.get("secs")}
    info["generated_secs"] = round(time.time() - t0, 1)
    return {"oos": oos, "info": info, "live": live, "p20_5ago": prev}
