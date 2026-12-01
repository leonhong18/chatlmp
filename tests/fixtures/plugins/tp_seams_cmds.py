"""A test plug-in's command module (tests/test_plugins.py): registers `seams.hello` on import."""
from chatlmp.agent.ops import Input, Op, register


class HelloIn(Input):
    pass


def run(inp, ctx) -> dict:
    return {"hello": "seams", "next": ["chatlmp commands"]}


register(Op("seams.hello", "Say hello (a test plug-in's command)", HelloIn, run, group="discover",
            examples=["chatlmp seams hello"], next=["chatlmp commands"]))
