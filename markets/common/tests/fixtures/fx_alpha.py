"""A market plug-in whose MARKET is a Market."""
from chatlmp.plugins import Plugin

from samples import nyiso_like

PLUGIN = Plugin(name="nyiso_like", requires=("markets",))
MARKET = nyiso_like()
