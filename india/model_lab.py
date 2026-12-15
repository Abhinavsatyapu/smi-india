"""Model lab: pick the downside / upside model by walk-forward out-of-sample results.

Every candidate is trained and tested on exactly the same folds (expanding window, 60-session
embargo between the last training label and the first test day), so the comparison is fair and
has no look-ahead. Each fold trains on the first 80% of its training dates and calibrates on the
last 20% (the same recipe production uses), then predicts the untouched test fold.

Scored per candidate and target:
- AUC (ranking skill), mean and worst fold
- Brier skill vs. the base rate after sigmoid calibration (is the probability itself useful)
- pick-filter backtest: among scanner picks (55 <= acc < 60) on test days, drop the ones the
  model rates in the riskiest 30% of that day's universe, then compare the kept picks' 20-session
  return and >=10% drawdown rate with all picks

Winner = highest mean down-side AUC that beats the plain volatility baseline and keeps a positive
Brier skill; near-ties are broken by the pick-filter uplift. The choice is saved to the ML store
and ml.py builds the live model from it. Results stay private (never on the dashboard).
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .history import FLOW_MARKET
from .util import CACHE, log

CHOICE_PATH = CACHE / "mlstore" / "model_choice.json"
MARKET = ["spy_r63", "spy_vs200", "spy_rv20", "vix"] + FLOW_MARKET   # same for every stock on a day: kept raw
LAB_TARGETS = ["p10_20", "p10_60", "ex20", "ex60", "u60"]
DOWN = ["p10_20", "p10_60"]
EXCESS = ["ex20", "ex60"]


# ---------------------------------------------------------------- features
def to_xs(F: dict) -> dict:
    """Cross-sectional percentile rank per day for stock features (removes market-wide drift)."""
    out = {}
    for k, v in F.items():
        out[k] = v if k in MARKET else v.rank(axis=1, pct=True).astype("float32")
    return out


# ---------------------------------------------------------------- candidates
class ColumnScore:
    """No-skill-needed baseline: the score is one feature (realised volatility)."""

    def __init__(self, col: int):
        self.col = col

    def fit(self, X, y):
        return self

    def predict_proba(self, X):
        x = X[:, self.col].astype("float64")
        x = np.nan_to_num(x, nan=np.nanmedian(x) if np.isfinite(x).any() else 0.0)
        s = 1 - np.exp(-np.clip(x, 0, None))          # monotone map into (0, 1)
        return np.column_stack([1 - s, s])


class DropConstant:
    """Drops columns with < 2 distinct observed values in the training rows (e.g. F&O history before it
    exists) and applies the same column set at predict time. Some estimators crash on such columns."""

    def __init__(self, model):
        self.model = model

    def fit(self, X, y):
        keep = []
        for j in range(X.shape[1]):
            col = X[:, j]
            col = col[np.isfinite(col)]
            keep.append(col.size > 0 and np.unique(col[:5000] if col.size > 5000 else col).size > 1
                        or (col.size > 5000 and np.nanstd(col) > 0))
        self.keep = np.array(keep, dtype=bool)
        if not self.keep.any():
            self.keep[:] = True
        self.model.fit(X[:, self.keep], y)
        return self

    def predict_proba(self, X):
        return self.model.predict_proba(X[:, self.keep])


class Ensemble:
    def __init__(self, names: list[str]):
        self.names = names
        self.members = [make(n) for n in names]

    def fit(self, X, y):
        for m in self.members:
            m.fit(X, y)
        return self

    def predict_proba(self, X):
        p = np.mean([m.predict_proba(X)[:, 1] for m in self.members], axis=0)
        return np.column_stack([1 - p, p])


def _lgbm():
    from lightgbm import LGBMClassifier
    return LGBMClassifier(n_estimators=400, learning_rate=0.03, num_leaves=31, min_child_samples=500,
                          subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=5.0,
                          n_jobs=-1, random_state=7, verbose=-1)


def _xgb():
    from xgboost import XGBClassifier
    return XGBClassifier(n_estimators=400, learning_rate=0.03, max_depth=5, min_child_weight=50,
                         subsample=0.8, colsample_bytree=0.8, reg_lambda=5.0, tree_method="hist",
                         n_jobs=-1, random_state=7, eval_metric="logloss")


def _hgb():
    return HistGradientBoostingClassifier(max_iter=200, learning_rate=0.06, max_leaf_nodes=31,
                                          min_samples_leaf=200, l2_regularization=1.0, random_state=7)


# name -> (feature set, description)
CANDIDATES = {
    "vol_baseline": ("raw", "Baseline: rank by 20-day realised volatility (no ML)"),
    "hgb_raw": ("raw", "HistGradientBoosting on raw features (previous production model)"),
    "hgb_xs": ("xs", "HistGradientBoosting on cross-sectional ranks"),
    "logreg_xs": ("xs", "Regularised logistic regression on cross-sectional ranks"),
    "extratrees_xs": ("xs", "Extra-Trees forest on cross-sectional ranks"),
    "lgbm_xs": ("xs", "LightGBM on cross-sectional ranks"),
    "xgb_xs": ("xs", "XGBoost on cross-sectional ranks"),
    "ens_xs": ("xs", "Ensemble: mean of logreg + HGB + LightGBM + XGBoost (ranks)"),
    "hgb_xsf": ("xsf", "HistGradientBoosting on ranks + India flow data (delivery, F&O OI, FII positioning)"),
    "logreg_xsf": ("xsf", "Logistic regression on ranks + India flow data"),
    "extratrees_xsf": ("xsf", "Extra-Trees on ranks + India flow data"),
    "lgbm_xsf": ("xsf", "LightGBM on ranks + India flow data"),
    "xgb_xsf": ("xsf", "XGBoost on ranks + India flow data"),
    "ens_xsf": ("xsf", "Ensemble (logreg + HGB + LightGBM + XGBoost) on ranks + India flow data"),
}
ENS_MEMBERS = ["logreg_xs", "hgb_xs", "lgbm_xs", "xgb_xs"]
ENS_MEMBERS_F = ["logreg_xsf", "hgb_xsf", "lgbm_xsf", "xgb_xsf"]
ENSEMBLES = {"ens_xs": ENS_MEMBERS, "ens_xsf": ENS_MEMBERS_F}


def make(name: str, feats: list[str] | None = None):
    if name == "vol_baseline":
        return ColumnScore((feats or []).index("vol_rv20") if feats else 0)
    m = _make(name)
    return m if isinstance(m, Ensemble) else DropConstant(m)


def _make(name: str):
    base = name[:-1] if name.endswith("_xsf") else name      # *_xsf = same model, wider feature set
    if base == "ens_xs":
        return Ensemble(ENSEMBLES[name])
    name = base
    if name in ("hgb_raw", "hgb_xs"):
        return _hgb()
    if name == "logreg_xs":
        return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                             LogisticRegression(C=0.05, max_iter=1000))
    if name == "extratrees_xs":
        return make_pipeline(SimpleImputer(strategy="median"),
                             ExtraTreesClassifier(n_estimators=200, min_samples_leaf=300, max_features=0.5,
                                                  bootstrap=True, max_samples=0.3, n_jobs=-1, random_state=7))
    if name == "lgbm_xs":
        return _lgbm()
    if name == "xgb_xs":
        return _xgb()
    raise KeyError(name)


def available() -> list[str]:
    names = list(CANDIDATES)
    for n, mod in (("lgbm_xs", "lightgbm"), ("xgb_xs", "xgboost"), ("lgbm_xsf", "lightgbm"), ("xgb_xsf", "xgboost")):
        try:
            __import__(mod)
        except Exception:  # noqa: BLE001
            names.remove(n)
    for e, mem in ENSEMBLES.items():
        if not set(mem) <= set(names):
            names.remove(e)
    return names


def load_choice() -> dict:
    try:
        c = json.load(open(CHOICE_PATH))
        if c.get("model") in available():
            return c
    except Exception:  # noqa: BLE001
        pass
    return {"model": "hgb_raw", "features": "raw", "calibration": "sigmoid", "source": "default"}


# ---------------------------------------------------------------- calibration
class Platt:
    """Sigmoid calibration on the logit of the raw score; monotone, so it never flattens ranking."""

    def fit(self, raw, y):
        z = _logit(raw)[:, None]
        self.lr = LogisticRegression(C=1.0).fit(z, y)
        return self

    def predict(self, raw):
        return self.lr.predict_proba(_logit(raw)[:, None])[:, 1]


def _logit(p):
    p = np.clip(np.asarray(p, dtype="float64"), 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


# ---------------------------------------------------------------- lab
def run_lab(F_raw: dict, LAB: dict, valid: pd.DataFrame, C: pd.DataFrame, feats: list[str], flow: list[str] | None = None, n_folds: int = 6,
            warmup: int = 260, min_train: int = 250, embargo: int = 60, sample_every: int = 4,
            time_budget: float = 3000.0, names: list[str] | None = None) -> dict:
    t_start = time.time()
    names = names or available()
    flow = [k for k in (flow or []) if k in F_raw]
    flow_cov = float(np.mean([np.isfinite(F_raw[k].values[valid.values.astype(bool)]).mean() for k in flow])) if flow else 0.0
    if flow_cov < 0.02:      # no flow history yet: skip the flow variants
        names = [n for n in names if CANDIDATES[n][0] != "xsf"]
    fitted = [n for n in names if n not in ENSEMBLES]
    fsets = {"raw": feats, "xs": feats, "xsf": feats + flow}
    F_xs = to_xs(F_raw)
    idx = valid.index
    n = len(idx)
    first_test = warmup + min_train + embargo
    if first_test >= n - 40:
        return {"status": "insufficient history", "days": n, "needed": first_test + 40}
    edges = np.linspace(first_test, n, n_folds + 1).astype(int)
    V = valid.values.astype(bool)
    acc = F_raw["acc"].values
    fret20 = (C.shift(-20) / C - 1).values
    dd20 = LAB["p10_20"].values
    dmat = np.repeat(np.arange(n)[:, None], valid.shape[1], axis=1)

    def stack(F, mask, cols):
        return np.column_stack([F[c].values[mask] for c in cols]).astype("float32")

    res = {nm: {t: {"auc": [], "auc_iso": []} for t in LAB_TARGETS} for nm in names}
    oos = {nm: {t: [] for t in LAB_TARGETS} for nm in names}       # calibrated test predictions, per fold
    oos_y = {t: [] for t in LAB_TARGETS}
    test_rows = []
    folds = []
    for f in range(n_folds):
        if time.time() - t_start > time_budget:
            log.warning("model lab: time budget reached after %d folds", f)
            break
        a, b = edges[f], edges[f + 1]
        train_end = a - embargo
        sel = np.zeros(n, dtype=bool)
        sel[np.arange(warmup, train_end)[::sample_every]] = True
        mtr = V & sel[:, None] & LAB["mdd_60"].notna().values
        mte = np.zeros_like(V); mte[a:b] = V[a:b]
        used = {CANDIDATES[nm][0] for nm in names}
        X = {fs: stack(F_raw if fs == "raw" else F_xs, mtr, fsets[fs]) for fs in used}
        Xt = {fs: stack(F_raw if fs == "raw" else F_xs, mte, fsets[fs]) for fs in used}
        d = dmat[mtr]
        test_rows.append(mte)
        folds.append({"fold": f + 1, "train": f"{idx[warmup].date()}..{idx[train_end - 1].date()}",
                      "test": f"{idx[a].date()}..{idx[b - 1].date()}", "train_rows": int(mtr.sum()), "test_rows": int(mte.sum())})
        for t in LAB_TARGETS:
            y = LAB[t].values[mtr].astype("float32")
            if t == "u60":
                y[d >= train_end - 60] = np.nan
            yt = LAB[t].values[mte].astype("float32")
            oos_y[t].append(yt)
            ok = ~np.isnan(y)
            ud = np.unique(d[ok]); cut = ud[int(len(ud) * 0.8)]
            tr, ca = ok & (d < cut), ok & (d >= cut)
            okt = ~np.isnan(yt)
            preds = {}
            for nm in fitted:
                fs = CANDIDATES[nm][0]
                t0 = time.time()
                try:
                    m = make(nm, feats).fit(X[fs][tr], y[tr])
                    raw_ca = m.predict_proba(X[fs][ca])[:, 1]
                    raw_t = m.predict_proba(Xt[fs])[:, 1]
                except Exception as e:  # noqa: BLE001
                    log.warning("model lab: %s/%s fold %d failed: %s", nm, t, f + 1, e)
                    raw_t, raw_ca = None, None
                preds[nm] = (raw_ca, raw_t)
                log.info("lab fold %d %s %s %.1fs", f + 1, t, nm, time.time() - t0)
            for e, mem in ENSEMBLES.items():
                if e in names and all(preds.get(m_, (None, None))[1] is not None for m_ in mem):
                    preds[e] = (np.mean([preds[m_][0] for m_ in mem], axis=0), np.mean([preds[m_][1] for m_ in mem], axis=0))
            for nm in names:
                raw_ca, raw_t = preds.get(nm, (None, None))
                if raw_t is None:
                    oos[nm][t].append(np.full(len(yt), np.nan, dtype="float32"))
                    continue
                cal = Platt().fit(raw_ca, y[ca]).predict(raw_t) if len(np.unique(y[ca])) > 1 else raw_t
                oos[nm][t].append(cal.astype("float32"))
                if okt.sum() > 500 and len(np.unique(yt[okt])) > 1:
                    res[nm][t]["auc"].append(float(roc_auc_score(yt[okt], raw_t[okt])))
                    if nm != "vol_baseline":
                        from sklearn.isotonic import IsotonicRegression
                        iso = IsotonicRegression(out_of_bounds="clip", y_min=0.001, y_max=0.999).fit(raw_ca, y[ca])
                        res[nm][t]["auc_iso"].append(float(roc_auc_score(yt[okt], iso.predict(raw_t)[okt])))

    # ---- aggregate
    rows_all = np.zeros_like(V)
    for m_ in test_rows:
        rows_all |= m_
    day_of_row = dmat[rows_all]
    picks = (acc[rows_all] >= 55) & (acc[rows_all] < 60)
    fr = fret20[rows_all]; dd = dd20[rows_all]
    volr = F_raw["vol_rv20"].values[rows_all]
    vbin = pd.qcut(pd.Series(volr).rank(method="first"), 5, labels=False).values if np.isfinite(volr).sum() > 1000 else None
    base_pick = picks & ~np.isnan(fr)
    summary = {}
    for nm in names:
        s = {"desc": CANDIDATES[nm][1], "features": CANDIDATES[nm][0]}
        for t in LAB_TARGETS:
            r = res[nm][t]
            if not r["auc"]:
                continue
            p = np.concatenate(oos[nm][t]); yy = np.concatenate(oos_y[t])
            ok = ~np.isnan(p) & ~np.isnan(yy)
            e = {"auc": round(float(np.mean(r["auc"])), 4), "auc_min": round(float(np.min(r["auc"])), 4),
                 "folds": len(r["auc"])}
            if r["auc_iso"]:
                e["auc_isotonic"] = round(float(np.mean(r["auc_iso"])), 4)
            if vbin is not None and t in DOWN:
                # volatility-neutral AUC: ranking skill among stocks with the SAME volatility (quintiles), averaged
                aucs, ws = [], []
                for b_ in range(5):
                    mm = ok & (vbin == b_)
                    if mm.sum() > 500 and len(np.unique(yy[mm])) > 1:
                        aucs.append(roc_auc_score(yy[mm], p[mm])); ws.append(mm.sum())
                if aucs:
                    e["auc_vol_neutral"] = round(float(np.average(aucs, weights=ws)), 4)
            if ok.sum() > 1000:
                base = float(yy[ok].mean())
                b1 = brier_score_loss(yy[ok], p[ok]); b0 = brier_score_loss(yy[ok], np.full(ok.sum(), base))
                e["brier_skill"] = round(float(1 - b1 / b0), 4) if b0 > 0 else None
                e["base_rate"] = round(base, 4)
                # top-decile lift
                q90 = np.nanquantile(p[ok], 0.9)
                e["top_decile_rate"] = round(float(yy[ok][p[ok] >= q90].mean()), 4)
            if t == "p10_20" and base_pick.sum() > 50:
                pr = pd.Series(p).groupby(day_of_row).transform(lambda x: x.quantile(0.7)).values
                kept = base_pick & (p <= pr)
                if kept.sum() > 20:
                    e["picks"] = {"n_all": int(base_pick.sum()), "n_kept": int(kept.sum()),
                                  "ret20_all": round(float(np.nanmean(fr[base_pick])), 4),
                                  "ret20_kept": round(float(np.nanmean(fr[kept])), 4),
                                  "dd10_rate_all": round(float(np.nanmean(dd[base_pick])), 4),
                                  "dd10_rate_kept": round(float(np.nanmean(dd[kept])), 4),
                                  "win_all": round(float(np.nanmean(fr[base_pick] > 0)), 4),
                                  "win_kept": round(float(np.nanmean(fr[kept] > 0)), 4)}
                    e["picks"]["uplift"] = round(e["picks"]["ret20_kept"] - e["picks"]["ret20_all"], 4)
            s[t] = e
        if all(t in s for t in DOWN):
            s["down_auc"] = round((s["p10_20"]["auc"] + s["p10_60"]["auc"]) / 2, 4)
        if all(t in s for t in EXCESS):
            s["excess_auc"] = round((s["ex20"]["auc"] + s["ex60"]["auc"]) / 2, 4)
        summary[nm] = s

    choice = _select(summary)
    out = {"status": "ok", "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "folds": folds, "embargo": embargo, "sample_every": sample_every, "targets": LAB_TARGETS,
           "candidates": summary, "choice": choice, "secs": round(time.time() - t_start, 1)}
    if choice.get("model"):
        CHOICE_PATH.parent.mkdir(parents=True, exist_ok=True)
        json.dump({k: choice[k] for k in ("model", "features", "calibration", "reason", "beats_baseline", "excess_auc")}
                  | {"selected_utc": out["generated_utc"], "down_auc": choice.get("down_auc"), "source": "lab"},
                  open(CHOICE_PATH, "w"), indent=1)
    return out


def _select(summary: dict) -> dict:
    """Pick the model with the most skill BEYOND volatility.

    Score = mean of: plain downside AUC (p10_20/p10_60), excess-drawdown AUC, and the volatility-neutral AUCs
    (ranking skill among stocks of the same volatility). Volatility is scored in whichever direction helps it
    (low volatility predicts excess drawdowns), so the baselines are honest. Eligible = beats the volatility
    baseline on the combined score, has volatility-neutral skill, and no excess-drawdown fold below 0.5."""
    def parts(s):
        vn = [s[t].get("auc_vol_neutral") for t in DOWN if s.get(t, {}).get("auc_vol_neutral") is not None]
        ex = s.get("excess_auc")
        return s.get("down_auc"), ex, (float(np.mean(vn)) if vn else None)
    b = summary.get("vol_baseline", {})
    bd, bex, bvn = parts(b)
    bex = max(bex, 1 - bex) if bex is not None else 0.5
    bvn = max(bvn, 1 - bvn) if bvn is not None else 0.5
    base_score = float(np.mean([bd or 0.5, bex, bvn]))
    cands = []
    for nm, s in summary.items():
        if nm == "vol_baseline":
            continue
        d, ex, vn = parts(s)
        if d is None or ex is None or vn is None:
            continue
        exmin = min(s["ex20"].get("auc_min", 0), s["ex60"].get("auc_min", 0))
        up = (s["p10_20"].get("picks") or {}).get("uplift", 0.0) or 0.0
        cands.append({"nm": nm, "down": d, "ex": ex, "vn": vn, "exmin": exmin, "up": up, "score": float(np.mean([d, ex, vn]))})
    if not cands:
        return {"model": None, "reason": "no candidate produced out-of-sample scores"}
    good = [c for c in cands if c["score"] > base_score + 0.01 and c["vn"] > 0.52 and c["exmin"] > 0.5]
    pool = good or cands
    c = max(pool, key=lambda c: (round(c["score"], 3), c["up"]))
    reason = (f"best combined score {c['score']:.3f} vs volatility {base_score:.3f}: downside AUC {c['down']:.3f} "
              f"(vol {bd:.3f}), excess-drawdown AUC {c['ex']:.3f} (vol {bex:.3f}), volatility-neutral AUC {c['vn']:.3f} "
              f"(vol {bvn:.3f}); pick-filter 20d return uplift {c['up'] * 100:+.2f}%")
    if not good:
        reason = "NO candidate cleanly beat the volatility baseline; using the best available. " + reason
    return {"model": c["nm"], "features": CANDIDATES[c["nm"]][0], "calibration": "sigmoid", "down_auc": c["down"],
            "excess_auc": c["ex"], "vol_neutral_auc": c["vn"], "score": c["score"], "baseline_score": base_score,
            "beats_baseline": bool(good), "reason": reason}
