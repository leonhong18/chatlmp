"""A test plug-in's command module (tests/test_docs_claims.py): a market-like plug-in with its own guide."""
from chatlmp.agent.ops import Input, Op, register


class NoIn(Input):
    pass


def guide(inp, ctx) -> dict:
    return {"text": "the gamma market (a test plug-in)", "next": ["chatlmp gamma prices"]}


def prices(inp, ctx) -> dict:
    return {"prices": [], "next": ["chatlmp gamma guide"]}


register(Op("gamma.guide", "How the gamma market's commands work (a test plug-in)", NoIn, guide, group="gamma",
            examples=["chatlmp gamma guide"], next=["chatlmp gamma prices"]))
register(Op("gamma.prices", "Gamma's prices (a test plug-in)", NoIn, prices, group="gamma",
            examples=["chatlmp gamma prices"], next=["chatlmp gamma guide"]))
