"""A test plug-in's command module (tests/test_plugins.py): registers `beta.hello` on import."""
from chatlmp.agent.ops import Input, Op, register


class HelloIn(Input):
    pass


def run(inp, ctx) -> dict:
    return {"hello": "beta", "next": ["chatlmp commands"]}


register(Op("beta.hello", "Say hello (a test plug-in's command)", HelloIn, run, group="discover",
            examples=["chatlmp beta hello"], next=["chatlmp commands"]))
