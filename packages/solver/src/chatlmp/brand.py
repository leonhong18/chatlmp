"""The product name in one place: the CLI command, the MCP server name and the display name.

A rename is the line below, plus the console script's name in the repository's `pyproject.toml` (`[project.scripts]`,
held equal to COMMAND by tests/test_agent_packaging.py; then `uv sync`). Two files cannot import this one and carry
DISPLAY_NAME themselves: NOTICE and CITATION.cff (update them with a rename). The
environment variables' `CHATLMP_` prefix is spelled out where each is read; the earlier name's compatibility paths
are in legacy.py.
"""
COMMAND = "chatlmp"
DISPLAY_NAME = "Chat LMP"
MCP_SERVER = COMMAND
