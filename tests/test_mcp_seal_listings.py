"""The MCP upload seal over listings (agent/mcp.py `redact`): a sweep the owner ran on a snapshot of an uploaded model
is not listed to an MCP agent. `sweep.list` rows carried neither the run's folder nor its resolved case (a
snapshot-targeted spec has `case: null`), so both of redact's tests passed the row, and the agent saw the sweep's
name, solve, design, size and state."""
from __future__ import annotations

import io

import pytest

from test_mcp_seal_specs import sealed_upload  # noqa: F401  (fixture: IEEE 118 uploaded from a MATPOWER file)


@pytest.fixture(scope="module")
def upload_sweep(sealed_upload):  # noqa: F811
    """The owner's sweep on a snapshot of the upload, run from the CLI side (which may open uploads)."""
    from chatlmp.agent import jobs
    from chatlmp.agent.ops import run_op

    snap = run_op("snapshot.create", {"case": sealed_upload, "edits": ["load_scale area=1 factor=1.01"]})["snapshot"]
    spec = {"name": "owner-sealed-sweep", "snapshot": snap, "command": "dc", "parameters": {"k": {"values": [1.0]}},
            "edits": [{"op": "load_scale", "factor": "$k", "bus": 1}]}
    out, done = jobs.submit("sweep.run", {"spec": spec})
    assert done, out
    return out["run"] if "run" in out else out["job"]["id"]


@pytest.mark.parametrize("op", ["sweep.run", "tune.run"])
def test_a_spec_file_that_is_not_a_spec_names_none_of_its_keys_with_uploads_allowed(tmp_path, monkeypatch, op):
    """On a server started with --allow-uploads the spec used to go straight to the loader, whose validation error
    listed the file's own top-level keys ("CANARY_KEY: Extra inputs are not permitted"), and its YAML error quoted the
    failing line: any file an agent names gave part of itself back. It is refused without its text, as on a sealed
    server; a spec the client wrote inline still gets the loader's own message."""
    from chatlmp.agent import ops
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.mcp import Server

    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text("CANARY_KEY: CANARY-VALUE\nother: 1\n")
    (tmp_path / "broken.yaml").write_text("token: CANARY-TOKEN\nname: [oops\n")
    srv = Server(io.BytesIO(), allow_uploads=True)
    for name in ("config.yaml", str(tmp_path / "broken.yaml")):
        with pytest.raises(AgentError) as e:
            srv.call(ops.get(op), {"spec": name})
        assert "CANARY" not in e.value.message + str(e.value.fix), e.value.message
    with pytest.raises(AgentError) as e:
        srv.call(ops.get(op), {"spec": {"name": "x"}})
    assert e.value.code == "invalid_input"  # an inline spec: the loader says what is wrong


def test_a_sweep_on_an_upload_snapshot_is_not_listed_over_mcp(upload_sweep):
    from chatlmp.agent import ops
    from chatlmp.agent.mcp import Server

    owner = ops.run_op("sweep.list", {"limit": 1000})["sweeps"]
    (row,) = [r for r in owner if r["run"] == upload_sweep]  # the owner sees it, with its case resolved
    assert row["case"] and row["case"].startswith("upload-")
    listed = Server(io.BytesIO()).call(ops.get("sweep.list"), {"limit": 1000})["sweeps"]
    assert upload_sweep not in {r["run"] for r in listed}
    assert "owner-sealed-sweep" not in {r.get("name") for r in listed}
