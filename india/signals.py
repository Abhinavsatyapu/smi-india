"""Vectorized accumulation / distribution engine.

Every indicator is computed on (date x ticker) panels using only data available
up to and including each date, so the exact same code produces today's scan AND
the historical signal series used for validation (no look-ahead).

Institutional accumulation is NOT observed here; it is ESTIMATED from
price/volume footprints. Component scores are in [0, 1].
"""
from __future__ import annotations

import numpy as np
import pandas as pd

ACC_WEIGHTS = {
    "A1_moneyflow_divergence": 0.18,
    "A2_chaikin_money_flow": 0.10,
    "A3_up_down_volume": 0.14,
    "A4_volatility_contraction": 0.12,
    "A5_dryup_expansion": 0.10,
    "A6_support_absorption": 0.12,
    "A7_relative_strength": 0.16,
    "A8_trend_structure": 0.08,
}
DIST_WEIGHTS = {
    "D1_churn_no_progress": 0.15,
    "D2_negative_divergence": 0.18,
    "D3_lower_highs": 0.10,
    "D4_rs_deterioration": 0.12,
    "D5_down_up_volume": 0.12,
    "D6_trend_breakdown": 0.13,
    "D7_exhaustion": 0.10,
    "D8_failed_breakouts": 0.10,
}
COMPONENT_TEXT = {
    "A1_moneyflow_divergence": "OBV / A-D line rising faster than price (positive money-flow divergence)",
    "A2_chaikin_money_flow": "Chaikin Money Flow (20d) positive: closes skew to the top of daily ranges on volume",
    "A3_up_down_volume": "Up-day volume exceeds down-day volume over 50 sessions",
    "A4_volatility_contraction": "ATR and Bollinger width contracting (tightening range / base)",
    "A5_dryup_expansion": "Volume dried up during the base, then expanded on an up day",
    "A6_support_absorption": "Higher lows, failed breakdowns (springs) and selling absorbed near support",
    "A7_relative_strength": "Relative strength vs Nifty 500 and sector; RS line leading price",
    "A8_trend_structure": "Price above rising 50-day and above 200-day average",
    "D1_churn_no_progress": "Heavy volume without upside progress near highs (churn)",
    "D2_negative_divergence": "Price near highs while OBV / A-D line falls (negative divergence)",
    "D3_lower_highs": "Sequence of lower highs",
    "D4_rs_deterioration": "Relative strength vs Nifty 500 deteriorating",
    "D5_down_up_volume": "Down-day volume exceeds up-day volume over 50 sessions",
    "D6_trend_breakdown": "Below falling 50-day average and below 50-day VWAP",
    "D7_exhaustion": "Extended far above 50-day average / overbought (exhaustion risk)",
    "D8_failed_breakouts": "Repeated failed breakouts above prior highs",
}
PHASES = ["markdown", "distribution", "confirmed_accumulation", "late_accumulation",
          "early_accumulation", "markup", "none"]


def _clip(x, lo=0.0, hi=1.0):
    return x.clip(lower=lo, upper=hi)


def _f(b) -> pd.DataFrame:
    return b.astype("float32")


def compute(P: dict[str, pd.DataFrame], spy: pd.Series, sector_ret63: pd.DataFrame | None = None) -> dict:
    O, H, L, C, V = P["O"], P["H"], P["L"], P["C"], P["V"]
    out: dict[str, pd.DataFrame] = {}
    pc = C.shift(1)
    tr = np.maximum(np.maximum(H - L, (H - pc).abs()), (L - pc).abs())
    atr14 = tr.rolling(14, min_periods=10).mean()
    atr10 = tr.rolling(10, min_periods=8).mean()
    atr50 = tr.rolling(50, min_periods=30).mean()
    rng = (H - L).where((H - L) > 0)
    clv = (((C - L) - (H - C)) / rng).fillna(0)
    mfv = clv * V
    ad = mfv.fillna(0).cumsum()
    obv = (np.sign(C - pc).fillna(0) * V).cumsum()
    vol10 = V.rolling(10, min_periods=8).mean()
    vol20 = V.rolling(20, min_periods=15).mean()
    vol50 = V.rolling(50, min_periods=30).mean()
    sma20 = C.rolling(20, min_periods=15).mean()
    sma50 = C.rolling(50, min_periods=35).mean()
    sma200 = C.rolling(200, min_periods=120).mean()
    std20 = C.rolling(20, min_periods=15).std()
    ret1 = C / pc - 1
    ret20 = C / C.shift(20) - 1
    ret63 = C / C.shift(63) - 1
    hi10 = H.rolling(10).max(); lo10 = L.rolling(10).min()
    lo20 = L.rolling(20).min(); hi20 = H.rolling(20).max()
    hi40 = H.rolling(40, min_periods=30).max(); lo40 = L.rolling(40, min_periods=30).min()
    hi60p = H.rolling(60, min_periods=40).max().shift(1)
    lo60p = L.rolling(60, min_periods=40).min().shift(1)
    hi63 = H.rolling(63, min_periods=40).max()
    hi252 = H.rolling(252, min_periods=120).max(); lo252 = L.rolling(252, min_periods=120).min()
    tp = (H + L + C) / 3
    vwap50 = (tp * V).rolling(50, min_periods=30).sum() / V.rolling(50, min_periods=30).sum()
    up_v = V.where(C > pc, 0).rolling(50, min_periods=30).sum()
    dn_v = V.where(C < pc, 0).rolling(50, min_periods=30).sum()
    udr = up_v / dn_v.replace(0, np.nan)
    obv_s = (obv - obv.shift(20)) / (vol20 * 20)
    ad_s = (ad - ad.shift(20)) / (vol20 * 20)
    bbw = 4 * std20 / sma20
    bmin, bmax = bbw.rolling(252, min_periods=120).min(), bbw.rolling(252, min_periods=120).max()
    bbw_n = (bbw - bmin) / (bmax - bmin).replace(0, np.nan)
    atr_ratio = atr10 / atr50
    spy_a = spy.reindex(C.index).ffill()
    rs = C.div(spy_a, axis=0)
    rs_hi63 = rs.rolling(63, min_periods=40).max()
    spy_r63 = spy_a / spy_a.shift(63) - 1
    spy_r21 = spy_a / spy_a.shift(21) - 1
    rs63 = ret63.sub(spy_r63, axis=0)
    rs21 = (C / C.shift(21) - 1).sub(spy_r21, axis=0)
    # RSI14 (Wilder)
    d = C.diff()
    gain = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    loss = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    # MFI14
    rmf = tp * V
    pos = rmf.where(tp > tp.shift(1), 0).rolling(14).sum()
    neg = rmf.where(tp < tp.shift(1), 0).rolling(14).sum()
    mfi = 100 - 100 / (1 + pos / neg.replace(0, np.nan))
    cmf20 = mfv.rolling(20, min_periods=15).sum() / V.rolling(20, min_periods=15).sum().replace(0, np.nan)

    # ---------------- accumulation components ----------------
    flow = (obv_s + ad_s) / 2
    A1 = _clip(flow / 0.25) * (0.4 + 0.6 * _f(ret20 <= 0.05))
    A2 = _clip(cmf20 / 0.20)
    A3 = _clip((udr - 1) / 0.6)
    A4 = 0.5 * _clip((1 - atr_ratio) / 0.35) + 0.5 * _clip((0.35 - bbw_n) / 0.35)
    dry = _f((vol10 / vol50).rolling(15, min_periods=10).min() < 0.75)
    expd = _f((V > 1.5 * vol50) & (C > pc) & (clv > 0.2)).rolling(3, min_periods=1).max()
    A5 = 0.5 * dry + 0.5 * dry * expd
    higher_lows = _f((lo10 > lo10.shift(10)) & (lo10.shift(10) > lo10.shift(20)))
    spring = _f((L < lo60p) & (C > lo60p)).rolling(10, min_periods=1).max()
    absorb = _f(((L - lo40) < 0.5 * atr14) & (clv > 0.25)).rolling(20, min_periods=10).sum()
    A6 = 0.4 * higher_lows + 0.3 * spring + 0.3 * _clip(absorb / 4)
    rs_lead = _f((rs >= 0.98 * rs_hi63) & (C < 0.95 * hi63))
    rs_sec = (rs63 * 0 + 0.5) if sector_ret63 is None else _f((ret63 - sector_ret63) > 0)
    A7 = 0.5 * rs_lead + 0.3 * _clip(rs63 / 0.15) + 0.2 * rs_sec
    A8 = 0.4 * _f(C > sma50) + 0.3 * _f(sma50 > sma50.shift(10)) + 0.3 * _f(C > sma200)
    comps = {"A1_moneyflow_divergence": A1, "A2_chaikin_money_flow": A2, "A3_up_down_volume": A3,
             "A4_volatility_contraction": A4, "A5_dryup_expansion": A5,
             "A6_support_absorption": A6, "A7_relative_strength": A7, "A8_trend_structure": A8}
    acc = sum(w * comps[k].fillna(0) for k, w in ACC_WEIGHTS.items()) * 100
    ext = C / sma50 - 1
    acc = acc * (1 - 0.2 * _f(ext > 0.25)) * (1 - 0.15 * _f(ret63 > 0.40))

    # ---------------- distribution components ----------------
    churn = _f((V > 1.5 * vol50) & ((ret1.abs() < 0.005) | (clv < -0.3)) & (C > 0.9 * hi63))
    D1 = _clip(churn.rolling(20, min_periods=10).sum() / 4)
    D2 = _f(C >= 0.95 * hi63) * _clip(-flow / 0.2)
    D3 = _f((hi10 < hi10.shift(10)) & (hi10.shift(10) < hi10.shift(20)))
    D4 = _f(ret63 > 0) * _clip(-rs21 / 0.10)
    D5 = _clip((1 / udr - 1) / 0.6)
    D6 = 0.6 * _f((C < sma50) & (sma50 < sma50.shift(10))) + 0.4 * _f(C < vwap50)
    D7 = _clip((ext - 0.15) / 0.25) * 0.7 + 0.3 * _f(rsi > 75)
    fb = _f((H > hi60p) & (C < hi60p))
    D8 = _clip(fb.rolling(20, min_periods=10).sum() / 2)
    dcomps = {"D1_churn_no_progress": D1, "D2_negative_divergence": D2, "D3_lower_highs": D3,
              "D4_rs_deterioration": D4, "D5_down_up_volume": D5, "D6_trend_breakdown": D6,
              "D7_exhaustion": D7, "D8_failed_breakouts": D8}
    dist = sum(w * dcomps[k].fillna(0) for k, w in DIST_WEIGHTS.items()) * 100

    # ---------------- phase classification ----------------
    breakout5 = _f(C > hi40.shift(1)).rolling(5, min_periods=1).max() > 0
    markdown = (C < sma50) & (sma50 < sma200) & (sma50 < sma50.shift(10)) & (ret63 < -0.10)
    distribution = (dist >= 55) & (C >= 0.85 * hi252)
    confirmed = (acc >= 60) & breakout5 & (ret63 < 0.30)
    late = (acc >= 55) & (C >= 0.97 * hi40)
    early = (acc >= 55) & (A4 >= 0.4) & (C < 0.97 * hi40) & (ret63 < 0.20)
    markup = (C > sma50) & (sma50 > sma200) & (ret63 > 0.15)
    phase = pd.DataFrame(6, index=C.index, columns=C.columns, dtype="int8")
    for code, cond in [(5, markup), (4, early), (3, late), (2, confirmed), (1, distribution), (0, markdown)]:
        phase = phase.mask(cond.fillna(False), code)

    # ---------------- levels (base formula; live refines zone with POC) -------------
    base_h = (hi40 - lo40)
    inval = np.minimum(lo40, lo20) - 0.5 * atr14
    breakout = hi40 + 0.1 * atr14
    mm = hi40 + np.maximum(base_h, 2 * atr14)
    t1 = mm.where(~((hi252 > hi40 * 1.03) & (hi252 < mm)), hi252)
    t2 = np.maximum(hi40 + 2 * np.maximum(base_h, 2 * atr14), t1 * 1.08)
    zc = vwap50.clip(lower=lo40, upper=C)
    risk = (C - inval).where((C - inval) > 0)
    rr_now = (t1 - C) / risk
    zmid = zc
    rr_zone = (t1 - zmid) / (zmid - inval).where((zmid - inval) > 0)

    out.update(dict(acc=acc.astype("float32"), dist=dist.astype("float32"), phase=phase,
                    rr_now=rr_now.astype("float32"), rr_zone=rr_zone.astype("float32"),
                    inval=inval.astype("float32"), t1=t1.astype("float32"), t2=t2.astype("float32"),
                    breakout=breakout.astype("float32"), zone_c=zc.astype("float32"),
                    atr14=atr14.astype("float32"), sma50=sma50, sma200=sma200, ret63=ret63,
                    ret20=ret20, rs63=rs63, rs21=rs21, ext=ext, vol50=vol50, hi252=hi252, lo252=lo252,
                    hi40=hi40, lo40=lo40, lo20=lo20, vwap50=vwap50, rsi=rsi, mfi=mfi, cmf20=cmf20,
                    obv_s=obv_s, ad_s=ad_s, udr=udr, atr_ratio=atr_ratio, bbw_n=bbw_n, rs_lead=rs_lead,
                    hi20=hi20, sma20=sma20))
    for k, v in comps.items():
        out[k] = v.astype("float32")
    for k, v in dcomps.items():
        out[k] = v.astype("float32")
    return out


def volume_profile(close: np.ndarray, high: np.ndarray, low: np.ndarray, vol: np.ndarray,
                   bins: int = 40) -> dict | None:
    """Volume-at-price over the window: POC, value area (70%), HVN/LVN nodes."""
    m = ~(np.isnan(close) | np.isnan(high) | np.isnan(low) | np.isnan(vol))
    if m.sum() < 30:
        return None
    c, h, lo, v = close[m], high[m], low[m], vol[m]
    pmin, pmax = float(np.nanmin(lo)), float(np.nanmax(h))
    if pmax <= pmin:
        return None
    edges = np.linspace(pmin, pmax, bins + 1)
    hist = np.zeros(bins)
    tp = (h + lo + c) / 3
    idx = np.clip(np.searchsorted(edges, tp) - 1, 0, bins - 1)
    np.add.at(hist, idx, v)
    mids = (edges[:-1] + edges[1:]) / 2
    poc_i = int(hist.argmax())
    order = np.argsort(hist)[::-1]
    cum, va = 0.0, []
    tot = hist.sum()
    for i in order:
        va.append(i)
        cum += hist[i]
        if cum >= 0.7 * tot:
            break
    thr_hi = np.percentile(hist, 80)
    thr_lo = np.percentile(hist, 20)
    hvn = [float(mids[i]) for i in range(1, bins - 1) if hist[i] >= thr_hi and hist[i] >= hist[i - 1] and hist[i] >= hist[i + 1]]
    lvn = [float(mids[i]) for i in range(1, bins - 1) if hist[i] <= thr_lo and hist[i] <= hist[i - 1] and hist[i] <= hist[i + 1]]
    return {"poc": float(mids[poc_i]), "vah": float(mids[max(va)]), "val": float(mids[min(va)]),
            "hvn": hvn, "lvn": lvn,
            "profile": [[round(float(mids[i]), 4), float(hist[i] / tot)] for i in range(bins)]}


def anchored_vwap(h, lo, c, v, anchor: int) -> float | None:
    tp = (h[anchor:] + lo[anchor:] + c[anchor:]) / 3
    vv = v[anchor:]
    m = ~np.isnan(tp)
    if vv[m].sum() <= 0:
        return None
    return float((tp[m] * vv[m]).sum() / vv[m].sum())


# ---------------- leader-catching event signals (point-in-time, price/volume only) ----------------
LEADER_TEXT = {
    "PULLBACK_IN_UPTREND": "Pullback to a rising 20/50-day MA on light volume, then an up-volume reversal day",
    "RS_NEW_HIGH_FIRST": "Relative-strength line (vs Nifty 500) at a 126-day high while price is still >=3% below its own high",
    "VCP_BREAKOUT": "High-volume breakout (>=1.5x avg volume) from a <=30%-deep, contracting 30-session base",
    "GAP_AND_HOLD": "Earnings-style gap up (>=5% on >=3x volume) that holds above the gap-day low for 3 sessions (earnings dates not verified)",
    "NEAR_HIGH_AD_RISING": "Within 5% of the 52-week high with the A/D line at a 63-day high (rising accumulation)",
}


def leader_events(P: dict, S: dict, spy_c: pd.Series) -> dict[str, pd.DataFrame]:
    O, H, L, C, V = P["O"], P["H"], P["L"], P["C"], P["V"]
    sma20, sma50, sma200, vol50, atr = S["sma20"], S["sma50"], S["sma200"], S["vol50"], S["atr14"]
    up_trend = (C > sma200) & (sma50 > sma200) & (sma50 > sma50.shift(10))
    rising20 = sma20 > sma20.shift(5)
    # 1. pullback to rising 20/50 MA on light volume, then up-volume reversal
    touched = (L.rolling(5, min_periods=3).min() <= np.maximum(sma20, sma50) * 1.01) & (L.rolling(5, min_periods=3).min() >= sma50 * 0.96)
    down = C < C.shift(1)
    light = (V.where(down).rolling(5, min_periods=1).mean() < 0.85 * vol50)
    rng = (H - L).where(H > L)
    clv = ((C - L) - (H - C)) / rng
    reversal = (C > C.shift(1)) & (C > O) & (V > V.shift(1)) & (V >= 0.9 * vol50) & (clv > 0.3)
    pullback = up_trend & touched & light.shift(1).fillna(False) & reversal & (C > sma50)
    # 2. RS line new high before price
    rs = C.div(spy_c.reindex(C.index), axis=0)
    rs_hi = rs.rolling(126, min_periods=90).max()
    rs_first = (rs >= rs_hi) & (C < 0.97 * H.rolling(126, min_periods=90).max()) & (C > sma50)
    # 3. high-volume base / VCP breakout
    hi30p = H.shift(1).rolling(30, min_periods=25).max()
    lo30p = L.shift(1).rolling(30, min_periods=25).min()
    depth = (hi30p - lo30p) / hi30p
    r = C.pct_change()
    contraction = r.shift(1).rolling(10, min_periods=8).std() < 0.8 * r.shift(11).rolling(20, min_periods=15).std()
    vcp = (C > hi30p) & (depth <= 0.30) & contraction & (V >= 1.5 * vol50) & (C > sma50)
    # 4. post-earnings-style gap and hold (fires 3 sessions after the gap)
    gap = (O / C.shift(1) - 1 >= 0.05) & (V >= 3 * vol50)
    gap_low = L.where(gap)
    g3 = gap.shift(3).fillna(False)
    gl3 = gap_low.shift(3)
    pre = C.shift(4)
    min_after = L.rolling(3, min_periods=3).min()
    gap_hold = g3 & (min_after >= gl3) & (C > pre * 1.03)
    # 5. near 52-week high with rising A/D
    clv0 = clv.fillna(0)
    ad = (clv0 * V).cumsum()
    near_hi = (C >= 0.95 * S["hi252"]) & (ad >= ad.rolling(63, min_periods=50).max()) & (ad > ad.shift(20)) & (C > sma50)
    out = {"PULLBACK_IN_UPTREND": pullback, "RS_NEW_HIGH_FIRST": rs_first, "VCP_BREAKOUT": vcp,
           "GAP_AND_HOLD": gap_hold, "NEAR_HIGH_AD_RISING": near_hi}
    return {k: v.fillna(False).astype(bool) for k, v in out.items()}
