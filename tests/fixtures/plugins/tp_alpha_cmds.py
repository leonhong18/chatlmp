"""A test plug-in's command module (tests/test_plugins.py): registers `alpha.hello` on import."""
from chatlmp.agent.ops import Input, Op, register


class HelloIn(Input):
    pass


def run(inp, ctx) -> dict:
    return {"hello": "alpha", "next": ["chatlmp commands"]}


register(Op("alpha.hello", "Say hello (a test plug-in's command)", HelloIn, run, group="discover",
            examples=["chatlmp alpha hello"], next=["chatlmp commands"]))
