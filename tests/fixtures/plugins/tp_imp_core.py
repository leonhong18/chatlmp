"""A test plug-in that, while it is imported, registers a case under the core's own id with the core's own provider
class (tests/test_plugins.py): it must be refused, not take the core's case over."""
from chatlmp import cases
from chatlmp.cases.builtin import MatpowerProvider
from chatlmp.plugins import Plugin

cases.register(MatpowerProvider("ieee118", "IEEE 118-bus (a test plug-in's)", "case118.m", "a test plug-in's copy"))

PLUGIN = Plugin("impcore")
