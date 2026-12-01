"""Small plug-ins for tests/test_plugins.py, loaded only in the subprocesses it starts (`CHATLMP_PLUGINS` names them
as `chatlmp_testplugins:NAME`, with this folder on PYTHONPATH). Each adds as little as its test needs."""
from __future__ import annotations

from pathlib import Path

from chatlmp.inputs import Need
from chatlmp.plugins import Plugin


class Provider:
    """A case that is registered but never built."""

    def __init__(self, case_id: str):
        self.id, self.title, self.description = case_id, f"{case_id} (test plug-in)", "a test plug-in's case"

    def available(self):
        return False, "a test plug-in's case: nothing to load"

    def load(self):
        raise FileNotFoundError(self.id)


class TinyGrid:
    """A three-bus grid that needs no files, so a test can solve it anywhere: with a notice its provider declares
    (`notice`, which the case lists show), one only its `load()` sets (`meta["notice"]`), or none."""

    def __init__(self, case_id: str, notice: str | None = None, meta_notice: str | None = None):
        self.id, self.title, self.description = case_id, f"{case_id} (test plug-in)", "a test plug-in's three-bus grid"
        if notice is not None:
            self.notice = notice
        self.meta_notice = meta_notice

    def available(self):
        return True, ""

    def load(self):
        import numpy as np

        from chatlmp.model.case import Case

        bus = [  # id type pd qd gs bs area vm va kv zone vmax vmin
            [1, 3, 0.0, 0.0, 0.0, 0.0, 1, 1.0, 0.0, 138, 1, 1.1, 0.9],
            [2, 2, 20.0, 5.0, 0.0, 0.0, 1, 1.0, 0.0, 138, 1, 1.1, 0.9],
            [3, 1, 70.0, 15.0, 0.0, 0.0, 1, 1.0, 0.0, 138, 1, 1.1, 0.9],
        ]
        gen = [  # bus pg qg qmax qmin vg mbase status pmax pmin
            [1, 50.0, 0.0, 100.0, -100.0, 1.0, 100.0, 1, 200.0, 0.0],
            [2, 40.0, 0.0, 100.0, -100.0, 1.0, 100.0, 1, 200.0, 0.0],
        ]
        branch = [  # f t r x b rateA rateB rateC tap shift status angmin angmax
            [1, 2, 0.01, 0.1, 0.02, 100.0, 100.0, 100.0, 0.0, 0.0, 1, -360, 360],
            [2, 3, 0.01, 0.1, 0.02, 100.0, 100.0, 100.0, 0.0, 0.0, 1, -360, 360],
            [1, 3, 0.01, 0.1, 0.02, 100.0, 100.0, 100.0, 0.0, 0.0, 1, -360, 360],
        ]
        gencost = np.array([[2, 0, 0, 3, 0.01, 20.0, 0.0], [2, 0, 0, 3, 0.02, 25.0, 0.0]])
        meta = {"costs": "case", "cost_models": {"case": gencost}}
        if self.meta_notice is not None:
            meta["notice"] = self.meta_notice
        c = Case(id=self.id, name=self.title, base_mva=100.0, bus=np.array(bus), gen=np.array(gen),
                 branch=np.array(branch), gencost=gencost, gen_fuel=["gas", "gas"], meta=meta)
        c.bus_lon, c.bus_lat, c.geo = np.array([-97.0, -96.9, -96.95]), np.array([30.0, 30.0, 30.1]), False
        c.bus_sub = np.arange(3)
        c.area_names, c.zone_names = {1: "Area 1"}, {1: "Zone 1"}
        return c


def _router(path: str):
    from fastapi import APIRouter

    r = APIRouter()

    @r.get(path)
    def ping():
        return {"ok": True}

    return r


def _tool(tool_id: str, key: str):
    from chatlmp.tools import Tool

    return Tool(tool_id, f"{tool_id} (test plug-in)", key, "a test plug-in's tool", order=200)


def _need(need_id: str) -> Need:
    return Need(need_id, f"{need_id} (test plug-in)", "public", lambda: Path("nowhere"), lambda: [need_id],
                "nothing to get: a test plug-in's input", "basemap", ("alpha_feature",), guide="docs/alpha.md")


ALPHA = Plugin("alpha", title="Alpha market (test)", cases=lambda: [Provider("alpha-case")],
               tools=lambda: [_tool("alpha", "9")], commands=("tp_alpha_cmds",),
               routers=lambda: [_router("/api/alpha/ping")], needs=lambda: [_need("alpha_input")],
               features={"alpha_feature": "the alpha market's feature"})
BETA = Plugin("beta", title="Beta market (test)", cases=lambda: [Provider("beta-case")], commands=("tp_beta_cmds",))
SEAMS = Plugin("alpha-beta", title="Alpha-beta seams (test)", requires=("alpha", "beta"), commands=("tp_seams_cmds",))
GAMMA = Plugin("gamma", title="Gamma market (test)", commands=("tp_gamma_cmds",))  # with its own `gamma guide`
NOTES = Plugin("notes", title="Notes market (test)", commands=("tp_notes_cmds",))  # long summaries, text IDs
# the case notice (cases/__init__.py): declared by the provider, set only by its load(), and none
NOTICE = "Test notice: a made-up three-bus grid, not a real one."
META_NOTICE = "Test notice set by load(): a made-up three-bus grid."
NOTICED = Plugin("noticed", title="Noticed cases (test)",
                 cases=lambda: [TinyGrid("noticed", notice=NOTICE), TinyGrid("noticed-meta", meta_notice=META_NOTICE),
                                TinyGrid("noticed-none")])
# a seam served by another package's commands: none of its own, and a guide it names
QUIET = Plugin("quiet", title="Quiet seam (test)", requires=("notes",), guide="notes pick --interval 0 --id quiet")
# a package whose guide is a page to read, not a command
PAGED = Plugin("paged", title="Paged package (test)", guide="docs/paged.md")

DUP_CASE = Plugin("dupcase", cases=lambda: [Provider("alpha-case")])
CORE_CASE = Plugin("corecase", cases=lambda: [Provider("ieee118")])
DUP_COMMAND = Plugin("dupcommand", commands=("tp_dup_cmds",))  # alpha.hello again
CORE_COMMAND = Plugin("corecommand", commands=("tp_core_cmds",))  # dc
DUP_TOOL = Plugin("duptool", tools=lambda: [_tool("alpha", "8")])
DUP_KEY = Plugin("dupkey", tools=lambda: [_tool("omega", "9")])
DUP_ROUTE = Plugin("duproute", routers=lambda: [_router("/api/alpha/ping")])
SHADOWED_ROUTE = Plugin("shadowed", routers=lambda: [_router("/api/uploads/special")])  # behind /api/uploads/{uid}
SHADOWED_RUN = Plugin("shadowedrun", routers=lambda: [_router("/api/runs/special")])  # behind /api/runs/{run_id}
OPEN_ROUTE = Plugin("openroute", routers=lambda: [_router("/api/uploads/special/extra/deep")])  # no core route matches
DUP_NEED = Plugin("dupneed", needs=lambda: [_need("alpha_input")])
CORE_FEATURE = Plugin("corefeature", features={"basemap": "a second basemap"})
KIND_A = Plugin("kind-a", session_kinds={"tariff": lambda s: None})
KIND_B = Plugin("kind-b", session_kinds={"tariff": lambda s: None})
SAME_NAME = Plugin("alpha")
LONELY = Plugin("lonely", requires=("nowhere-market",))
CYCLE_A = Plugin("cycle-a", requires=("cycle-b",))
CYCLE_B = Plugin("cycle-b", requires=("cycle-a",))
