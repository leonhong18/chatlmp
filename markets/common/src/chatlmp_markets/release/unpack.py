"""Download an asset, check it against its pin, and unpack it safely and atomically into `data_root()/<name>`.

The download streams into a uniquely named temporary file inside `data_root()`; a size or sha256 mismatch deletes that
file and refuses. The archive must hold one top folder `<name>/` of regular files and folders only (no absolute names,
no `..`, no links, no devices); it is extracted into a uniquely named `.<name>.tmp-*` folder beside the destination,
checked (`asset.json` names this asset), and renamed into place. A previous copy is renamed aside first and removed
only after the new one is in; a previous folder holding anything its asset did not write there (a package's inputs, a
local build, a verification file of the user's own, at any depth) is never replaced: install refuses and names it.
What the asset wrote is the list its `asset.json` gives (`files`); an asset packed before that list existed, or a
folder with no readable `asset.json`, is held to the asset format (`asset.json`, `ATTRIBUTION.md`, `verification.json`
and each case folder's packed files). The unpacked files get the time they were unpacked (the archive's members carry
time 0). Nothing else under `data_root()` is touched.
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import secrets
import shutil
import tarfile
import tempfile
from pathlib import Path

from .layout import (FORMAT, LAYOUT, NAME, PACKED_CASE_FILES, VERIFICATION, ReleaseError, build_command, check_name,
                     command, data_root, pins)

CHUNK = 1 << 20
NAME_OK = NAME.match
# What an unpacked asset folder of the format before `asset.json` listed its `files` holds at its top. Anything else
# (a market package's own inputs or a local build) is the user's, so install refuses to replace the folder.
ASSET_ENTRIES = frozenset({"asset.json", "ATTRIBUTION.md", "cases", VERIFICATION})
MAX_DOWNLOAD = 4 << 30  # bytes: an archive larger than this is refused when its pin gives no size
MAX_UNPACKED = 16 << 30  # bytes: the members' total size, a guard against a decompression bomb
SCHEMES = ("http", "https", "file")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def _download(url: str, dest: Path, *, expect_bytes: int | None, timeout: float) -> tuple[str, int]:
    """Stream `url` into `dest` (already created): its sha256 and size. Refuses a size over the pin's (or MAX_DOWNLOAD)."""
    import urllib.error
    import urllib.parse
    import urllib.request  # here, not at import: a market package reads `case_dir` without loading HTTP

    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in SCHEMES:
        raise ReleaseError(f"{url!r}: only http, https and file URLs are fetched", "invalid")
    limit = expect_bytes if expect_bytes is not None else MAX_DOWNLOAD
    h, n = hashlib.sha256(), 0
    req = urllib.request.Request(url, headers={"User-Agent": command("markets-release").replace(" ", "-")})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
            while True:
                b = r.read(CHUNK)
                if not b:
                    break
                n += len(b)
                if n > limit:
                    raise ReleaseError(f"{url}: larger than the {limit} bytes expected", "checksum",
                                       "the asset is not the pinned one; fetch the pinned release")
                h.update(b)
                f.write(b)
    except ReleaseError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ReleaseError(f"could not download {url}: {e}", "download", "check the network and the URL, then try "
                                                                         "again") from None
    return h.hexdigest(), n


def _members(tar: tarfile.TarFile, name: str) -> list[tarfile.TarInfo]:
    """Every member, checked: one top folder `name/`, regular files and folders only, nothing outside it."""
    members, seen, total = tar.getmembers(), set(), 0
    tops = {m.name.rstrip("/").split("/")[0] for m in members if m.name}
    if len(tops) == 1 and name not in tops and all(NAME_OK(t) for t in tops):
        other = next(iter(tops))
        raise ReleaseError(f"the archive is the {other!r} asset, not {name!r}: refused", "unsafe",
                           f"fetch the {name} asset itself, or fetch this file as {other!r}")
    for m in members:
        raw = m.name
        bad = None
        if not raw or raw.startswith(("/", "\\")) or "\\" in raw or ":" in raw.split("/", 1)[0]:
            bad = "an absolute or non-POSIX name"
        elif ".." in raw.split("/"):
            bad = "a '..' component"
        elif posixpath.normpath(raw) != raw.rstrip("/"):
            bad = "a name that is not in normal form"
        elif raw.rstrip("/").split("/")[0] != name:
            bad = f"a member outside the top folder {name}/"
        elif m.issym() or m.islnk():
            bad = "a link"
        elif not (m.isfile() or m.isdir()):
            bad = "a device, FIFO or other special file"
        elif raw.rstrip("/") in seen:
            bad = "a duplicate member"
        if bad:
            raise ReleaseError(f"the archive holds {bad} ({raw!r}): refused", "unsafe",
                               "the asset is not a release asset; fetch the pinned release")
        seen.add(raw.rstrip("/"))
        total += m.size if m.isfile() else 0
        if total > MAX_UNPACKED:
            raise ReleaseError(f"the archive unpacks to more than {MAX_UNPACKED} bytes: refused", "unsafe")
    if f"{name}/asset.json" not in seen:
        raise ReleaseError(f"the archive has no {name}/asset.json: not a release asset", "unsafe")
    return members


def _remove_aside(p: Path) -> None:
    """Remove a folder this module renamed aside (a link is unlinked, never followed)."""
    if p.is_symlink() or p.is_file():
        p.unlink(missing_ok=True)
    elif p.exists():
        shutil.rmtree(p, ignore_errors=True)


def _swap(new: Path, final: Path) -> None:
    """Put `new` at `final` with renames only; an existing `final` is renamed aside, then removed."""
    root = final.parent
    for _ in range(8):  # another process may put its copy in between two renames: move that aside too
        aside = None
        if os.path.lexists(final):
            aside = root / f".{final.name}.old-{secrets.token_hex(8)}"
            try:
                os.rename(final, aside)
            except FileNotFoundError:
                aside = None
        try:
            os.rename(new, final)
        except OSError:
            if aside is not None and not os.path.lexists(final):
                os.rename(aside, final)  # put the old copy back before trying again
                aside = None
            if aside is not None:
                _remove_aside(aside)
            continue
        if aside is not None:
            _remove_aside(aside)
        return
    raise ReleaseError(f"could not move the new {final.name} into place (another process kept replacing it)",
                       "download", "try again once the other fetch or build has finished")


def _fresh_times(folder: Path) -> None:
    """Give the unpacked files the time they were unpacked: the archive's members carry time 0 (so packing is
    deterministic), which a cleaner would take for 1970."""
    for p in [folder, *folder.rglob("*")]:
        if not p.is_symlink():
            os.utime(p, None)


def written(final: Path, name: str) -> set[str]:
    """The files the asset unpacked at `final` wrote there, as '/'-separated paths inside it: its `asset.json`'s `files`
    and `asset.json` itself. An asset packed before that list existed, or a folder with no readable `asset.json`, is
    held to the asset format: `ASSET_ENTRIES`' files at the top, and `PACKED_CASE_FILES` in each case folder that its
    `asset.json` or the layout names."""
    try:
        info = json.loads((final / "asset.json").read_text())
    except (OSError, ValueError):
        info = None
    info = info if isinstance(info, dict) else {}
    files = info.get("files")
    if isinstance(files, list) and all(isinstance(f, str) for f in files):
        return {*files, "asset.json"}
    folders = {f"cases/{p.folder}" for p in LAYOUT.get(name, ())}
    cases = info.get("cases")
    if isinstance(cases, dict):
        folders |= {v.strip("/") for v in cases.values() if isinstance(v, str)}
    tops = {e for e in ASSET_ENTRIES if e != "cases"}
    return tops | {f"{d}/{f}" for d in folders for f in PACKED_CASE_FILES}


def foreign(final: Path, name: str) -> list[str]:
    """What the folder `final` holds that its asset did not write (`written`), at any depth: each file or link by its
    path, and a folder holding none of the asset's files by its own path (with a trailing '/'), not its contents. A
    folder with no file in it at all holds nothing to lose, and is not named."""
    keep = written(final, name)
    dirs = {"/".join(k.split("/")[:i]) for k in keep for i in range(1, k.count("/") + 1)}
    out: list[str] = []

    def walk(d: Path, rel: str) -> None:
        for p in sorted(d.iterdir(), key=lambda q: q.name):
            r = rel + p.name
            is_dir = p.is_dir() and not p.is_symlink()
            if is_dir and r in dirs:
                walk(p, r + "/")
            elif not is_dir and r in keep:
                continue
            elif not is_dir or any(q.is_file() or q.is_symlink() for q in p.rglob("*")):
                out.append(r + ("/" if is_dir else ""))

    walk(final, "")
    return out


def _refuse_foreign(final: Path, name: str) -> None:
    """Refuses to replace an existing asset folder that holds anything its asset did not write (`foreign`): those files
    are the user's (a package's inputs, a local build or a verification result kept there), and replacing the folder
    would delete them."""
    if not final.is_dir() or final.is_symlink():
        return
    extra = foreign(final, name)
    if extra:
        shown = ", ".join(extra[:10]) + (f" and {len(extra) - 10} more" if len(extra) > 10 else "")
        raise ReleaseError(f"{final} holds {shown}, which the asset installed there did not write: installing would "
                           "delete them, so nothing was replaced", "unsafe",
                           f"move {shown} out of {final} (a market package keeps its own inputs and results outside "
                           "the asset folder), then fetch or build again")


def install(archive: Path, name: str) -> Path:
    """Unpack the asset archive `archive` into `data_root()/<name>`, atomically; the folder."""
    check_name(name)
    root = data_root()
    root.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{name}.tmp-", dir=root))
    try:
        try:
            with tarfile.open(archive, "r:gz") as tar:
                members = _members(tar, name)
                tar.extractall(tmp, members=members, filter="data")
        except (tarfile.TarError, EOFError, OSError, ValueError) as e:  # FilterError is a TarError
            raise ReleaseError(f"the archive cannot be read: {e}", "unsafe",
                               "the asset is damaged or not a release asset; fetch it again") from None
        new = tmp / name
        try:
            info = json.loads((new / "asset.json").read_text())
        except (OSError, ValueError) as e:
            raise ReleaseError(f"its asset.json cannot be read: {e}", "unsafe") from None
        if not isinstance(info, dict) or info.get("asset") != name:
            got = info.get("asset") if isinstance(info, dict) else None
            raise ReleaseError(f"the archive is asset {got!r}, not {name!r}: refused", "unsafe",
                               f"fetch the {name} asset itself")
        if info.get("format") != FORMAT:
            raise ReleaseError(f"asset format {info.get('format')!r} is not {FORMAT}: refused", "unsafe",
                               "update the markets package, which reads this format")
        _fresh_times(new)
        final = root / name
        _refuse_foreign(final, name)
        _swap(new, final)
        return final
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fetch(name: str, *, url: str | None = None, sha256: str | None = None, timeout: float = 60) -> dict:
    """Download the asset `name` (its pin's URL, or `url`), check its sha256 (the pin's, or `sha256`) and size, and
    unpack it into `data_root()/<name>`. Refuses an asset with no sha256 to check against, naming `markets build`."""
    check_name(name)
    pin = pins().get(name)
    if pin is None and url is None:
        raise ReleaseError(f"no asset {name!r} in the release", "unknown",
                           f"the assets: {', '.join(pins())}; or pass --url and --sha256")
    pin = pin or {}
    want = (sha256 or pin.get("sha256") or "").lower() or None
    if want is None:
        raise ReleaseError(f"asset {name!r} is not released yet (its pin has no sha256)", "unreleased",
                           f"build it from your own OpenStreetMap file: `{build_command(name)}` "
                           "(docs/markets/data.md, \"Building it yourself\"), or fetch a mirror's copy with --url and "
                           "the --sha256 you trust")
    if len(want) != 64 or any(c not in "0123456789abcdef" for c in want):
        raise ReleaseError("--sha256 must be 64 hex digits", "invalid")
    src = url or pin.get("url")
    if not src:
        raise ReleaseError(f"asset {name!r} has a checksum but no URL", "unreleased", "pass --url")
    expect = pin.get("bytes") if (sha256 is None or sha256.lower() == pin.get("sha256")) else None
    root = data_root()
    root.mkdir(parents=True, exist_ok=True)
    fd, part = tempfile.mkstemp(prefix=f".{name}.", suffix=".download", dir=root)
    os.close(fd)
    part = Path(part)
    try:
        got, size = _download(src, part, expect_bytes=expect, timeout=timeout)
        if got != want:
            hint = ("check the --sha256 you gave against the one the mirror publishes; if it is right, the download "
                    "is damaged or not that asset" if sha256 else
                    "the download is damaged or not the pinned asset; fetch it again")
            raise ReleaseError(f"asset {name!r}: sha256 {got} does not match {want}: refused", "checksum",
                               f"{hint}, or build it yourself with `{build_command(name)}`")
        if expect is not None and size != expect:
            raise ReleaseError(f"asset {name!r}: {size} bytes, not the {expect} pinned: refused", "checksum")
        final = install(part, name)
    finally:
        part.unlink(missing_ok=True)
    info = json.loads((final / "asset.json").read_text())
    return {"asset": name, "dir": str(final), "url": src, "sha256": got, "bytes": size,
            "release": info.get("release"), "cases": info.get("cases", {}), "notice": info.get("notice"),
            "attribution": str(final / "ATTRIBUTION.md")}
