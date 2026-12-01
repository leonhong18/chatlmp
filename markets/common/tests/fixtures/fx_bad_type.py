"""A market plug-in whose MARKET is not a Market."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="bad_type", requires=("markets",))
MARKET = {"id": "bad_type"}
