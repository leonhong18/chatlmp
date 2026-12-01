"""`miso.import`: file MISO reports a person saved by hand into the archive the MISO ops read.

MISO's website terms forbid automated access ("agents, robots, scripts, or spiders"), so this package never downloads
anything: a person saves the reports in a browser from MISO's public site, under its terms, and this op only files
those files. Each file is checked by its parser first (`data/inbox.py`), then copied into
`<archive>/<product>/<YYYY-MM-DD>/<name>` (`files.py`); the person's own file is never moved, changed or deleted, and
nothing contacts the network. One row per file: `filed`, `kept` (the same bytes are already filed), `versioned` (new
bytes under a filed name, filed beside it as `<stem>__<sha12>.<ext>`) or `skipped` (with the reason; never copied).
"""
from __future__ import annotations

from pathlib import Path

from pydantic import Field

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, Op, Output, register

from .. import files

HELP = ("File MISO reports you downloaded by hand into the archive the MISO ops read. It only files what you saved "
        "yourself from MISO's public site: MISO's terms forbid automated access, so nothing is ever downloaded and no "
        "host is contacted. Each file is checked by its reader, then copied (never moved) to "
        "<archive>/<product>/<day>/<name>; one row per file: filed, kept (same bytes already filed), versioned (new "
        "bytes under a filed name) or skipped (with the reason). Reports whose layout a MISO Readers' Guide documents "
        "are read out of the box; every other report is read only through a column mapping you write "
        "(<archive>/mapping.toml or $CHATLMP_MISO_MAPPING), and is skipped, with that reason, until you do. The "
        "archive is $CHATLMP_MISO_ARCHIVE, else <data dir>/miso/archive. Raw MISO files stay on this machine: never "
        "share them.")


class ImportIn(Input):
    # a default, validated, so the CLI takes it as a repeatable `--files` flag rather than a positional
    files: list[str] = Field(default_factory=list, min_length=1, max_length=10000, validate_default=True,
                             description="the files you saved by hand from MISO's public site, or folders holding them "
                                         "(searched recursively), each keeping the name MISO gave it "
                                         "(an NSI or NAI series you save is named YYYYMMDD[THHMM]_nsi_5min.json or "
                                         "_nai.json)")


class ImportOut(Output):
    archive: str = Field(description="the archive the files were filed into")
    rows: list[dict] = Field(description="one per file: file, product, day (the archive's day folder), status "
                                         "(filed, kept, versioned or skipped), path (relative to the archive) and reason")
    counts: dict = Field(description="files per status")
    notes: list[str]


def run_import(inp: ImportIn, ctx) -> dict:
    from ..data.inbox import import_files

    given = [Path(f).expanduser() for f in inp.files]
    missing = [str(p) for p in given if not p.exists()]
    if len(missing) == len(given):
        raise AgentError("not_found", f"no such file or folder: {', '.join(missing[:5])}",
                         "give the files you saved from MISO's public site (or the folder holding them); a relative "
                         "path starts in the working directory",
                         {"market": "miso"})
    root = files.files_root()
    rows = [r.to_dict() for r in import_files(given, root)]
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in files.STATUSES}
    notes = ["Only files a person downloaded by hand are filed: MISO's terms forbid automated access, so this package "
             "never downloads anything.",
             "MISO's terms forbid redistribution and derivative works: keep the filed files and the prices read from "
             "them on this machine, and never publish a comparison of MISO's prices."]
    if counts["skipped"]:
        notes.append(f"{counts['skipped']} file(s) skipped: each row's reason says why; nothing of theirs was copied")
    return {"archive": str(root), "rows": rows, "counts": counts, "notes": notes}


def _extra(inp: ImportIn) -> dict:
    """Every call files anew (the person's files and the archive change between calls): the archive, each path given
    with its size and modification time, and the clock."""
    import time

    def stamp(p: Path):
        try:
            st = p.stat()
            return [str(p), st.st_size, st.st_mtime_ns]
        except OSError:
            return [str(p), None, None]

    return {"archive": str(files.files_root()), "files": [stamp(Path(f).expanduser()) for f in inp.files],
            "at": time.time_ns()}


register(Op("miso.import", HELP, ImportIn, run_import, output=ImportOut, group="markets", side_effects=True,
            hash_extra=_extra,
            examples=["chatlmp miso import --files ~/Downloads/miso",
                      "chatlmp miso import --files 20260308_da_exante_lmp.csv --files 20260307_da_bc.xls"],
            next=["chatlmp markets backcast --market miso --rung E0",
                  "chatlmp markets decompose --market miso --limit 50",
                  "chatlmp miso rdt --day <day>"]))
