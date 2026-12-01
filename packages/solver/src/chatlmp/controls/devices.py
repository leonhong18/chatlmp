"""The control devices of a case, their positions and what a control run did to them."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..model.case import TAP, Case

STATUSES = ("ok", "limit", "held", "hunting", "outside", "unsolved", "out")


@dataclass
class Controls:
    """A case's voltage controls as arrays over case rows (`from_case`).

    Taps act on the tap ratio of their branch (MATPOWER's TAP, on the branch's from side): positions
    `t_min + k * t_step`, k = 0 … `t_n` − 1. Shunts act on the shunt admittance of their bus: the case holds `s_b0`
    (MVAr at 1 p.u.), and a position `b` replaces it."""

    t_branch: np.ndarray
    t_bus: np.ndarray  # controlled bus (row)
    t_vmin: np.ndarray
    t_vmax: np.ndarray
    t_min: np.ndarray
    t_max: np.ndarray
    t_n: np.ndarray  # tap positions
    t_sign: np.ndarray  # +1 when raising the tap raises the controlled voltage (the source's side convention)
    t_name: list[str]
    s_bus: np.ndarray  # where the shunt is (row)
    s_ctrl: np.ndarray  # controlled bus (row)
    s_vmin: np.ndarray
    s_vmax: np.ndarray
    s_b0: np.ndarray  # MVAr at 1 p.u., as in the case
    s_cont: np.ndarray  # continuous (any value between the first and last state)
    s_states: list[np.ndarray]  # the admittances its blocks can make, ascending
    s_name: list[str]

    @property
    def n_ltc(self) -> int:
        return len(self.t_branch)

    @property
    def n_shunt(self) -> int:
        return len(self.s_bus)

    def __len__(self) -> int:
        return self.n_ltc + self.n_shunt

    @property
    def t_step(self) -> np.ndarray:
        return (self.t_max - self.t_min) / np.maximum(self.t_n - 1, 1)

    @classmethod
    def from_case(cls, case: Case) -> "Controls | None":
        """The controls in `case.meta["controls"]` (None when it has none). Entries that do not fit the case are
        dropped; the importer reports why it left any out."""
        meta = case.meta.get("controls") or {}
        t: dict[str, list] = {k: [] for k in ("branch", "bus", "vmin", "vmax", "min", "max", "n", "sign", "name")}
        for d in meta.get("ltc", []):
            try:
                k, c = int(d["branch"]), case.bus_index(int(d["bus"]))
                lo, hi, n, vmin, vmax = (float(d["tap_min"]), float(d["tap_max"]), int(d["steps"]), float(d["vmin"]),
                                         float(d["vmax"]))
            except (KeyError, ValueError, TypeError):
                continue
            if not 0 <= k < case.nl or not hi > lo > 0 or n < 2 or not vmax >= vmin:
                continue
            for key, v in (("branch", k), ("bus", c), ("vmin", vmin), ("vmax", vmax), ("min", lo), ("max", hi),
                           ("n", n), ("sign", -1 if d.get("sign", -1) < 0 else 1),
                           ("name", str(d.get("name") or case.branch_label(k)))):
                t[key].append(v)
        s: dict[str, list] = {k: [] for k in ("bus", "ctrl", "vmin", "vmax", "b0", "cont", "states", "name")}
        for d in meta.get("shunts", []):
            try:
                b, c = case.bus_index(int(d["bus"])), case.bus_index(int(d.get("controlled") or d["bus"]))
                vmin, vmax, b0 = float(d["vmin"]), float(d["vmax"]), float(d["b_init"])
                states = np.unique(np.round(np.asarray(d.get("states", []), dtype=float), 9))
            except (KeyError, ValueError, TypeError):
                continue
            if len(states) < 2 or not vmax >= vmin:
                continue
            for key, v in (("bus", b), ("ctrl", c), ("vmin", vmin), ("vmax", vmax), ("b0", b0),
                           ("cont", d.get("mode") == "continuous"), ("states", states),
                           ("name", str(d.get("name") or f"shunt {d['bus']} #{d.get('id', '1')}"))):
                s[key].append(v)
        if not t["branch"] and not s["bus"]:
            return None
        i, f = (lambda v: np.array(v, dtype=np.int64)), (lambda v: np.array(v, dtype=float))
        return cls(i(t["branch"]), i(t["bus"]), f(t["vmin"]), f(t["vmax"]), f(t["min"]), f(t["max"]), i(t["n"]),
                   i(t["sign"]), t["name"], i(s["bus"]), i(s["ctrl"]), f(s["vmin"]), f(s["vmax"]), f(s["b0"]),
                   np.array(s["cont"], dtype=bool), s["states"], s["name"])

    def initial(self, case: Case) -> "ControlState":
        """The positions the case was saved at."""
        tap = case.branch[self.t_branch, TAP]
        return ControlState(np.where(tap == 0, 1.0, tap).astype(float), self.s_b0.copy())


@dataclass
class ControlState:
    tap: np.ndarray  # tap ratio per tap changer
    b: np.ndarray  # MVAr at 1 p.u. per switched shunt

    def copy(self) -> "ControlState":
        return ControlState(self.tap.copy(), self.b.copy())


@dataclass
class ControlResult:
    """What the control loop did: final positions, moves and a status per device."""

    controls: Controls
    initial: ControlState
    state: ControlState
    settled: bool  # nothing left that can move (devices at a limit, held or hunting count as settled)
    rounds: int  # rounds whose moves were kept (re-solved and converged) after the first solve
    t_moves: np.ndarray  # tap steps moved, per tap changer
    s_moves: np.ndarray  # shunt states switched (continuous: adjustments), per shunt
    t_status: np.ndarray
    s_status: np.ndarray
    t_vm: np.ndarray  # controlled voltage at the end (NaN when dead)
    s_vm: np.ndarray
    message: str = ""
    ms: float = 0.0  # sensitivities and bookkeeping (the solves are the solver's own time)

    @property
    def ltc_moves(self) -> int:
        return int(self.t_moves.sum())

    @property
    def shunt_moves(self) -> int:
        return int(self.s_moves.sum())

    @property
    def moved(self) -> bool:
        return bool(self.t_moves.any() or self.s_moves.any())

    def counts(self) -> dict:
        st = np.r_[self.t_status, self.s_status]
        return {k: int(np.sum(st == k)) for k in STATUSES}

    def summary(self) -> dict:
        """The JSON block an AC result carries."""
        return {"converged": self.settled, "rounds": self.rounds, "ltc": self.controls.n_ltc,
                "shunts": self.controls.n_shunt, "ltc_moves": self.ltc_moves, "shunt_moves": self.shunt_moves,
                "status": self.counts(), "message": self.message}

    def tables(self, bus_ids: np.ndarray) -> dict:
        """One row per device (`ltc`, `shunt`), buses as external numbers."""
        c = self.controls
        return {
            "ltc": {"branch": c.t_branch.copy(), "name": np.array(c.t_name, dtype=str), "bus": bus_ids[c.t_bus],
                    "vmin": c.t_vmin.copy(), "vmax": c.t_vmax.copy(), "tap_min": c.t_min.copy(),
                    "tap_max": c.t_max.copy(), "tap0": self.initial.tap.copy(), "tap": self.state.tap.copy(),
                    "steps": self.t_moves.copy(), "vm": self.t_vm.copy(), "status": self.t_status.astype(str)},
            "shunt": {"bus": bus_ids[c.s_bus], "name": np.array(c.s_name, dtype=str), "controlled": bus_ids[c.s_ctrl],
                      "vmin": c.s_vmin.copy(), "vmax": c.s_vmax.copy(),
                      "b_min": np.array([s[0] for s in c.s_states]), "b_max": np.array([s[-1] for s in c.s_states]),
                      "b0": self.initial.b.copy(), "b": self.state.b.copy(), "steps": self.s_moves.copy(),
                      "continuous": c.s_cont.copy(), "vm": self.s_vm.copy(), "status": self.s_status.astype(str)},
        }


def shunt_states(blocks: list[tuple[int, float]], adjm: int = 0, cap: int = 4096) -> list[float]:
    """The admittances (MVAr at 1 p.u.) a switched shunt's blocks [(steps, MVAr per step), …] can make.

    ADJM 0 (PSS/E's default): blocks switch on in input order and off in reverse, reactors and capacitors each
    from zero, so the states are the running sums. ADJM 1: any number of steps of each block, reactors or
    capacitors (the totals PSS/E picks the next highest or lowest of); more than `cap` totals fall back to ADJM 0."""
    caps = [(int(n), float(b)) for n, b in blocks if n > 0 and b > 0]
    reac = [(int(n), float(b)) for n, b in blocks if n > 0 and b < 0]
    if adjm == 1:
        out: set[float] = set()
        for group in (caps, reac):
            sums = {0.0}
            for n, b in group:
                sums = {round(x + k * b, 9) for x in sums for k in range(n + 1)}
                if len(sums) > cap:
                    return shunt_states(blocks, 0, cap)
            out |= sums
        return sorted(out)
    out_l = [0.0]
    for group in (caps, reac):
        acc = 0.0
        for n, b in group:
            for _ in range(n):
                acc += b
                out_l.append(round(acc, 9))
    return sorted(set(out_l))
