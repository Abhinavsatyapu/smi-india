"""EARLY signal tier: base patterns, leading divergences and industry-group rotation.

All historical (backtestable) signals use only price/volume data available at each close.
Live-only evidence (FINRA short-volume trend, insider cluster buys after a drawdown, new 13D/13G,
long-dated OTM call buying) is attached in run.py and is NOT part of the backtest.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

EARLY_TEXT = {
    "SELLING_CLIMAX": "Selling climax: capitulation day (>=3x volume, new 60-day low, wide down bar) followed within 5 sessions by a close above the climax-day high",
    "SPRING": "Wyckoff spring / shakeout: undercut the 40-day base low, then reclaimed it within 3 sessions",
    "DRYUP_IN_BASE": "Down-volume dry-up in a base: 10-day down-day volume < 60% of normal inside a <=30%-deep, flattening base",
    "OBV_AD_BULL_DIV": "Leading divergence: price at a lower low while OBV and the A/D line made higher lows",
    "RS_UP_PRICE_FLAT": "RS line (vs Nifty 500) rising >=5% over 20 sessions while price is flat or down",
    "GROUP_ROTATION_EARLY": "Industry group RS turning up early (20d RS up, 6-month RS still down) and this member is still near its lows",
}
EARLY_SIGNALS = list(EARLY_TEXT)


def group_rs(C: pd.DataFrame, spy_c: pd.Series, ind: pd.Series, min_members: int = 3) -> tuple[pd.DataFrame, dict]:
    """Equal-weight industry-group RS line (cumulative median daily return minus Nifty 500)."""
    r = C.pct_change().clip(-0.5, 0.5)
    spy_r = spy_c.reindex(C.index).pct_change()
    g = ind.reindex(C.columns).fillna("Unknown")
    lines, members = {}, {}
    for name, cols in g.groupby(g).groups.items():
        cols = list(cols)
        if len(cols) < min_members or name in ("Unknown", "", None):
            continue
        med = r[cols].median(axis=1, skipna=True)
        lines[name] = (1 + (med - spy_r).fillna(0)).cumprod()
        members[name] = cols
    return pd.DataFrame(lines), members


def early_events(P: dict, S: dict, spy_c: pd.Series, ind: pd.Series | None = None) -> tuple[dict[str, pd.DataFrame], dict]:
    O, H, L, C, V = P["O"], P["H"], P["L"], P["C"], P["V"]
    atr, vol50, sma50 = S["atr14"], S["vol50"], S["sma50"]
    ret1 = C.pct_change()
    # 1. selling climax then reversal
    lo60p = L.shift(1).rolling(60, min_periods=40).min()
    climax = (V >= 3 * vol50) & (L <= lo60p) & ((ret1 <= -0.05) | ((H - L) >= 2 * atr)) & (C < O) & (S["ret63"] < -0.15)
    clx_hi = H.where(climax).ffill(limit=5)
    clx_recent = climax.astype("int8").rolling(5, min_periods=1).max().shift(1).fillna(0) > 0
    sc = clx_recent & (C > clx_hi.shift(1))
    # 2. spring: undercut 40-day base low, reclaim within 3 sessions
    sup = L.shift(1).rolling(40, min_periods=30).min()
    sup_hi = H.shift(1).rolling(40, min_periods=30).max()
    base_ok = (sup_hi - sup) / sup_hi <= 0.35
    undercut = (L < sup) & (L >= sup - 1.5 * atr)
    uc_level = sup.where(undercut).ffill(limit=3)
    uc_recent = undercut.astype("int8").rolling(3, min_periods=1).max() > 0
    spring = uc_recent & (C > uc_level) & base_ok & (C > O)
    spring &= ~spring.shift(1).fillna(False)
    # 3. down-volume dry-up in base
    down = C < C.shift(1)
    dvol10 = V.where(down).rolling(10, min_periods=3).mean()
    hi40, lo40 = S["hi40"], S["lo40"]
    flat = (sma50 / sma50.shift(10) - 1).abs() < 0.03
    dry = (dvol10 < 0.6 * vol50) & ((hi40 - lo40) / hi40 <= 0.30) & flat & (C <= lo40 + 0.6 * (hi40 - lo40))
    # 4. OBV / A-D bullish divergence
    obv = (np.sign(ret1).fillna(0) * V).cumsum()
    rng = (H - L).where(H > L)
    ad = ((((C - L) - (H - C)) / rng).fillna(0) * V).cumsum()
    lo20 = L.rolling(20, min_periods=15).min()
    div = (C <= 1.03 * lo20) & (lo20 < lo20.shift(20) * 0.99) \
        & (obv.rolling(20, min_periods=15).min() > obv.rolling(20, min_periods=15).min().shift(20)) \
        & (ad.rolling(20, min_periods=15).min() > ad.rolling(20, min_periods=15).min().shift(20))
    # 5. RS rising while price flat/down
    rs = C.div(spy_c.reindex(C.index), axis=0)
    rs_up = (rs / rs.shift(20) - 1 >= 0.05) & (C / C.shift(20) - 1 <= 0.0) & (S["ret63"] <= 0.05)
    out = {"SELLING_CLIMAX": sc, "SPRING": spring, "DRYUP_IN_BASE": dry, "OBV_AD_BULL_DIV": div, "RS_UP_PRICE_FLAT": rs_up}
    # 6. industry-group rotation
    ginfo = {}
    if ind is not None:
        G, members = group_rs(C, spy_c, ind)
        if not G.empty:
            turn = (G / G.shift(20) - 1 > 0.02) & (G / G.shift(126) - 1 < 0) & (G > G.rolling(20, min_periods=15).mean())
            g_of = ind.reindex(C.columns)
            near_low = C <= 1.30 * L.rolling(126, min_periods=90).min()
            own_up = (rs / rs.shift(20) - 1) > 0
            ev = pd.DataFrame(False, index=C.index, columns=C.columns)
            for gname, cols in members.items():
                tcol = turn[gname].fillna(False).values[:, None]
                ev[cols] = tcol & near_low[cols].values & own_up[cols].values
            out["GROUP_ROTATION_EARLY"] = ev
            ginfo = {"lines": G, "turn": turn, "members": members}
    return {k: v.fillna(False).astype(bool) for k, v in out.items()}, ginfo


def group_table(ginfo: dict, C: pd.DataFrame, L: pd.DataFrame, H: pd.DataFrame, meta: pd.DataFrame | None = None) -> list[dict]:
    if not ginfo:
        return []
    G, turn, members = ginfo["lines"], ginfo["turn"], ginfo["members"]
    rows = []
    lo126 = L.iloc[-126:].min(); hi252 = H.iloc[-252:].max(); last = C.iloc[-1]
    for g in G.columns:
        s = G[g]
        if len(s.dropna()) < 130:
            continue
        cols = members[g]
        days_turn = None
        tt = turn[g].fillna(False).values
        if tt[-1]:
            k = len(tt) - 1
            while k > 0 and tt[k - 1]:
                k -= 1
            days_turn = int(len(tt) - 1 - k)
        mem = []
        for t in cols:
            if not np.isfinite(last.get(t, np.nan)):
                continue
            mem.append({"t": t, "px": float(last[t]), "above_126d_low": float(last[t] / lo126[t] - 1) if lo126[t] > 0 else None,
                        "below_52w_high": float(last[t] / hi252[t] - 1) if hi252[t] > 0 else None,
                        "r20": float(C[t].iloc[-1] / C[t].iloc[-21] - 1) if np.isfinite(C[t].iloc[-21]) else None})
        mem.sort(key=lambda x: x["above_126d_low"] if x["above_126d_low"] is not None else 9)
        rows.append({"group": g, "n": len(cols), "rs20": float(s.iloc[-1] / s.iloc[-21] - 1), "rs63": float(s.iloc[-1] / s.iloc[-64] - 1),
                     "rs126": float(s.iloc[-1] / s.iloc[-127] - 1), "turning": bool(tt[-1]), "days_since_turn": days_turn,
                     "spark": [float(x) for x in s.iloc[-126::3].values], "members_near_lows": [m for m in mem if (m["above_126d_low"] or 9) <= 0.30][:12],
                     "members": mem[:40]})
    rows.sort(key=lambda x: (not x["turning"], -x["rs20"]))
    return rows


def size_multiplier(p20: float | None, thr: float) -> float:
    """1.0x at P(>=10% drop in 20d) <= 10%, scaling linearly down to 0.25x at the gate threshold."""
    if p20 is None:
        return 0.25
    return float(np.clip(1 - 0.75 * (p20 - 0.10) / max(thr - 0.10, 0.05), 0.25, 1.0))


def tranche_plan(price: float, zl: float, zh: float, breakout: float, p20: float | None, thr: float, starter_ok: bool) -> dict:
    """25% starter on the early signal (only if all gates pass), limit ladder through the zone, add on confirmation."""
    mult = size_multiplier(p20, thr)
    zm = (zl + zh) / 2
    near = price <= zh * 1.03
    legs = [{"leg": "Starter (early signal)", "pct": 25, "type": ("buy now" if near else "limit at zone top") if starter_ok else "BLOCKED by gates",
             "px": min(price, zh) if near else zh},
            {"leg": "Ladder 1 (zone top)", "pct": 15, "type": "limit", "px": zh},
            {"leg": "Ladder 2 (zone mid)", "pct": 15, "type": "limit", "px": zm},
            {"leg": "Ladder 3 (zone bottom)", "pct": 15, "type": "limit", "px": zl},
            {"leg": "Confirmation add", "pct": 30, "type": "buy on close above breakout", "px": breakout}]
    w = sum(l["pct"] for l in legs[:4])
    avg_ladder = sum(l["pct"] * l["px"] for l in legs[:4]) / w
    return {"size_multiplier": mult, "starter_ok": starter_ok, "legs": legs, "avg_cost_if_ladder_filled": avg_ladder,
            "note": (f"Position size {mult:.2f}x your normal size: scaled down as the ML probability of a >=10% drop within 20 sessions rises "
                     f"(1.0x at <=10%, 0.25x at the {thr:.0%} gate). No stop loss: re-evaluate on a distribution signal or if downside probability rises.")}


def tranche_backtest(ev: pd.DataFrame, P: dict, S: dict, ladder_days: int = 20, confirm_days: int = 60, hold: int = 60, cost: float = 0.002) -> dict:
    """Replay the tranche plan for each event (no lookahead): starter 25% next open, 3x15% limits in the zone
    (filled if the low trades through within 20 sessions, at the better of open/limit), 30% on a close above the
    breakout level within 60 sessions (filled next open). Position marked at close 60 sessions after the signal."""
    O, H, L, C = (P[k].values for k in "OHLC")
    zc, atr, hi40 = S["zone_c"].values, S["atr14"].values, S["hi40"].values
    di, ti = np.where(ev.values)
    n = C.shape[0]
    rec = []
    for d, t in zip(di, ti):
        if d + hold + 1 >= n:
            continue
        e0 = O[d + 1, t]
        a = atr[d, t]
        if not (np.isfinite(e0) and np.isfinite(a) and np.isfinite(zc[d, t])):
            continue
        zl, zh = zc[d, t] - 0.35 * a, zc[d, t] + 0.35 * a
        zm = (zl + zh) / 2
        bo = hi40[d, t] + 0.1 * a
        fills = [(0.25, e0)]
        for lvl in (zh, zm, zl):
            for k in range(d + 1, min(n, d + 1 + ladder_days)):
                if np.isfinite(L[k, t]) and L[k, t] <= lvl:
                    fills.append((0.15, min(O[k, t], lvl) if np.isfinite(O[k, t]) else lvl))
                    break
        for k in range(d + 1, min(n - 1, d + 1 + confirm_days)):
            if np.isfinite(C[k, t]) and C[k, t] > bo:
                if np.isfinite(O[k + 1, t]):
                    fills.append((0.30, O[k + 1, t]))
                break
        w = sum(f[0] for f in fills)
        avg = sum(f[0] * f[1] for f in fills) / w
        mark = C[d + hold, t]
        low60 = np.nanmin(L[d + 1:d + 1 + hold, t])
        if not np.isfinite(mark) or not np.isfinite(low60):
            continue
        rec.append((w, avg / e0 - 1, avg / low60 - 1, e0 / low60 - 1, mark / avg - 1 - cost, mark / e0 - 1 - cost, w * (mark / avg - 1 - cost)))
    if not rec:
        return {"events": 0}
    a = np.array(rec)
    return {"events": int(len(a)), "avg_filled_pct": float(a[:, 0].mean()), "avg_cost_vs_starter": float(a[:, 1].mean()),
            "avg_cost_above_60d_low": float(a[:, 2].mean()), "starter_above_60d_low": float(a[:, 3].mean()),
            "ret60_on_avg_cost": float(a[:, 4].mean()), "ret60_all_in_next_open": float(a[:, 5].mean()),
            "ret60_capital_weighted": float(a[:, 6].mean()), "win_rate_avg_cost": float((a[:, 4] > 0).mean())}
