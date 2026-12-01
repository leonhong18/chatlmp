"""A test plug-in's command module (tests/test_plugins.py): registers `notes.c00` … `notes.c39`, each with a summary
thousands of characters long (a market package's per-market notes), and `notes.pick`, whose text inputs an agent
naturally sends as JSON numbers (an interval index, an ID)."""
from pydantic import Field

from chatlmp.agent.ops import Input, Op, register

NOTES = " ".join(f"For market {i}: a long note about how this market's rules differ, kept in the summary." for i in
                 range(60))


class NoIn(Input):
    pass


class PickIn(Input):
    interval: str = Field(description="an interval: its index in the day, counted from 0")
    id: str = Field("90001", description="a flowgate ID (invented)")


def run(inp, ctx) -> dict:
    return {"notes": "ok", "next": ["chatlmp commands"]}


def run_pick(inp: PickIn, ctx) -> dict:
    return {"interval": inp.interval, "id": inp.id, "next": ["chatlmp commands"]}


for k in range(40):
    register(Op(f"notes.c{k:02d}", f"Command {k} of the notes market. {NOTES}", NoIn, run, group="notes",
                examples=[f"chatlmp notes c{k:02d}"], next=["chatlmp commands"]))
register(Op("notes.pick", "Pick one interval and flowgate", PickIn, run_pick, group="notes",
            examples=["chatlmp notes pick --interval 7 --id 9000"], next=["chatlmp commands"]))
