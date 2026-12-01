"""A market plug-in whose MARKET() raises (a broken market definition)."""
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="failing", requires=("markets",))


def MARKET():
    raise ValueError("bad definition")
