"""Download the public study cases into the data directory (never into git): `chatlmp cases fetch` and
`scripts/fetch_cases.py` (a thin wrapper over this module). Standard library only.

Each case lands in <data>/cases/<id>/ with a SOURCE.txt recording the URL, the checksum and the terms (docs/data.md).
A case is downloaded into a temporary folder beside its destination, checked against its SHA-256, and only then moved
into place, so a failed or cut-short download never leaves a half case that the provider would take as built.

Sources and terms (checked 2026-10-11):
  texas2k  Texas A&M ACTIVSg2000 "Texas2k", June 2016 version, via the no-form Google Drive link
           published on https://electricgrids.engr.tamu.edu/electric-grid-test-cases/activsg2000/ .
           Terms on that page: "This power system dataset is synthetic and does not represent any
           actual grid. It is provided by Texas A&M University researchers free for commercial or
           non-commercial use." Users are asked to cite the papers on /references/ (base case: [1]
           Birchfield et al., "Grid Structural Characteristics as Validation Criteria for Synthetic
           Networks", IEEE Trans. Power Systems 32(4), 2017). The newer version sits behind an
           email form, which this project does not fill in.
  ieee118  IEEE 118-bus and 300-bus test cases as distributed with MATPOWER, originally from the
  ieee300  UW Power Systems Test Case Archive. MATPOWER's LICENSE covers its code (BSD-3-Clause)
           and says the case files are not covered by it, so they are fetched on demand and never
           redistributed (docs/data.md).
"""
from __future__ import annotations

import hashlib
import http.cookiejar
import os
import re
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

MATPOWER_TAG = "8.0"
CASES = {
    "texas2k": {
        "url": "https://drive.google.com/uc?export=download&id=1tOIK_RVQaZZDo_oIi75bVdPsAlQ7J1l9",
        "sha256": "82c25e3fbae6a9d1d8aab42b1cc857b8dff3db60127ef0fa43eee4dc8e208ba7",
        "kind": "zip",
        "keep": ["Texas2000_June2016.m", "Texas2000_June2016.AUX", "Texas2000_June2016.RAW"],
        "terms": "Synthetic; 'free for commercial or non-commercial use' (TAMU ACTIVSg2000 page). "
                 "Cite Birchfield et al., IEEE Trans. Power Systems 32(4), 2017.",
    },
    "ieee118": {
        "url": f"https://raw.githubusercontent.com/MATPOWER/matpower/{MATPOWER_TAG}/data/case118.m",
        "sha256": "bc2e6f22b4b9e776572885ee4b50e4f4ab2ee0c5577e9126e86d906f14c4b5f7",
        "kind": "file",
        "name": "case118.m",
        "terms": "IEEE 118-bus test case as distributed with MATPOWER; MATPOWER's BSD-3-Clause licence covers its "
                 "code, not the case files. Fetched on demand, never redistributed.",
    },
    "ieee300": {
        "url": f"https://raw.githubusercontent.com/MATPOWER/matpower/{MATPOWER_TAG}/data/case300.m",
        "sha256": "2f79960409dccb9a47cb9de7c9c1173e6991875465f99b65b042d7c10197e12f",
        "kind": "file",
        "name": "case300.m",
        "terms": "IEEE 300-bus test case as distributed with MATPOWER; MATPOWER's BSD-3-Clause licence covers its "
                 "code, not the case files. Fetched on demand, never redistributed.",
    },
}
ZIP_CASE = "texas2k"  # the one case `from_zip` (an already-downloaded archive) applies to
ZIP_PAGE = "https://electricgrids.engr.tamu.edu/electric-grid-test-cases/activsg2000/"  # where that archive is published


class FetchError(RuntimeError):
    """A case that could not be fetched: `kind` is "download" (the network or the source) or "checksum"."""

    def __init__(self, case_id: str, kind: str, message: str):
        super().__init__(f"[{case_id}] {message}")
        self.case_id, self.kind = case_id, kind


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path) -> None:
    """Fetch url to dest. Handles Google Drive's large-file confirmation page."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", "chatlmp-fetch/0.1")]
    with opener.open(url, timeout=120) as resp:
        body = resp.read()
        ctype = resp.headers.get("Content-Type", "")
    if "text/html" in ctype and "drive.google" in url:
        m = re.search(rb'name="confirm" value="([^"]+)"', body) or re.search(rb"confirm=([0-9A-Za-z_-]+)", body)
        uuid = re.search(rb'name="uuid" value="([^"]+)"', body)
        fid = re.search(r"id=([^&]+)", url).group(1)
        if not m:
            raise RuntimeError("Google Drive returned an HTML page without a confirm token")
        url2 = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm={m.group(1).decode()}"
        if uuid:
            url2 += f"&uuid={uuid.group(1).decode()}"
        with opener.open(url2, timeout=120) as resp:
            body = resp.read()
    dest.write_bytes(body)


def _install(staged: Path, out: Path) -> None:
    """Move a finished case folder into place: the whole folder at once when there is none (or an empty one), else
    file by file (each an atomic replace, SOURCE.txt last), leaving any other file of the folder alone."""
    if out.is_dir() and not out.is_symlink() and not any(out.iterdir()):
        out.rmdir()
    if not out.exists() and not out.is_symlink():
        os.replace(staged, out)
        return
    out.mkdir(parents=True, exist_ok=True)
    for f in sorted(staged.iterdir(), key=lambda p: p.name == "SOURCE.txt"):
        os.replace(f, out / f.name)


def fetch(case_id: str, from_zip: str | Path | None = None, data: str | Path | None = None,
          log: Callable[[str], None] | None = None) -> dict:
    """Download one public case into `<data>/cases/<case_id>/` (`data`: the configured data directory, read when
    called) and return what was written: `case`, `dir`, `url`, `sha256`, `terms` and `files`. `from_zip` is an
    already-downloaded Texas2k archive used instead of the network. Raises KeyError for an unknown id, FetchError when
    the download fails or its checksum does not match (nothing is left in the data directory then)."""
    from .. import config

    spec = CASES[case_id]
    say = log or (lambda msg: None)
    cases_dir = Path(data if data is not None else config.DATA) / "cases"
    out = cases_dir / case_id
    cases_dir.mkdir(parents=True, exist_ok=True)
    # beside the destination, so the final move is a rename on one file system
    with tempfile.TemporaryDirectory(prefix=f".fetch-{case_id}-", dir=cases_dir) as tmp:
        dl, staged = Path(tmp) / "dl", Path(tmp) / "case"
        dl.mkdir()
        staged.mkdir()
        got = dl / ("case.zip" if spec["kind"] == "zip" else spec["name"])
        if spec["kind"] == "zip" and from_zip:
            shutil.copyfile(from_zip, got)
        else:
            say(f"[{case_id}] downloading {spec['url']}")
            try:
                download(spec["url"], got)
            except Exception as e:  # the network, the source's server, Google Drive's confirm page
                raise FetchError(case_id, "download", f"download failed: {type(e).__name__}: {e}") from e
        digest = sha256(got)
        if spec["sha256"] and digest != spec["sha256"]:
            raise FetchError(case_id, "checksum", f"checksum mismatch: {digest} != {spec['sha256']}")
        if spec["kind"] == "zip":
            with zipfile.ZipFile(got) as zf:
                for info in zf.infolist():
                    name = Path(info.filename).name
                    if name in spec["keep"]:
                        (staged / name).write_bytes(zf.read(info))
        else:
            os.replace(got, staged / spec["name"])
        files = sorted(p.name for p in staged.iterdir())
        (staged / "SOURCE.txt").write_text(
            f"case={case_id}\nurl={spec['url']}\nsha256={digest}\nterms={spec['terms']}\n"
        )
        _install(staged, out)
    say(f"[{case_id}] ok -> {out} (sha256 {digest[:12]}…)")
    return {"case": case_id, "dir": str(out), "url": spec["url"], "sha256": digest, "terms": spec["terms"],
            "files": [*files, "SOURCE.txt"]}
