"""A test plug-in that registers tp_imp_a's tool id while it is imported (tests/test_plugins.py)."""
from tp_import_regs import tool

from chatlmp import tools
from chatlmp.plugins import Plugin

tools.register(tool("imp-tool", "6"))

PLUGIN = Plugin("impd")
