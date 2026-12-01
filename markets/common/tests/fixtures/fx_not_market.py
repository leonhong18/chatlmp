"""A plug-in that does not require markets: its MARKET attribute is not read."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="not_market")
MARKET = "ignored"
