"""Driver: US multi-model engine (research / shadow only). Writes us_mm.json (scores only)."""
import json, os, sys, time
from datetime import datetime, timezone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_us_lab as base  # noqa: E402
import mm_engine  # noqa: E402
from india import ml  # noqa: E402


def main():
    P, S, spy, vix, valid, F, LAB, info = base.prepare()
    extra = mm_engine.extra_features(P, spy, vix, valid)
    LAB = mm_engine.extra_labels(P, valid, LAB)
    base.log("engine start")
    res = mm_engine.run(F, ml.FEATS + ml.EXTRA, extra, LAB, valid, spy,
                        n_folds=int(os.environ.get("US_FOLDS", "5")), sample_every=int(os.environ.get("US_SAMPLE", "12")),
                        test_every=int(os.environ.get("US_TEST_EVERY", "2")), time_budget=float(os.environ.get("US_BUDGET", "15000")),
                        log=base.log)
    res["universe"] = info
    res["generated_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    res["label_definitions"] = {"pX_H": "lowest intraday low over the next H sessions at least X% below today's close (max adverse excursion)",
                                "uH": "forward H-session close-to-close return in the top 10% of the day's universe (u60_5: top 5%)",
                                "ex20": "20-session drawdown in the worst 20% of the day after scaling by own volatility"}
    res["not_included"] = {"TFT / LSTM / GRU": "phase 2 (experimental, needs GPU-scale compute; only if boosting is beaten)",
                           "survival / event timing": "phase 2",
                           "fundamentals, earnings surprises, news, institutional ownership": "no free point-in-time history for the US universe",
                           "US v2 exact code": "private repo; lightgbm_v2like reproduces its published parameters and recency weighting"}
    json.dump(res, open("us_mm.json", "w"), indent=1, default=str)
    base.log("done")


if __name__ == "__main__":
    main()
