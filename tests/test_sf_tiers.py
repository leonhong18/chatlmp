"""Shift-factor confidence tiers (lab/tiers.py) on IEEE 118: observed beats prior, calibration helps."""
import numpy as np

from chatlmp.lab.tiers import sf_tiers


def test_sf_tiers_ieee118(ieee118):
    r = sf_tiers("ieee118", runs=200)
    tiers = r["details"]["tiers"]

    def get(metric, group, tier, q="p90"):
        return next(x[q] for x in tiers if x["metric"] == metric and x["group"] == group and x["tier"] == tier)

    assert r["details"]["observed_pairs"] >= 5
    assert all(x["count"] > 0 and np.isfinite([x["median"], x["p90"], x["p95"]]).all() for x in tiers)
    assert np.isfinite(r["error"])
    assert get("SF", "observed rows", "observed") < get("SF", "observed rows", "prior")
    assert get("LODF", "observed pairs", "observed") < get("LODF", "observed pairs", "prior")
    assert get("LODF", "both elements observed", "calibrated") <= get("LODF", "both elements observed", "prior")
    assert r["error"] == get("LODF", "both elements observed", "calibrated")
