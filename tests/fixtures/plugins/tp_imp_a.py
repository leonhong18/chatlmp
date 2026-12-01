"""A test plug-in that registers a case, a command and a tool while it is imported (tests/test_plugins.py): they are its
own, and a second plug-in registering any of them is refused."""
from tp_import_regs import command, provider, tool

from chatlmp import cases, tools
from chatlmp.agent.ops import register
from chatlmp.plugins import Plugin

cases.register(provider("imp-dup"))
register(command("imp.hello"))
tools.register(tool("imp-tool", "7"))

PLUGIN = Plugin("impa")
