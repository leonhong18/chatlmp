"""Network-at-the-point inference primitives: the constraint library, identifiability, read-off, regression
with an offset, the projection and loss factors."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from chatlmp_markets.infer import (ConstraintLibrary, diagnose, fit_losses, loss_factors, project, readoff, regress,
                                   shadows)

UTC = dt.timezone.utc


def t(h: int) -> dt.datetime:
    return dt.datetime(2026, 11, 1, tzinfo=UTC) + dt.timedelta(hours=h)


def test_library_limit_history_mass_and_coverage(tmp_path):
    rows = pd.DataFrame([
        {"interval_end": t(1), "constraint": "A|BASE", "shadow_price": 10.0, "limit": 100.0},
        {"interval_end": t(2), "constraint": "A|BASE", "shadow_price": 30.0, "limit": 100.0},
        {"interval_end": t(3), "constraint": "A|BASE", "shadow_price": 5.0, "limit": 90.0},   # a new rating
        {"interval_end": t(3), "constraint": "B|CTG1", "shadow_price": -50.0, "limit": 400.0},
        {"interval_end": t(3), "constraint": "B|CTG1", "shadow_price": -50.0, "limit": 400.0},  # repeated row
    ])
    lib = ConstraintLibrary("toy")
    lib.observe(rows)
    a = lib["A|BASE"]
    assert (a.bindings, a.mass, a.first_seen, a.last_seen) == (3, 45.0, t(1), t(3))
    assert lib.history("A|BASE") == [(t(1), 100.0), (t(3), 90.0)]
    assert lib.limit_at("A|BASE", t(2)) == 100.0 and lib.limit_at("A|BASE", t(9)) == 90.0
    assert lib.limit_at("A|BASE", t(0)) is None and lib.limit_at("nope", t(1)) is None
    assert lib["B|CTG1"].bindings == 1 and lib["B|CTG1"].mass == 50.0
    cov = lib.coverage({"B|CTG1"})
    assert cov["count_share"] == 0.5 and cov["mass_share"] == pytest.approx(50 / 95)
    assert lib.candidates({"A|BASE": 95.0, "B|CTG1": 300.0}, t(5)) == ["A|BASE"]
    lib.set_sf("A|BASE", {"N1": 0.25}, dt.date(2026, 11, 1), "regress")
    lib.observe(pd.DataFrame([{"interval_end": t(10), "constraint": "A|BASE", "shadow_price": 1.0,
                               "limit": 100.0}]))
    assert lib.history("A|BASE")[-1] == (t(10), 100.0)
    p = tmp_path / "lib.json"
    lib.save(p)
    back = ConstraintLibrary.load(p, "toy")
    assert back.to_json() == lib.to_json() and back["A|BASE"].sf == {"N1": 0.25}
    with pytest.raises(ValueError, match="library of market"):
        ConstraintLibrary.load(p, "other")
    assert len(ConstraintLibrary.load(tmp_path / "missing.json", "toy")) == 0
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        lib.observe(pd.DataFrame([{"interval_end": dt.datetime(2026, 1, 1), "constraint": "X", "shadow_price": 1.0,
                                   "limit": 1.0}]))
    assert list(lib.table().constraint) == ["B|CTG1", "A|BASE"]  # by shadow-price mass


def test_identifiability():
    M = np.array([[1.0, 2.0, 0.0], [2.0, 4.0, 0.0], [3.0, 6.0, 0.0]])  # C1 always twice C0; C2 never binds
    d = diagnose(M, ["C0", "C1", "C2"])
    assert d.rank == 1 and d.underdetermined and set(d.unidentified) == {"C0", "C1", "C2"}
    assert d.never_binding == ("C2",) and d.collinear[0][:2] == ("C0", "C1")
    flags = " ".join(d.flags())
    assert "never bind" in flags and "not identified" in flags and "move together" in flags
    ok = diagnose(np.eye(3) * 10, ["a", "b", "c"])
    assert ok.ok and ok.rank == 3 and ok.condition == pytest.approx(1.0)


def test_readoff_regression_projection_on_one_truth():
    rng = np.random.default_rng(4)
    T, N, K = 40, 6, 2
    sf = rng.uniform(-0.5, 0.5, (N, K))
    M = np.zeros((T, K))
    M[::3, 0] = rng.uniform(10, 90, len(M[::3]))
    M[1::3, 1] = rng.uniform(10, 90, len(M[1::3]))
    M[2::3] = rng.uniform(10, 90, (len(M[2::3]), K))
    Y = np.round(-M @ sf.T, 2)
    locs = [f"L{i}" for i in range(N)]
    ro = readoff(Y, M, ["C0", "C1"], locs, min_mu=10)
    assert ro.consistent.all() and len(ro) == N * K
    est = ro.pivot_table(index="location", columns="constraint", values="sf").loc[locs].to_numpy()
    assert np.abs(est - sf).max() < 0.01 / 10 + 1e-9
    f = regress(Y, M, ["C0", "C1"], locs)
    assert np.abs(f.sf - sf).max() < 1e-3 and np.abs(f.heldout).max() <= 0.011
    # a common drift c_t: the offset model recovers shift factors relative to the anchor
    drift = rng.uniform(-0.02, 0.02, T)
    f2 = regress(Y + drift[:, None], M, ["C0", "C1"], locs, offset=True, anchor="L0")
    assert np.abs(f2.sf - (sf - sf[0])).max() < 2e-3 and np.abs(f2.offset - (Y[:, 0] + drift)).max() < 1e-12
    with pytest.raises(ValueError, match="anchor"):
        regress(Y, M, ["C0", "C1"], locs, offset=True)
    # the projection of a wrong prior reproduces every interval exactly when T <= K
    Mk = rng.uniform(5, 50, (3, 5))
    sfk = rng.uniform(-0.5, 0.5, (N, 5))
    Yk = -Mk @ sfk.T
    pr = project(np.zeros((N, 5)), Yk, Mk, list("abcde"), locs)
    assert pr.exact and pr.pinned == 3
    assert np.allclose(-Mk @ pr.sf.T, Yk)


def test_shadow_matrix_signs():
    cons = pd.DataFrame({"interval_end": [t(1), t(2)], "constraint": ["A", "A"], "shadow_price": [-5.0, -7.0]})
    s = shadows(cons, [t(0), t(1), t(2)], sign=-1)
    assert s.values[:, 0].tolist() == [0.0, 5.0, 7.0] and s.binding.tolist() == [0, 1, 1]
    with pytest.raises(ValueError):
        shadows(cons, [t(1)], sign=2)


def test_loss_factors():
    E = np.array([[30.0], [0.2], [50.0], [40.0]])
    ell = np.array([0.02, -0.01])
    L = np.round(-E * ell[None, :], 2)
    v, ok = loss_factors(L, E, min_energy=1.0)
    assert ok[:, 0].tolist() == [True, False, True, True]  # a $0.20 energy price does not identify ℓ
    f = fit_losses(L, E, ["a", "b"], train=np.array([True, True, True, False]))
    assert np.allclose(f.ell, ell, atol=1e-3) and np.abs(f.heldout).max() <= 0.01
