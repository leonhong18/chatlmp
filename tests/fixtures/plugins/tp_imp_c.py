"""A test plug-in that registers tp_imp_a's command while it is imported (tests/test_plugins.py)."""
from tp_import_regs import command

from chatlmp.agent.ops import register
from chatlmp.plugins import Plugin

register(command("imp.hello"))

PLUGIN = Plugin("impc")
