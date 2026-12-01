"""A test plug-in's command module (tests/test_plugins.py): registers `dc` (a core command's name) on import."""
from chatlmp.agent.ops import Input, Op, register


class HelloIn(Input):
    pass


def run(inp, ctx) -> dict:
    return {"hello": "alpha", "next": ["chatlmp commands"]}


register(Op("dc", "Say hello (a test plug-in's command)", HelloIn, run, group="discover",
            examples=["chatlmp dc"], next=["chatlmp commands"]))
