"""The greenhouse-gas component (GHG allocation).

**Sources.** Tariff 29.32 and 33.32 (GHG regulation areas, GHG bid adders, the allocation of an area's net GHG import
to resources outside it), 29.32.1 (GHG net export constraint), App. C A.5 (MGHG is the shadow price of the area's
GHG-transfer allocation constraint; zero outside a GHG regulation area and for TSRs). Keys: `ghg.*`,
`component.dam.MGHG.nonzero_possible`, `penalty.<market>.ghg_net_import_allocation.*`.

**What the shared engine must provide:** an aggregate-injection row per GHG regulation area: the
attributed GHG transfers of resources outside the area cover the area's net import, priced at the resources' GHG bid
adders; its dual is the MGHG at every node inside the area (`LMP_i = ... - Σ_g c_gi·η_g`). The row's
penalty is the `ghg_net_import_allocation` class of the run.

**Gap.** Which BAAs (or nodes) form each GHG regulation area is not in the tables (params/KEYS.md, "Gaps"):
California's covers the CAISO BAA and the California WEIM entities as the tariff defines them; the list was not read.

**Implemented here:** which areas are active for a process on a day, and whether a DAM GHG component can be nonzero.
"""
from __future__ import annotations

from datetime import date

from . import NeedsEngine, reader
from .interchange import DA_PROCESSES, Process


def regions_active(day: date, process: Process) -> list[str]:
    """The GHG regulation areas modelled in a process on a day ("CA", and "WA" from its start)."""
    r = reader()
    out = []
    for region in sorted({k.split(".")[2] for k in r.under("ghg.region.")}):
        keys = r.under(f"ghg.region.{region}.")
        if f"ghg.region.{region}.active" in keys:
            key = f"ghg.region.{region}.active"
        else:
            key = f"ghg.region.{region}.{'dam' if process in DA_PROCESSES else 'rtm'}_active"
            if key not in keys:
                continue
        if r.on([key], day):
            out.append(region)
    return out


def dam_component_possible(day: date) -> bool:
    """Whether the day-ahead MGHG can be nonzero (False before the EDAM go-live: identically zero then)."""
    return bool(reader().on(["component.dam.MGHG.nonzero_possible"], day))


def allocation_rows(day: date, process: Process):
    """The GHG allocation constraint of each active area, as aggregate-injection rows.

    Needs: aggregate-injection rows with their duals in the LMP, the GHG bid adders from the masked bids
    (PUB_BID product GHG), and the regulation areas' membership (a gap)."""
    raise NeedsEngine("ghg.allocation_rows", "F22 (aggregate-injection rows)",
                      "the GHG allocation constraint per regulation area; area membership is not yet in the tables")
