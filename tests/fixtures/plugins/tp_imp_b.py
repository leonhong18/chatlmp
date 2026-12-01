"""A test plug-in that registers tp_imp_a's case id while it is imported (tests/test_plugins.py)."""
from tp_import_regs import provider

from chatlmp import cases
from chatlmp.plugins import Plugin

cases.register(provider("imp-dup"))

PLUGIN = Plugin("impb")
