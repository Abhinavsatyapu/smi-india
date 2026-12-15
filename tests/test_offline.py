"""End-to-end offline run on synthetic data in NSE's real formats (no network)."""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def test_full_pipeline(tmp_path, monkeypatch):
    monkeypatch.setenv("SMI_OUT", str(tmp_path / "data"))
    monkeypatch.setenv("SMI_CACHE", str(tmp_path / "cache"))
    for m in [m for m in list(sys.modules) if m.startswith("india")]:
        del sys.modules[m]
    from tests import fakes
    util = importlib.import_module("india.util")
    assert str(util.OUT).startswith(str(tmp_path))
    from india import nse, prices, run, universe
    monkeypatch.setattr(universe, "_csv", fakes.fake_csv)
    monkeypatch.setattr(prices, "_download", fakes.fake_download)
    monkeypatch.setattr(run, "_download", fakes.fake_download)
    monkeypatch.setattr(nse, "NSE", fakes.FakeNSE)
    monkeypatch.setattr(nse, "now_ist", lambda: fakes.DAYS[-1].to_pydatetime().replace(hour=20, tzinfo=util.IST))
    monkeypatch.setattr(prices, "now_ist", lambda: fakes.DAYS[-1].to_pydatetime().replace(hour=20, tzinfo=util.IST))
    assert run.main([]) == 0
    out = tmp_path / "data"
    meta = json.load(open(out / "meta.json"))
    scan = json.load(open(out / "scan.json"))
    rl = json.load(open(out / "runlog.json"))
    failed = [s for s in rl["steps"] if s["status"] == "failed"]
    assert not failed, failed
    assert meta["universe"]["passed"] > 50
    assert len(scan["rows"]) == meta["universe"]["passed"]
    flows = json.load(open(out / "flows.json"))
    assert any(d["t"] == "STK007" for d in flows["deals"])
    assert not any("GRAVITON" in d["client"] for d in flows["deals"]), "HFT prop churn must be filtered"
    assert flows["insider"] and flows["oi"]
    reg = json.load(open(out / "regime.json"))
    assert reg["fii_dii"] and reg["participant_oi"].get("FII")
    det = json.load(open(out / "detail" / "STK007.json"))
    assert any(e["type"] == "Bulk / block deals" for e in det["flow_evidence"])
    assert det["delivery_series"]
    w = json.load(open(out / "watch.json"))
    assert w["symbols"] and all(s.endswith(".NS") for s in w["symbols"])
    assert (out / "_private" / "rules.json").exists()
    # light (pre-market) mode reuses the model and rules
    monkeypatch.setenv("SMI_LIGHT", "1")
    assert run.main(["--light"]) == 0


def test_model_lab_selects_and_production_uses_it(tmp_path, monkeypatch):
    monkeypatch.setenv("SMI_OUT", str(tmp_path / "data"))
    monkeypatch.setenv("SMI_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("ML_LAB", "1")
    monkeypatch.setenv("ML_FORCE_RETRAIN", "1")
    for m in [m for m in list(sys.modules) if m.startswith("india")]:
        del sys.modules[m]
    from tests import fakes
    util = importlib.import_module("india.util")
    from india import nse, prices, run, universe
    monkeypatch.setattr(universe, "_csv", fakes.fake_csv)
    monkeypatch.setattr(prices, "_download", fakes.fake_download)
    monkeypatch.setattr(run, "_download", fakes.fake_download)
    monkeypatch.setattr(nse, "NSE", fakes.FakeNSE)
    monkeypatch.setattr(nse, "now_ist", lambda: fakes.DAYS[-1].to_pydatetime().replace(hour=20, tzinfo=util.IST))
    monkeypatch.setattr(prices, "now_ist", lambda: fakes.DAYS[-1].to_pydatetime().replace(hour=20, tzinfo=util.IST))
    assert run.main([]) == 0
    lab = json.load(open(tmp_path / "data" / "_private" / "model_lab.json"))
    assert lab["status"] == "ok", lab
    assert lab["choice"]["model"] and lab["choice"]["model"] != "vol_baseline"
    assert {"vol_baseline", "hgb_raw", "lgbm_xs", "xgb_xs", "ens_xs"} <= set(lab["candidates"])
    assert {"lgbm_xsf", "ens_xsf"} <= set(lab["candidates"]), "flow-feature variants must be tested"
    c = lab["candidates"]["lgbm_xsf"]
    assert "ex20" in c and "excess_auc" in c and "auc_vol_neutral" in c["p10_20"]
    rl = json.load(open(tmp_path / "data" / "runlog.json"))
    fh = next(s for s in rl["steps"] if s["step"] == "flow_history")
    assert fh["status"] in ("ok", "partial") and "delivery" in fh["detail"]
    choice = json.load(open(tmp_path / "cache" / "mlstore" / "model_choice.json"))
    ml = json.load(open(tmp_path / "data" / "ml.json"))
    assert ml["model_choice"]["model"] == choice["model"]
    assert ml["live_model"]["status"] == "retrained"
    # the dashboard data never carries lab/backtest results
    assert "candidates" not in json.dumps(ml)
