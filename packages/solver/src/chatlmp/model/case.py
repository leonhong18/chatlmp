"""The in-memory case: MATPOWER-layout arrays plus the metadata the studio needs (names, geography, areas).

Column constants follow MATPOWER's caseformat so a parsed `.m` file needs no translation. Rows keep the
source order; `bus_ids` maps row index -> external bus number.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

import numpy as np

# bus columns
BUS_I, BUS_TYPE, PD, QD, GS, BS, BUS_AREA, VM, VA, BASE_KV, ZONE, VMAX, VMIN = range(13)
PQ, PV, REF, NONE = 1, 2, 3, 4
# gen columns
GEN_BUS, PG, QG, QMAX, QMIN, VG, MBASE, GEN_STATUS, PMAX, PMIN = range(10)
# branch columns
F_BUS, T_BUS, BR_R, BR_X, BR_B, RATE_A, RATE_B, RATE_C, TAP, SHIFT, BR_STATUS, ANGMIN, ANGMAX = range(13)

BRANCH_LINE = "line"
BRANCH_TRANSFORMER = "transformer"


class UnknownBus(KeyError, ValueError):
    """A bus number the case does not have (or that is not a number). A KeyError for the lookups that expect one, and
    a ValueError for the callers that refuse bad input; its text is the message, not a quoted key."""

    def __init__(self, bus, case_id: str):
        self.bus = bus
        super().__init__(f"no bus {bus} in {case_id} (a bus is its external number)")

    def __str__(self) -> str:
        return str(self.args[0])


@dataclass
class Case:
    """A power-system case. Arrays are float64 MATPOWER tables; everything else is metadata."""

    id: str
    name: str
    base_mva: float
    bus: np.ndarray
    gen: np.ndarray
    branch: np.ndarray
    gencost: np.ndarray | None = None
    bus_names: list[str] = field(default_factory=list)
    # Geography: lon/lat per bus. `geo` says whether they are real coordinates or a schematic layout.
    bus_lon: np.ndarray | None = None
    bus_lat: np.ndarray | None = None
    geo: bool = False
    bus_sub: np.ndarray | None = None  # substation id per bus (buses sharing a site share an id)
    sub_names: dict[int, str] = field(default_factory=dict)
    area_names: dict[int, str] = field(default_factory=dict)
    zone_names: dict[int, str] = field(default_factory=dict)
    branch_kind: np.ndarray | None = None  # "line" | "transformer"
    branch_ckt: list[str] = field(default_factory=list)
    gen_fuel: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.bus = np.asarray(self.bus, dtype=float)
        self.gen = np.asarray(self.gen, dtype=float)
        self.branch = np.asarray(self.branch, dtype=float)
        if self.bus.shape[1] < 13:
            self.bus = _pad(self.bus, 13)
        if self.gen.shape[1] < 21:
            self.gen = _pad(self.gen, 21)
        if self.branch.shape[1] < 13:
            self.branch = _pad(self.branch, 13)
        if not self.bus_names:
            self.bus_names = [f"Bus {int(b)}" for b in self.bus[:, BUS_I]]
        if self.branch_kind is None:
            self.branch_kind = classify_branches(self.bus, self.branch)
        if not self.branch_ckt:
            self.branch_ckt = _circuit_ids(self.branch)
        if not self.gen_fuel:
            self.gen_fuel = ["unknown"] * self.ng
        self._index = {int(b): i for i, b in enumerate(self.bus[:, BUS_I])}
        num = self.bus[:, BUS_I].astype(np.int64)
        order = np.argsort(num, kind="stable")
        self._sorted_ids = (num[order], order)

    # ---- sizes and lookups -------------------------------------------------------------------------
    @property
    def nb(self) -> int:
        return self.bus.shape[0]

    @property
    def ng(self) -> int:
        return self.gen.shape[0]

    @property
    def nl(self) -> int:
        return self.branch.shape[0]

    @property
    def bus_ids(self) -> np.ndarray:
        return self.bus[:, BUS_I].astype(int)

    def bus_index(self, bus_id: int) -> int:
        try:
            return self._index[int(bus_id)]
        except (KeyError, TypeError, ValueError):
            raise UnknownBus(bus_id, self.id) from None

    def bus_idx_array(self, ids: np.ndarray) -> np.ndarray:
        # Vectorized lookup: sorted external numbers → row index (hot in contingency sweeps). Built with
        # `_index` at construction, under the same rule: bus numbers do not change after that.
        srt, order = self._sorted_ids
        keys = np.asarray(ids, dtype=np.int64)
        pos = np.clip(np.searchsorted(srt, keys), 0, max(len(srt) - 1, 0))
        if len(keys) and (len(srt) == 0 or np.any(srt[pos] != keys)):
            bad = keys[srt[pos] != keys] if len(srt) else keys
            raise UnknownBus(int(bad[0]), self.id)
        return order[pos]

    @property
    def f(self) -> np.ndarray:
        return self.bus_idx_array(self.branch[:, F_BUS])

    @property
    def t(self) -> np.ndarray:
        return self.bus_idx_array(self.branch[:, T_BUS])

    @property
    def gen_bus(self) -> np.ndarray:
        return self.bus_idx_array(self.gen[:, GEN_BUS])

    @property
    def ref_bus(self) -> int:
        refs = np.flatnonzero(self.bus[:, BUS_TYPE] == REF)
        if len(refs):
            return int(refs[0])
        # No slack declared: use the bus of the largest in-service generator.
        on = self.gen[:, GEN_STATUS] > 0
        return int(self.gen_bus[on][np.argmax(self.gen[on, PMAX])])

    def branch_kv(self) -> np.ndarray:
        """Nominal kV per branch (the higher side for transformers)."""
        kv = self.bus[:, BASE_KV]
        return np.maximum(kv[self.f], kv[self.t])

    def branch_label(self, k: int) -> str:
        f, t = int(self.branch[k, F_BUS]), int(self.branch[k, T_BUS])
        nf, nt = self.bus_names[self.bus_index(f)], self.bus_names[self.bus_index(t)]
        return f"{nf} – {nt} #{self.branch_ckt[k]}"

    def copy(self) -> "Case":
        c = copy.deepcopy(self)
        c.__dict__.pop("_agent_fp", None)  # a copy is edited: it earns its own fingerprint (agent/hashing.py)
        return c

    def summary(self) -> dict:
        kinds = self.branch_kind
        return {
            "id": self.id,
            "name": self.name,
            "buses": self.nb,
            "branches": self.nl,
            "lines": int(np.sum(kinds == BRANCH_LINE)),
            "transformers": int(np.sum(kinds == BRANCH_TRANSFORMER)),
            "generators": self.ng,
            "load_mw": float(self.bus[:, PD].sum()),
            "areas": len(np.unique(self.bus[:, BUS_AREA])),
            "geo": self.geo,
            "base_mva": self.base_mva,
        }


def _pad(a: np.ndarray, ncols: int) -> np.ndarray:
    out = np.zeros((a.shape[0], ncols))
    out[:, : a.shape[1]] = a
    return out


def classify_branches(bus: np.ndarray, branch: np.ndarray, transformer_pairs: set | None = None) -> np.ndarray:
    """Line vs transformer, without trusting the tap column alone.

    pandapower's MATPOWER importer keys off a non-unity tap ratio, so it reads ratio-1.0 step-up
    transformers (common in PowerWorld exports such as Texas2k) as lines. Here a branch is a
    transformer if the source file lists it as one (`transformer_pairs`), if its terminal base kV
    differ, or if it has an off-nominal tap or a phase shift.
    """
    idx = {int(b): i for i, b in enumerate(bus[:, BUS_I])}
    kv = bus[:, BASE_KV]
    out = np.empty(branch.shape[0], dtype=object)
    for k, row in enumerate(branch):
        f, t = int(row[F_BUS]), int(row[T_BUS])
        kvf, kvt = kv[idx[f]], kv[idx[t]]
        tap, shift = row[TAP], row[SHIFT]
        is_x = (
            (transformer_pairs is not None and ((f, t) in transformer_pairs or (t, f) in transformer_pairs))
            or (kvf > 0 and kvt > 0 and abs(kvf - kvt) / max(kvf, kvt) > 0.05)
            or (tap != 0 and abs(tap - 1.0) > 1e-9)
            or abs(shift) > 1e-9
        )
        out[k] = BRANCH_TRANSFORMER if is_x else BRANCH_LINE
    return out


def _circuit_ids(branch: np.ndarray) -> list[str]:
    seen: dict[tuple[int, int], int] = {}
    out = []
    for row in branch:
        key = tuple(sorted((int(row[F_BUS]), int(row[T_BUS]))))
        seen[key] = seen.get(key, 0) + 1
        out.append(str(seen[key]))
    return out
