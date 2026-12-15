"""Multi-model research engine (shadow / research only).

Everything is evaluated on the SAME chronological walk-forward folds (expanding window, 60-session
embargo between the last training label and the first test day) and the SAME label definitions:

  pX_H   : maximum adverse excursion - the lowest intraday low over the next H sessions is at least X%
           below today's close (decline from the prediction date, not from a later peak)
  uH     : forward H-session close-to-close return in the top 10% of that day's universe (u60_5: top 5%)
  ex20   : 20-session drawdown in the worst 20% of the day after scaling by the stock's own volatility

Base models (each calibrated with Platt scaling on the last 20% of its training window):
  vol_baseline (no ML), v1_design (HistGradientBoosting on raw features = US/India production v1 design),
  logreg, random_forest, extratrees, lightgbm, lightgbm_v2like (v2 params + recency weighting),
  xgboost, catboost, and xgb_ranker (XGBoost learning-to-rank by date) for the upside targets.
Regime: rule regime (bull / bear / sideways x high / low volatility) and a 3-state Gaussian HMM fitted
only on each fold's training dates and forward-filtered (no smoothing, so no look-ahead).
Second level (trained only on EARLIER folds' out-of-fold predictions, never in-sample):
  stack_logit  - logistic regression on model logits + regime dummies + model x regime interactions
  bma          - Bayesian-model-averaging-style weights from earlier folds' log loss
  mean_all     - plain average (reference)
All second-level models are scored on folds 2..K, and so is every base model in the comparison table.
"""
from __future__ import annotations

import time
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from india.model_lab import DropConstant, Platt

warnings.filterwarnings("ignore")

CORE_T = ["p10_20", "p20_20", "p10_60", "u60"]
EXT_T = ["p15_20", "p30_60", "u20", "u60_5", "ex20"]
UP_T = {"u60", "u20", "u60_5"}
CORE_M = ["vol_baseline", "v1_design", "logreg", "random_forest", "extratrees", "lightgbm", "lightgbm_v2like",
          "xgboost", "catboost"]
EXT_M = ["vol_baseline", "v1_design", "logreg", "lightgbm", "xgboost"]
MARKET_X = ["spy_r63", "spy_vs200", "spy_rv20", "vix", "spy_r20", "breadth50", "breadth_chg10", "vix_z252",
            "vix_chg5", "rg_bull", "rg_bear", "rg_hivol", "hmm_p_bull", "hmm_p_bear"]


# ------------------------------------------------------------------ data prep
def extra_features(P, spy, vix, valid) -> dict:
    C = P["C"]
    idx, cols = C.index, C.columns
    rep = lambda s: pd.DataFrame(np.repeat(np.asarray(s, dtype="float32")[:, None], len(cols), axis=1), index=idx, columns=cols)  # noqa: E731
    d = C.diff()
    up, dn = d.clip(lower=0).ewm(alpha=1 / 14, min_periods=14).mean(), (-d.clip(upper=0)).ewm(alpha=1 / 14, min_periods=14).mean()
    out = {"rsi14": (100 - 100 / (1 + up / dn)).astype("float32")}
    r, rm = C.pct_change(), spy.pct_change()
    cov = r.rolling(120, min_periods=60).cov(rm)
    out["beta120"] = (cov.div(rm.rolling(120, min_periods=60).var(), axis=0)).astype("float32")
    above = (C > C.rolling(50, min_periods=40).mean()).where(valid)
    br = above.mean(axis=1)
    out["breadth50"], out["breadth_chg10"] = rep(br), rep(br - br.shift(10))
    out["spy_r20"] = rep(spy / spy.shift(20) - 1)
    if vix is not None:
        v = vix.reindex(idx).ffill()
        out["vix_z252"] = rep((v - v.rolling(252, min_periods=120).mean()) / v.rolling(252, min_periods=120).std())
        out["vix_chg5"] = rep(v / v.shift(5) - 1)
    else:
        out["vix_z252"] = out["vix_chg5"] = rep(np.full(len(idx), np.nan))
    return out


def rule_regime(spy: pd.Series) -> pd.DataFrame:
    s200 = spy.rolling(200, min_periods=150).mean()
    r63 = spy / spy.shift(63) - 1
    rv = np.log(spy).diff().rolling(20, min_periods=15).std()
    hi = rv > rv.rolling(252, min_periods=120).median()
    bull = (spy > s200) & (r63 > 0)
    bear = (spy < s200) & (r63 < 0)
    lab = np.where(bull, "bull", np.where(bear, "bear", "sideways"))
    return pd.DataFrame({"regime": lab, "bull": bull.astype(float), "bear": bear.astype(float), "hivol": hi.astype(float)}, index=spy.index)


def hmm_filtered(spy: pd.Series, train_end_pos: int) -> pd.DataFrame:
    """Fit a 3-state Gaussian HMM on training dates only; forward-filter P(state | data <= t)."""
    from hmmlearn.hmm import GaussianHMM
    lr = np.log(spy).diff()
    rv = lr.rolling(20, min_periods=15).std()
    X = pd.concat([lr, rv], axis=1).dropna()
    pos = spy.index.get_indexer(X.index)
    tr = X.values[pos < train_end_pos]
    out = pd.DataFrame(np.nan, index=spy.index, columns=["hmm_p_bull", "hmm_p_bear"])
    if len(tr) < 300:
        return out
    m = GaussianHMM(n_components=3, covariance_type="diag", n_iter=200, random_state=7).fit(tr)
    logB = m._compute_log_likelihood(X.values)
    logA = np.log(m.transmat_ + 1e-12)
    a = np.log(m.startprob_ + 1e-12) + logB[0]
    filt = np.empty_like(logB)
    for t in range(len(logB)):
        if t:
            a = logB[t] + np.logaddexp.reduce(a[:, None] + logA, axis=0)
        a = a - np.logaddexp.reduce(a)
        filt[t] = np.exp(a)
    order = np.argsort(m.means_[:, 0])               # by mean daily return: bear, middle, bull
    out.loc[X.index, "hmm_p_bear"] = filt[:, order[0]]
    out.loc[X.index, "hmm_p_bull"] = filt[:, order[-1]]
    return out


def extra_labels(P, valid, LAB) -> dict:
    C = P["C"]
    L = dict(LAB)
    L["p15_20"] = (LAB["mdd_20"] <= -0.15).astype("float32").where(LAB["mdd_20"].notna())
    L["p30_60"] = (LAB["mdd_60"] <= -0.30).astype("float32").where(LAB["mdd_60"].notna())
    for h, q, name in ((20, 0.9, "u20"), (60, 0.95, "u60_5")):
        fr = (C.shift(-h) / C - 1).where(valid)
        L[name] = (fr.rank(axis=1, pct=True) >= q).astype("float32").where(fr.notna())
    L["fret_20"] = (C.shift(-20) / C - 1)
    return L


# ------------------------------------------------------------------ models
class VolScore:
    def __init__(self, j):
        self.j = j

    def fit(self, X, y, **k):
        return self

    def predict_proba(self, X):
        x = np.nan_to_num(X[:, self.j].astype("float64"), nan=np.nanmedian(X[:, self.j]))
        s = 1 - np.exp(-np.clip(x, 0, None))
        return np.column_stack([1 - s, s])


class Ranker:
    """XGBoost learning-to-rank by date on forward return; score -> monotone (0, 1)."""

    def __init__(self):
        from xgboost import XGBRanker
        self.m = XGBRanker(objective="rank:ndcg", n_estimators=300, learning_rate=0.05, max_depth=5, min_child_weight=50,
                           subsample=0.8, colsample_bytree=0.8, tree_method="hist", n_jobs=-1, random_state=7)

    def fit(self, X, y, groups=None, rel=None, **k):
        o = np.argsort(groups, kind="stable")
        _, cnt = np.unique(groups[o], return_counts=True)
        self.m.fit(np.nan_to_num(X[o], nan=0.5), rel[o].astype(int), group=cnt)
        return self

    def predict_proba(self, X):
        s = self.m.predict(np.nan_to_num(X, nan=0.5))
        p = 1 / (1 + np.exp(-np.clip(s, -20, 20)))
        return np.column_stack([1 - p, p])


def make(name: str, j_vol: int):
    if name == "vol_baseline":
        return VolScore(j_vol)
    if name == "xgb_ranker":
        return Ranker()
    if name == "v1_design":
        m = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.06, max_leaf_nodes=31, min_samples_leaf=200,
                                           l2_regularization=1.0, random_state=7)
    elif name == "logreg":
        m = make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(C=0.05, max_iter=1000))
    elif name == "random_forest":
        m = make_pipeline(SimpleImputer(strategy="median"), RandomForestClassifier(
            n_estimators=200, min_samples_leaf=300, max_features="sqrt", max_samples=0.3, n_jobs=-1, random_state=7))
    elif name == "extratrees":
        m = make_pipeline(SimpleImputer(strategy="median"), ExtraTreesClassifier(
            n_estimators=200, min_samples_leaf=300, max_features=0.5, bootstrap=True, max_samples=0.3, n_jobs=-1, random_state=7))
    elif name in ("lightgbm", "lightgbm_v2like"):
        from lightgbm import LGBMClassifier
        if name == "lightgbm":
            m = LGBMClassifier(n_estimators=400, learning_rate=0.03, num_leaves=31, min_child_samples=500, subsample=0.8,
                               subsample_freq=1, colsample_bytree=0.8, reg_lambda=5.0, n_jobs=-1, random_state=7, verbose=-1)
        else:   # US v2 published params: num_leaves 63, min_child 2000, 250 trees, lr 0.06, half-life 1460d
            m = LGBMClassifier(n_estimators=250, learning_rate=0.06, num_leaves=63, min_child_samples=2000, subsample=0.8,
                               subsample_freq=1, colsample_bytree=0.8, n_jobs=-1, random_state=7, verbose=-1)
    elif name == "xgboost":
        from xgboost import XGBClassifier
        m = XGBClassifier(n_estimators=400, learning_rate=0.03, max_depth=5, min_child_weight=50, subsample=0.8,
                          colsample_bytree=0.8, reg_lambda=5.0, tree_method="hist", n_jobs=-1, random_state=7, eval_metric="logloss")
    elif name == "catboost":
        from catboost import CatBoostClassifier
        m = CatBoostClassifier(iterations=300, depth=6, learning_rate=0.08, l2_leaf_reg=5, thread_count=-1, verbose=False,
                               random_seed=7, allow_writing_files=False)
    else:
        raise KeyError(name)
    return DropConstant(m)


# ------------------------------------------------------------------ metrics
def ece(y, p, bins=10):
    q = np.clip((p * bins).astype(int), 0, bins - 1)
    e = 0.0
    for b in range(bins):
        m = q == b
        if m.any():
            e += m.mean() * abs(y[m].mean() - p[m].mean())
    return float(e)


def prec_at(y, p, day, frac):
    df = pd.DataFrame({"y": y, "p": p, "d": day})
    r = df.groupby("d")["p"].rank(ascending=False, pct=True)
    sel = r <= frac
    prec = float(df["y"][sel].mean()) if sel.any() else np.nan
    rec = float(df["y"][sel].sum() / max(df["y"].sum(), 1))
    return prec, rec


def block_boot_diff(y, pa, pb, day, n=100, seed=7, max_rows=300000):
    """95% CI of AUC(a) - AUC(b), resampling whole dates (keeps cross-sectional dependence)."""
    rng = np.random.default_rng(seed)
    if len(y) > max_rows:
        s = rng.choice(len(y), max_rows, replace=False)
        y, pa, pb, day = y[s], pa[s], pb[s], day[s]
    ud = np.unique(day)
    pos = {d: np.where(day == d)[0] for d in ud}
    diffs = []
    for _ in range(n):
        ii = np.concatenate([pos[d] for d in rng.choice(ud, len(ud), replace=True)])
        yy = y[ii]
        if len(np.unique(yy)) < 2:
            continue
        diffs.append(roc_auc_score(yy, pa[ii]) - roc_auc_score(yy, pb[ii]))
    return (float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5))) if diffs else (None, None)


def score(y, p, day, regime):
    ok = np.isfinite(y) & np.isfinite(p)
    y, p, day, regime = y[ok], p[ok], day[ok], regime[ok]
    if len(np.unique(y)) < 2:
        return None
    base = float(y.mean())
    pc = np.clip(p, 1e-4, 1 - 1e-4)
    out = {"n": int(len(y)), "base_rate": round(base, 4), "auc": round(float(roc_auc_score(y, p)), 4),
           "pr_auc": round(float(average_precision_score(y, p)), 4),
           "brier_skill": round(float(1 - brier_score_loss(y, pc) / brier_score_loss(y, np.full(len(y), base))), 4),
           "log_loss": round(float(log_loss(y, pc)), 4), "ece": round(ece(y, pc), 4)}
    for f in (0.05, 0.10):
        pr, rc = prec_at(y, p, day, f)
        out[f"prec_at_{int(f * 100)}"], out[f"recall_at_{int(f * 100)}"] = round(pr, 4), round(rc, 4)
    # precision / recall / F1 / specificity at the top-10%-per-day decision rule
    r = pd.Series(p).groupby(day).rank(ascending=False, pct=True).values <= 0.10
    tp, fp = float((r & (y == 1)).sum()), float((r & (y == 0)).sum())
    fn, tn = float((~r & (y == 1)).sum()), float((~r & (y == 0)).sum())
    prec, rec = tp / max(tp + fp, 1), tp / max(tp + fn, 1)
    out.update({"f1_top10": round(2 * prec * rec / max(prec + rec, 1e-9), 4), "specificity_top10": round(tn / max(tn + fp, 1), 4),
                "false_pos_rate_top10": round(fp / max(fp + tn, 1), 4)})
    out["by_regime"] = {}
    for g in ("bull", "bear", "sideways"):
        m = regime == g
        if m.sum() > 2000 and len(np.unique(y[m])) > 1:
            out["by_regime"][g] = {"auc": round(float(roc_auc_score(y[m], p[m])), 4), "n": int(m.sum())}
    return out


# ------------------------------------------------------------------ engine
def run(F_raw: dict, base_feats: list[str], extra: dict, LAB: dict, valid: pd.DataFrame, spy: pd.Series,
        n_folds=5, warmup=260, min_train=250, embargo=60, sample_every=12, test_every=2, time_budget=16000.0, log=print):
    t_start = time.time()
    idx = valid.index
    n = len(idx)
    rg = rule_regime(spy.reindex(idx))
    # feature sets: v1_design = raw base features (production design); others = ranks + extras + regime
    stock_new = [f for f in base_feats if f not in MARKET_X] + ["rsi14", "beta120"]
    allF = dict(F_raw); allF.update(extra)
    xs = {k: (allF[k].rank(axis=1, pct=True).astype("float32")) for k in stock_new}
    V = valid.values.astype(bool)
    dmat = np.repeat(np.arange(n)[:, None], valid.shape[1], axis=1)
    edges = np.linspace(warmup + min_train + embargo, n, n_folds + 1).astype(int)
    fret20, fret60 = LAB["fret_20"].values, LAB["fret_60"].values
    targets = CORE_T + EXT_T
    models_for = {t: (CORE_M if t in CORE_T else EXT_M) + (["xgb_ranker"] if t in UP_T else []) for t in targets}
    store = {t: {m: [] for m in models_for[t]} for t in targets}
    ys, days, regs, foldid = {t: [] for t in targets}, [], [], []
    fold_info, timing = [], {}
    j_vol = base_feats.index("vol_rv20")
    for f in range(n_folds):
        if time.time() - t_start > time_budget:
            log("time budget reached"); break
        a, b = edges[f], edges[f + 1]
        tre = a - embargo
        hmm = hmm_filtered(spy.reindex(idx), tre)
        mk = {"rg_bull": rg["bull"].values, "rg_bear": rg["bear"].values, "rg_hivol": rg["hivol"].values,
              "hmm_p_bull": hmm["hmm_p_bull"].values, "hmm_p_bear": hmm["hmm_p_bear"].values}
        sel = np.zeros(n, bool); sel[np.arange(warmup, tre)[::sample_every]] = True
        mtr = V & sel[:, None] & LAB["mdd_60"].notna().values
        tsel = np.zeros(n, bool); tsel[np.arange(a, b)[::test_every]] = True
        mte = V & tsel[:, None]
        mk_cols = [c for c in MARKET_X if c in allF or c in mk]

        def build(mask):
            raw = np.column_stack([F_raw[c].values[mask] for c in base_feats]).astype("float32")
            new = [xs[c].values[mask] for c in stock_new]
            dm = dmat[mask]
            for c in mk_cols:
                new.append(mk[c][dm] if c in mk else allF[c].values[mask])
            return raw, np.column_stack(new).astype("float32"), dm
        Xr, Xn, d = build(mtr)
        Xr_t, Xn_t, d_t = build(mte)
        fold_info.append({"fold": f + 1, "train": f"{idx[warmup].date()}..{idx[tre - 1].date()}",
                          "test": f"{idx[a].date()}..{idx[b - 1].date()}", "train_rows": int(len(Xr)), "test_rows": int(len(Xr_t))})
        days.append(d_t); regs.append(rg["regime"].values[d_t]); foldid.append(np.full(len(d_t), f))
        ud = np.unique(d); cut = ud[int(len(ud) * 0.8)]
        for t in targets:
            y = LAB[t].values[mtr].astype("float32")
            if t.startswith("u"):
                h = 20 if t == "u20" else 60
                y[d >= tre - h] = np.nan
            yt = LAB[t].values[mte].astype("float32")
            ys[t].append(yt)
            ok = np.isfinite(y)
            tr, ca = ok & (d < cut), ok & (d >= cut)
            for m in models_for[t]:
                t0 = time.time()
                try:
                    X, Xt = (Xr, Xr_t) if m in ("v1_design", "vol_baseline") else (Xn, Xn_t)
                    est = make(m, j_vol)
                    kw = {}
                    if m == "xgb_ranker":
                        fr = (fret20 if t == "u20" else fret60)[mtr]
                        okr = tr & np.isfinite(fr)
                        rel = pd.Series(fr[okr]).groupby(d[okr]).rank(pct=True).values
                        est.fit(X[okr], None, groups=d[okr], rel=np.minimum((rel * 5).astype(int), 4))
                    elif m == "lightgbm_v2like":   # recency weighting, half-life 1460 calendar days (~1008 sessions)
                        Xtr = X[tr]
                        w = 0.5 ** ((d[tr].max() - d[tr]) / (1460 * 252 / 365))
                        est.keep = np.array([np.isfinite(Xtr[:, j_]).any() and np.nanstd(Xtr[:, j_]) > 0 for j_ in range(X.shape[1])])
                        est.model.fit(Xtr[:, est.keep], y[tr], sample_weight=w)
                    else:
                        est.fit(X[tr], y[tr])
                    raw_ca, raw_t = est.predict_proba(X[ca])[:, 1], est.predict_proba(Xt)[:, 1]
                    cal = Platt().fit(raw_ca, y[ca]).predict(raw_t) if len(np.unique(y[ca])) > 1 else raw_t
                except Exception as e:  # noqa: BLE001
                    log(f"  {m}/{t} fold {f + 1} failed: {e}")
                    cal = np.full(len(yt), np.nan)
                store[t][m].append(cal.astype("float32"))
                timing[m] = timing.get(m, 0) + time.time() - t0
            log(f"fold {f + 1} {t} done ({time.time() - t_start:.0f}s)")
    K = len(fold_info)
    day_all, reg_all, fid = np.concatenate(days), np.concatenate(regs), np.concatenate(foldid)
    results, choice = {}, {}
    for t in targets:
        y = np.concatenate(ys[t])
        P = {m: np.concatenate(store[t][m]) for m in models_for[t]}
        base = [m for m in models_for[t] if m != "vol_baseline"]
        # ---- second level, trained only on earlier folds' out-of-fold predictions
        lg = {m: np.log(np.clip(P[m], 1e-4, 1 - 1e-4) / (1 - np.clip(P[m], 1e-4, 1 - 1e-4))) for m in base}
        R = np.column_stack([(reg_all == "bull"), (reg_all == "bear")]).astype("float32")
        Z = np.column_stack([lg[m] for m in base] + [R] + [lg[m][:, None] * R for m in base])
        stack = np.full(len(y), np.nan, dtype="float32")
        bma = np.full(len(y), np.nan, dtype="float32")
        mean_all = np.nanmean(np.column_stack([P[m] for m in base]), axis=1)
        weights_log = []
        for k in range(1, K):
            trm, tem = (fid < k) & np.isfinite(y) & np.isfinite(Z).all(1), fid == k
            if trm.sum() > 1000 and len(np.unique(y[trm])) > 1:
                rows = np.where(trm)[0]
                if len(rows) > 400000:
                    rows = np.random.default_rng(7).choice(rows, 400000, replace=False)
                meta = LogisticRegression(C=0.1, max_iter=2000).fit(Z[rows], y[rows])
                zt = np.nan_to_num(Z[tem])
                stack[tem] = meta.predict_proba(zt)[:, 1]
                ll = np.array([log_loss(y[trm], np.clip(P[m][trm], 1e-4, 1 - 1e-4)) if np.isfinite(P[m][trm]).all() else 9 for m in base])
                w = np.exp(-(ll - ll.min()) * 200); w /= w.sum()
                weights_log.append({base[i]: round(float(w[i]), 3) for i in np.argsort(-w)[:4]})
                bma[tem] = np.nansum(np.column_stack([P[m][tem] * w[i] for i, m in enumerate(base)]), axis=1)
        P.update({"stack_logit": stack, "bma": bma, "mean_all": mean_all.astype("float32")})
        ev = fid >= 1                          # folds 2..K: the common scoring window
        res = {}
        for m, p in P.items():
            s = score(y[ev], p[ev], day_all[ev], reg_all[ev])
            if s is None:
                continue
            fa = []
            for k in range(1, K):
                mm = (fid == k) & np.isfinite(y) & np.isfinite(p)
                if mm.sum() > 1000 and len(np.unique(y[mm])) > 1:
                    fa.append(roc_auc_score(y[mm], p[mm]))
            s["auc_folds"] = [round(float(x), 4) for x in fa]
            s["auc_min"] = round(float(min(fa)), 4) if fa else None
            s["auc_std"] = round(float(np.std(fa)), 4) if fa else None
            res[m] = s
        # ---- selection: stability-adjusted AUC, positive Brier skill; promote only if CI vs v1 > 0
        cands = [(m, s) for m, s in res.items() if m != "vol_baseline" and s.get("auc_min") is not None]
        best_m, best_s = max(cands, key=lambda c: (c[1]["brier_skill"] > 0, c[1]["auc"] - 0.5 * (c[1]["auc_std"] or 0)))
        mm_ = ev & np.isfinite(y) & np.isfinite(P[best_m]) & np.isfinite(P["v1_design"])
        lo, hi = (block_boot_diff(y[mm_], P[best_m][mm_], P["v1_design"][mm_], day_all[mm_])
                  if best_m != "v1_design" else (0.0, 0.0))
        # WAIT / low confidence: disagreement between base models; precision@10% on the confident 70%
        dis = np.nanstd(np.column_stack([P[m] for m in base]), axis=1)
        conf = dis <= np.nanquantile(dis[ev], 0.7)
        mc = ev & conf & np.isfinite(y) & np.isfinite(P[best_m])
        pc, _ = prec_at(y[mc], P[best_m][mc], day_all[mc], 0.10)
        choice[t] = {"best": best_m, "auc": best_s["auc"], "v1_auc": res.get("v1_design", {}).get("auc"),
                     "vol_auc": res.get("vol_baseline", {}).get("auc"),
                     "auc_gain_vs_v1_ci95": [None if lo is None else round(lo, 4), None if hi is None else round(hi, 4)],
                     "promote": bool(lo is not None and lo > 0),
                     "wait_filter": {"coverage": 0.7, "prec_at_10_confident": round(pc, 4), "prec_at_10_all": best_s.get("prec_at_10")},
                     "bma_weights_by_fold": weights_log}
        results[t] = res
        log(f"{t}: best {best_m} auc {best_s['auc']} vs v1 {choice[t]['v1_auc']} CI {choice[t]['auc_gain_vs_v1_ci95']}")
    return {"status": "ok", "folds": fold_info, "scored_folds": f"2..{K}", "targets": targets, "results": results,
            "choice": choice, "model_secs": {k: round(v) for k, v in timing.items()}, "secs": round(time.time() - t_start)}
