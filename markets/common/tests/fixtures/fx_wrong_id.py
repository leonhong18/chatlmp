"""A market plug-in whose market id is not its plug-in name."""
from chatlmp.plugins import Plugin

from samples import nyiso_like

PLUGIN = Plugin(name="other_name", requires=("markets",))
MARKET = nyiso_like()
