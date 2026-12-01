"""The ERCOT package's plug-in module: registers the `ercot-osm` case through the `chatlmp.plugins` entry point."""
from __future__ import annotations

from chatlmp.plugins import Plugin

from .case import ErcotPublicProvider
from .release import register

register()  # the ERCOT asset of the markets' data release, when the shared markets layer is installed

PLUGIN = Plugin(
    name="ercot-osm",
    title="ERCOT (public reconstruction)",
    # the core prints this as `chatlmp <guide>`, so it is a command that works: on an unbuilt case its refusal names
    # how to build it (`ErcotPublicProvider.available`); the page is docs/markets/ercot.md
    guide="dc --case ercot-osm",
    packages=("chatlmp_market_ercot",),
    cases=(ErcotPublicProvider(),),
    features={"ercot-osm": "ERCOT public reconstruction case"},
    built={"ercot-osm": lambda: ErcotPublicProvider().available()[0]},
)
