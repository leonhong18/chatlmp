"""`spp.import` (CLI `chatlmp spp import --files PATH`, repeatable): copy SPP files you downloaded yourself into your
SPP files folder.

The op is a thin shell over `SppData.import_files` (`chatlmp_spp.importing` has the rules: names the package reads only,
`imported`/`unchanged`/`refused` per file, a file whose content is not the format its name claims refused, never a
silent overwrite, atomic writes, no network). The shared layer has no `markets import` command yet; one would call the
same method.
"""
from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from chatlmp.agent.ops import Input, Op, register

from .. import files as F


class ImportIn(Input):
    # Not required by the model, so the CLI takes it as the `--files` flag (a required `files` would be positional); the
    # validator still refuses an empty list.
    files: list[str] = Field(default_factory=list, max_length=1000, validate_default=True,
                             description="SPP files you downloaded from SPP's public portal, or folders of them (walked "
                                         "for files; repeat --files for each), e.g. `--files DA-LMP-SL-202611070100.csv`")

    @field_validator("files")
    @classmethod
    def _some(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("name at least one file or folder: --files <path> (repeatable)")
        return v


class ImportRow(BaseModel):
    file: str = Field(description="the path given, or the file found under a folder given")
    status: str = Field(description="`imported`, `unchanged` (the same bytes are already there) or `refused`")
    product: str | None = Field(None, description="the SPP product the name identifies (`chatlmp_spp.files`)")
    day: str | None = Field(None, description="the operating or delivery day in the name (an ISO date); None for a "
                                              "file SPP rewrites in place")
    to: str | None = Field(None, description="where it is, relative to the folder (imported or unchanged)")
    reason: str | None = Field(None, description="why it was refused, or why it was kept under a suffixed name")


class ImportOut(BaseModel):
    market: str
    folder: str = Field(description="your SPP files folder ($CHATLMP_SPP_FILES, else <data root>/spp/files)")
    imported: int
    unchanged: int
    refused: int
    files: list[ImportRow]
    notes: list[str]


def run_import(inp: ImportIn, ctx) -> dict:
    from ..backcast.data import SppData

    return SppData().import_files(inp.files, cancelled=None if ctx is None else ctx.cancelled)


def _extra(inp: ImportIn) -> dict:
    """What a run depends on beyond its inputs: the folder written to, and each path's size and time as given."""
    stamps = []
    for raw in inp.files:
        try:
            st = Path(raw).expanduser().stat()
            stamps.append([raw, st.st_size, st.st_mtime_ns])
        except (OSError, ValueError):
            stamps.append([raw, None, None])
    return {"folder": str(F.folder()), "files": stamps}


register(Op("spp.import", "Copy SPP files you downloaded yourself (or folders of them) into your SPP files folder "
            f"(${F.FILES_ENV}, else <data root>/spp/files), where every SPP op reads them. Only names the package reads "
            "are taken, and only when the content is that product's format (its header, and every row read as the ops "
            "read it); the same bytes already there are `unchanged`; other bytes under a name already there are kept "
            "beside it as <stem>__<sha12>.<ext> (the newest wins when read), never overwritten. Nothing is fetched: "
            "download the files yourself from SPP's public Integrated Marketplace portal, under SPP's terms "
            "(non-commercial use with citation; commercial use needs SPP's written permission).",
            ImportIn, run_import, output=ImportOut, group="spp", side_effects=True, hash_extra=_extra,
            examples=["chatlmp spp import --files ~/Downloads/DA-LMP-SL-202611070100.csv",
                      "chatlmp spp import --files ~/Downloads/spp-files/  # every SPP file under the folder",
                      "chatlmp spp import --files DA-BC-202611070100.csv --files Hub_Definitions.csv"],
            next=["chatlmp spp areas  # both balancing areas, each one's MEC from the price file",
                  "chatlmp markets decompose --market spp",
                  "chatlmp markets params --market spp --prefix data.terms.  # the terms of SPP files, cited"]))
