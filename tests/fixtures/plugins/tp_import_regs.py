"""What the `tp_imp_*` test plug-ins register while their module is imported, not through their `Plugin` members
(tests/test_plugins.py): each builds its case, command or tool here and registers it at its own top level."""
from __future__ import annotations


def provider(case_id: str):
    from chatlmp_testplugins import Provider

    return Provider(case_id)


def tool(tool_id: str, key: str):
    from chatlmp.tools import Tool

    return Tool(tool_id, f"{tool_id} (test plug-in, at import)", key, "a test plug-in's tool", order=210)


def command(name: str):
    from chatlmp.agent.ops import Input, Op

    class HelloIn(Input):
        pass

    def run(inp, ctx) -> dict:
        return {"hello": name, "next": ["chatlmp commands"]}

    return Op(name, "Say hello (a test plug-in's command, registered at import)", HelloIn, run, group="discover",
              examples=[f"chatlmp {name.replace('.', ' ')}"], next=["chatlmp commands"])
