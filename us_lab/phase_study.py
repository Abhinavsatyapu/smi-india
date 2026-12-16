"""Forward returns by scanner phase on US stocks (research only; aggregate stats, no prices published)."""
import json, os, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_us_lab as base  # noqa: E402
from india.signals import PHASES  # noqa: E402


def main():
    P, S, spy, vix, valid, F, LAB, info = base.prepare()
    C, L = P["C"], P["L"]
    ph = S["phase"]
    V = valid.values.astype(bool)
    out = {"universe": info, "phases": PHASES, "results": {}}
    fr = {h: (C.shift(-h) / C - 1) for h in (20, 60)}
    mkt = {h: fr[h].where(valid).mean(axis=1) for h in (20, 60)}
    dd20 = (L.shift(-1).rolling(20, min_periods=15).min().shift(-19) / C - 1)
    first = ph.ne(ph.shift(1))                      # first day a stock enters this phase
    spy_ok = (spy > spy.rolling(200).mean()).reindex(C.index)
    for mode, extra in (("any_day", None), ("first_day", first)):
        res = {}
        for code, name in enumerate(PHASES):
            m = (ph.values == code) & V
            if extra is not None:
                m &= extra.values
            for regime, rm in (("all", None), ("spy_above_200d", spy_ok.values)):
                mm = m if rm is None else (m & rm[:, None])
                r = {}
                for h in (20, 60):
                    x = fr[h].values[mm]; ex = (fr[h].sub(mkt[h], axis=0)).values[mm]
                    ok = np.isfinite(x)
                    r[f"n_{h}"] = int(ok.sum())
                    if ok.sum() > 50:
                        r[f"avg_{h}"] = round(float(np.mean(x[ok])), 4)
                        r[f"median_{h}"] = round(float(np.median(x[ok])), 4)
                        r[f"win_{h}"] = round(float(np.mean(x[ok] > 0)), 4)
                        r[f"excess_{h}"] = round(float(np.nanmean(ex[ok])), 4)
                        r[f"beat_mkt_{h}"] = round(float(np.nanmean(ex[ok] > 0)), 4)
                d = dd20.values[mm]; d = d[np.isfinite(d)]
                if len(d) > 50:
                    r["p_drop10_20"] = round(float(np.mean(d <= -0.10)), 4)
                res.setdefault(name, {})[regime] = r
        out["results"][mode] = res
    json.dump(out, open("us_phase.json", "w"), indent=1)
    base.log("done")


if __name__ == "__main__":
    main()
