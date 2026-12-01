"""The MCP upload seal checks what a command will run, read the way the command reads it.

An MCP server started without `--allow-uploads` refuses any tool call that names an uploaded model (agent/mcp.py
`sealed`, `redact`). Two holes, both from the seal reading an argument by another rule than the command:

* a sweep or tune spec given as a string: the seal read it as a file whenever a file of that name existed, the loaders
  as the spec's own text when it opens with `{` (or spans lines). `compare --patch-out` lets the client create such a
  file in the server's working directory, so the seal inspected the harmless patch and the tune ran the spec naming
  the upload, and nothing refused its result (tune sets no `provenance.case`). A sweep ran the same way and only its
  result was refused.
* a run id with a space before it or a newline after it: the seal looked it up as given and found no run, so it was
  "not an upload"; `runs show` and `runs open` strip it and answered with the upload's run.
"""
from __future__ import annotations

import io
import json
import re

import pytest

from chatlmp.agent.errors import AgentError


@pytest.fixture(scope="module")
def sealed_upload(tmp_path_factory):
    """IEEE 118 uploaded from a MATPOWER file (the public case standing in for a licensed model)."""
    from chatlmp.agent.ops import run_op
    from chatlmp.cases import uploads as U

    d = tmp_path_factory.mktemp("sealed")
    m = d / "model.m"
    run_op("cases.export", {"case": "ieee118", "to": "m", "path": str(m)})
    cid = run_op("cases.import", {"files": [str(m)], "title": "sealed title"})["case"]["id"]
    yield cid
    U.delete(cid.removeprefix(U.PREFIX))


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A default MCP server (no --allow-uploads, no --allow-writes) whose working directory is a scratch folder."""
    from chatlmp.agent.mcp import Server

    monkeypatch.chdir(tmp_path)
    return Server(io.BytesIO())


def _call(server, name: str, args: dict):
    from chatlmp.agent import ops

    return server.call(ops.get(name), args)


def _refused(server, name: str, args: dict) -> AgentError:
    with pytest.raises(AgentError) as e:
        _call(server, name, args)
    assert e.value.code == "refused", e.value.message
    return e.value


def _upload_runs(cid: str) -> set[str]:
    from chatlmp.cases.uploads import upload_path

    d = upload_path(cid.removeprefix("upload-")) / "agent" / "runs"
    return {p.name for p in d.iterdir()} if d.is_dir() else set()


def test_a_tune_spec_named_like_a_file_is_still_read_as_the_command_reads_it(server, sealed_upload, tmp_path):
    text = ("{name: t, case: %s, command: dc, edits: [{op: branch_impedance, branch: 5, x_scale: $xs}], "
            "parameters: {xs: {bounds: [0.5, 2], x0: 1}}, objective: {match: [{metric: \"branch.p[5]\", target: 10}]}}"
            % sealed_upload)
    _refused(server, "tune.run", {"spec": text})
    # the client makes a file whose name is that text, in the server's working directory (allowed for MCP writes)
    _call(server, "compare", {"base": "ieee118", "other": "ieee118", "patch_out": text})
    assert (tmp_path / text).is_file()
    before = _upload_runs(sealed_upload)
    _refused(server, "tune.run", {"spec": text, "wait_s": 60})
    assert _upload_runs(sealed_upload) == before  # refused before anything ran on the upload


def test_a_sweep_spec_named_like_a_file_is_refused_before_it_runs(server, sealed_upload, tmp_path):
    sw = {"name": "s", "case": sealed_upload, "command": "dc", "parameters": {"k": {"values": [1.0]}},
          "edits": [{"op": "load_scale", "factor": "$k", "bus": 1}]}
    text = json.dumps(sw, separators=(",", ":"))
    _call(server, "compare", {"base": "ieee118", "other": "ieee118", "patch_out": text})
    assert (tmp_path / text).is_file()
    before = _upload_runs(sealed_upload)
    _refused(server, "sweep.run", {"spec": text, "wait_s": 60})
    assert _upload_runs(sealed_upload) == before


def test_a_spec_file_is_read_once_and_that_spec_is_the_one_run(server, sealed_upload, tmp_path, monkeypatch):
    """The command runs the spec the seal checked: the server reads the file once and hands the command the parsed
    spec, so a file swapped between the check and the run (another tool call can write files) is never run."""
    from pathlib import Path

    f = tmp_path / "corridor.yaml"
    f.write_text("name: s\ncase: ieee118\ncommand: dc\nparameters: {k: {values: [1.0]}}\n"
                 "edits: [{op: load_scale, factor: $k, bus: 1}]\n")
    reads = []
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda p, *a, **k: (reads.append(p.name), real(p, *a, **k))[1])
    out = _call(server, "sweep.run", {"spec": "corridor.yaml", "wait_s": 60})
    assert out.get("scenarios") == 1 or out.get("job"), out
    assert reads.count("corridor.yaml") == 1, reads


@pytest.mark.parametrize("op", ["sweep.run", "tune.run"])
def test_a_spec_path_into_an_upload_is_refused_unread(server, sealed_upload, op):
    """Reading the spec with the command's loader let its error text (a YAML parse error quotes the
    line) carry part of a sealed upload's own file to the client. A spec under the uploads folder is refused unread."""
    from chatlmp.cases.uploads import upload_path

    src = next((upload_path(sealed_upload.removeprefix("upload-")) / "files").iterdir())
    e = _refused(server, op, {"spec": str(src)})
    assert src.name not in e.message and "mpc" not in e.message.lower()


@pytest.mark.parametrize("op", ["sweep.run", "tune.run"])
def test_a_spec_that_does_not_load_is_refused_without_its_text(server, tmp_path, op):
    """A file that is not a spec answers with the seal's own refusal, never the loader's error, which quotes the file."""
    f = tmp_path / "notes.txt"
    f.write_text("secret: [unclosed\n  line two: SECRET-TOKEN\n")
    e = _refused(server, op, {"spec": "notes.txt"})
    assert "SECRET-TOKEN" not in e.message + str(e.fix) and "unclosed" not in e.message


def test_a_public_tune_spec_given_as_a_path_still_runs_over_mcp(server, tmp_path):
    """The seal hands the command the spec it parsed: a tune of a public case, named by its file, runs as before."""
    f = tmp_path / "fit.yaml"
    f.write_text("name: t\ncase: ieee118\ncommand: dc\nedits: [{op: branch_impedance, branch: 5, x_scale: $xs}]\n"
                 "parameters: {xs: {bounds: [0.5, 2], x0: 1}}\n"
                 "objective: {match: [{metric: \"branch.p[5]\", target: 10}]}\nmax_evals: 3\n")
    out = _call(server, "tune.run", {"spec": "fit.yaml", "wait_s": 120})
    assert out.get("evaluations") or out.get("job"), out


def test_a_result_whose_run_lives_under_an_upload_is_refused(upload_run):
    """A tune's result names no case in its provenance; the run it names is stored under the upload all the same."""
    from chatlmp.agent.mcp import redact

    with pytest.raises(AgentError) as e:
        redact("tune.run", {"command": "tune.run", "run": upload_run, "best": {"params": {"xs": 1.0}}})
    assert e.value.code == "refused"
    with pytest.raises(AgentError):
        redact("jobs.status", {"job": f" {upload_run}", "state": "done"})
    assert redact("tune.run", {"command": "tune.run", "run": "tu-0123456789ab"})["run"] == "tu-0123456789ab"


@pytest.fixture(scope="module")
def upload_run(sealed_upload):
    """An N-1 job stored under the upload (run from the CLI side, which may open uploads)."""
    from chatlmp.agent import jobs

    jobs.submit("n1", {"case": sealed_upload, "limit": 3})
    rid = next(n for n in sorted(_upload_runs(sealed_upload)) if n.startswith("n1-"))
    assert re.fullmatch(r"n1-[0-9a-f]{12}", rid)
    return rid


@pytest.mark.parametrize("pad", ["{}", " {}", "{}\n", "\t{} ", "{}\r\n"])
def test_a_padded_run_id_is_the_run_it_names(server, upload_run, pad):
    rid = pad.format(upload_run)
    _refused(server, "runs.show", {"id": rid})
    _refused(server, "runs.open", {"id": rid})
