"""A sweep or tune spec path that names no file is refused over MCP as not found, naming the path the client gave,
not as a spec that "does not load"."""
from __future__ import annotations

import pytest

from chatlmp.agent import mcp, ops
from chatlmp.agent.errors import AgentError


@pytest.mark.parametrize("command", ["sweep.run", "tune.run"])
@pytest.mark.parametrize("seal", [True, False])
def test_a_missing_spec_file_is_not_found(command, seal):
    with pytest.raises(AgentError) as e:
        mcp._read_specs(ops.get(command), {"spec": "no-such-folder/no-such-spec.yaml"}, seal=seal)
    assert e.value.code == "not_found" and "no-such-folder/no-such-spec.yaml" in e.value.message


def test_an_existing_file_that_is_no_spec_stays_refused_unread(tmp_path):
    p = tmp_path / "notes.yaml"
    p.write_text("secret: [1, 2\n")
    with pytest.raises(AgentError) as e:
        mcp._read_specs(ops.get("sweep.run"), {"spec": str(p)})
    assert e.value.code == "refused" and "secret" not in e.value.message + (e.value.fix or "")
