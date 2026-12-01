"""The suite's data sandbox (chatlmp.testing, docs/testing.md): every path the app binds at import is the session's,
every directory the app writes is a real one there, nothing in it links back into the shared data, and the leak guard
names a write that got past it, whatever a test does to the environment. A plug-in package's suite gets the same
sandbox by loading `chatlmp.testing.pytest_plugin` (the last tests here run one); its own stores are its sandbox
extension's, and its own suite checks them."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from chatlmp import config
from chatlmp.agent.store import agent_root
from chatlmp.cases import uploads
from chatlmp.model import layout
from chatlmp.testing import SandboxExtension, sandbox as S

DATA = Path(os.environ["CHATLMP_DATA"])
SESSION = DATA.parent
TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent


def ISOLATED(root: Path) -> list[str]:
    """A nested pytest's own root and no ini file, wherever its folder sits: under this checkout it would otherwise
    find the checkout's pyproject.toml and take its addopts."""
    return ["--rootdir", str(root), "-c", os.devnull]
WRITTEN = ["uploads", "runs", "cache", "snapshots", "timeseries"]


@pytest.fixture(scope="module")
def sandbox():
    """This session's sandbox, as the conftest started it."""
    sb = S.current()
    assert sb is not None and sb.data == DATA
    return sb


def test_bound_paths_are_the_sessions(sandbox):
    assert SESSION.name.startswith(S.PREFIX) and sandbox.session == SESSION
    bound = [config.DATA, config.CASES_DIR, config.CACHE_DIR, layout.CACHE_DIR, uploads.UPLOADS]
    assert [p for p in bound if p != DATA and DATA not in p.parents] == []
    assert agent_root() == SESSION / "agent"


def test_the_session_is_not_in_tmpdir(sandbox):
    """macOS's dirhelper deletes $TMPDIR files not accessed for 3 days, and clones keep their source's dates."""
    assert SESSION.parent == sandbox.root
    assert Path(tempfile.gettempdir()).resolve() not in SESSION.resolve().parents
    if sandbox.root == REPO / ".test-sandbox":
        ignored = subprocess.run(["git", "check-ignore", "-q", str(SESSION)], cwd=REPO)
        assert ignored.returncode == 0, ".test-sandbox/ must be git-ignored"


def test_written_directories_are_real(sandbox):
    assert set(WRITTEN) <= set(sandbox.overlay)
    for rel in WRITTEN:
        p = DATA
        for part in rel.split("/"):
            p = p / part
            assert not p.is_symlink(), f"{rel}: {p} is a link, so a write there reaches the shared data"
    assert all((DATA / d).is_dir() for d in ("uploads", "runs"))


def test_no_link_leads_back_into_the_real_data(sandbox):
    """Only the overlay's own links (finished disclosure days; symlinks off macOS) point into the real data; a link a
    clone carried (an absolute one under `cache/`) is re-pointed at the overlay's copy."""
    real = [sandbox.real_data.resolve()]
    if sandbox.real_data.is_dir():
        real += [c.resolve() for c in sandbox.real_data.iterdir()]
    escapes = []
    for d, dirs, files in os.walk(DATA):
        for p in (Path(d) / n for n in dirs + files):
            if p.is_symlink() and p not in sandbox.made:
                t = p.resolve()
                if any(t == r or r in t.parents for r in real):
                    escapes.append(f"{p} -> {t}")
    assert escapes == []
    farms = [DATA / rel for rel, mode in sandbox.overlay.items() if mode == "farm"]
    for d in (d for d in farms if d.is_dir()):  # a run without data has none
        assert all((p / "done").is_file() for p in d.iterdir() if p.is_symlink())  # an unfinished entry parses here


def test_a_failed_clone_fails_loudly(sandbox, tmp_path):
    if not S.CLONES:
        pytest.skip("clones are macOS-only; elsewhere read-only entries are symlinks by design")
    with pytest.raises(RuntimeError, match="could not clone"):
        sandbox.clone(tmp_path / "vanished", tmp_path / "dst", "read", tries=2)
    assert not (tmp_path / "dst").exists() and not (tmp_path / "dst").is_symlink()


def test_a_killed_runs_session_is_pruned(tmp_path):
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    for name, pid in (("gs-test-dead", dead.pid), ("gs-test-alive", os.getpid()), ("gs-test-building", None)):
        (tmp_path / name).mkdir()
        if pid is not None:
            (tmp_path / name / "pid").write_text(str(pid))
    S.prune(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["gs-test-alive", "gs-test-building"]


def test_an_overwrite_that_keeps_the_old_mtime_is_seen(sandbox, tmp_path):
    f = tmp_path / "a.parquet"
    f.write_text("new contents")
    os.utime(f, (0, 0))  # what cp -p or an archive's times leave behind; ctime still moves
    assert str(f) in S.changed([tmp_path], sandbox.started)


def test_two_modes_for_one_path_are_refused():
    a, b = SandboxExtension("a", {"x": "write"}), SandboxExtension("b", {"x": "fresh"})
    assert S.overlay_table([a, SandboxExtension("c", {"x": "write"})])["x"] == "write"
    with pytest.raises(S.SandboxError, match="'x' is 'write' for sandbox extension 'a' and 'fresh'"):
        S.overlay_table([a, b])
    with pytest.raises(S.SandboxError, match="the core"):
        S.overlay_table([SandboxExtension("d", {"uploads": "write"})])
    with pytest.raises(S.SandboxError, match="not one of"):
        S.overlay_table([SandboxExtension("e", {"y": "link"})])


LEAKY = '''
import os
import shutil
from pathlib import Path

import pytest

REAL = Path(os.environ["LEAK_TEST_REAL"])


def test_writes_past_the_sandbox():
    (REAL / "cache" / "escaped.txt").write_text("x")


def test_overwrites_keeping_the_old_mtime():
    shutil.copy2(REAL / "cache" / "b.txt", REAL / "cache" / "a.txt")


def test_tries_to_silence_the_guard():
    os.environ["CHATLMP_LEAK_GUARD"] = "0"


@pytest.mark.e2e
def test_a_skipped_e2e_item():
    pytest.skip("no dev servers")


def test_removes_a_file_behind_a_link():
    os.unlink(REAL / "data" / "f.txt")  # only the directory's times record a removal
'''


def _sessions_env(tmp_path: Path, real: Path, drop: tuple[str, ...] = ()) -> dict:
    """The environment of a nested pytest over the scratch "real" data directory `real`: this process's, in which every
    store this session's sandbox set (the core's and each installed sandbox extension's, `Sandbox.env`) already names
    this session's copy, so the nested sandbox takes those copies as its real stores and the shared ones stay out of
    reach; with its own data directory and sessions folder, and no leak-guard switch."""
    e = {k: v for k, v in os.environ.items() if k not in ("CHATLMP_LEAK_GUARD", *drop)}
    e.update(S.current().env)
    e.update(CHATLMP_DATA=str(real), CHATLMP_TEST_ROOT=str(tmp_path / "sessions"), LEAK_TEST_REAL=str(real))
    return e


def _nested(tmp_path: Path, *select: str, **env) -> subprocess.CompletedProcess:
    """A pytest process with this conftest over a scratch "real" data directory, running LEAKY."""
    real = tmp_path / "real"
    (real / "cache").mkdir(parents=True)
    for name in ("a.txt", "b.txt"):
        (real / "cache" / name).write_text(name)
        os.utime(real / "cache" / name, (1e9, 1e9))
    (real / "data").mkdir()
    (real / "data" / "f.txt").write_text("f")
    for link in "abcdefgh":  # links the walk reaches before the directory itself, as cache/line-data/baseline-root
        (real / link).symlink_to(real / "data")
    (tmp_path / "test_leaky.py").write_text(LEAKY)
    e = _sessions_env(tmp_path, real)
    e.update(PYTHONPATH=os.pathsep.join([str(TESTS), e.get("PYTHONPATH", "")]), **env)
    args = [f"{tmp_path / 'test_leaky.py'}::{t}" for t in select] or [str(tmp_path / "test_leaky.py")]
    return subprocess.run([sys.executable, "-m", "pytest", "-p", "conftest", "-p", "no:cacheprovider", *ISOLATED(tmp_path),
                           *args], cwd=tmp_path, env=e, capture_output=True, text=True, timeout=300)


def test_the_guard_names_escapes_and_no_test_can_silence_it(tmp_path):
    out = _nested(tmp_path, "test_writes_past_the_sandbox", "test_overwrites_keeping_the_old_mtime",
                  "test_tries_to_silence_the_guard", "test_a_skipped_e2e_item")
    assert out.returncode == 1, out.stdout[-3000:]
    assert "3 passed, 1 skipped" in out.stdout and "shared data written" in out.stdout
    assert str(tmp_path / "real" / "cache" / "escaped.txt") in out.stdout
    assert str(tmp_path / "real" / "cache" / "a.txt") in out.stdout  # an mtime-preserving overwrite
    assert not list((tmp_path / "sessions").glob("gs-test-*"))  # the session removed itself


def test_the_nested_run_reads_no_settings_of_the_checkout_around_it():
    """With its folder inside this checkout (TMPDIR or CHATLMP_TEST_ROOT pointed there), the nested pytest found the
    checkout's pyproject.toml, took its addopts (-m 'not e2e') and deselected the e2e item the guard test needs
    skipped: a false failure. The nested runs name their own root and no ini file."""
    import shutil

    (REPO / ".test-sandbox").mkdir(exist_ok=True)
    inside = Path(tempfile.mkdtemp(prefix="nested-", dir=REPO / ".test-sandbox"))
    try:
        out = _nested(inside, "test_a_skipped_e2e_item")
        assert "1 skipped" in out.stdout and "deselected" not in out.stdout, out.stdout[-3000:]
    finally:
        shutil.rmtree(inside, ignore_errors=True)


def test_the_guard_is_switched_off_only_at_the_start(tmp_path):
    out = _nested(tmp_path, "test_writes_past_the_sandbox", CHATLMP_LEAK_GUARD="0")
    assert out.returncode == 0 and "shared data written" not in out.stdout, out.stdout[-3000:]


def test_the_guard_sees_a_removal_behind_a_link(tmp_path):
    out = _nested(tmp_path, "test_removes_a_file_behind_a_link")
    assert not (tmp_path / "real" / "data" / "f.txt").exists()
    assert out.returncode == 1 and "shared data written" in out.stdout, out.stdout[-3000:]


# ---- a plug-in package's own suite -----------------------------------------------------------------------------------
EXTERNAL = '''
import os
from pathlib import Path

import pytest

REAL = Path(os.environ["LEAK_TEST_REAL"])


def test_the_sandbox_is_this_sessions(env):
    from chatlmp import config
    from chatlmp.testing import sandbox

    sb = sandbox.current()
    assert config.DATA == sb.data == Path(env["CHATLMP_DATA"]) and sb.real_data == REAL
    assert sb.session.parent == Path(os.environ["CHATLMP_TEST_ROOT"])
    assert (config.DATA / "cases" / "c.txt").read_text() == "case"  # the overlay holds the real data's files
    (config.DATA / "cases" / "c.txt").write_text("the session's own")  # a clone: the real file is untouched


@pytest.mark.cases("no-such-case")
def test_a_case_that_is_not_registered_skips():
    raise AssertionError("ran")


@pytest.mark.plugins("no-such-plugin")
def test_a_plugin_that_is_not_loaded_skips():
    raise AssertionError("ran")


def test_writes_past_the_sandbox():
    (REAL / "escaped.txt").write_text("x")
'''


def test_a_plugin_package_suite_gets_the_sandbox_and_the_leak_guard(tmp_path):
    """A separate test package (outside this repository's tests, its own conftest) loads `chatlmp.testing` and gets
    the same overlay, markers, fixtures and leak guard."""
    pkg, real = tmp_path / "pkg", tmp_path / "real"
    (real / "cases").mkdir(parents=True)
    (real / "cases" / "c.txt").write_text("case")
    pkg.mkdir()
    (pkg / "conftest.py").write_text('pytest_plugins = ("chatlmp.testing.pytest_plugin",)\n')
    (pkg / "test_ext.py").write_text(EXTERNAL)
    e = _sessions_env(tmp_path, real, drop=("PYTHONPATH",))
    out = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *ISOLATED(pkg), "-rs", str(pkg)],
                         cwd=pkg, env=e, capture_output=True, text=True, timeout=300)
    assert out.returncode == 1, out.stdout[-3000:]
    assert "2 passed, 2 skipped" in out.stdout and "shared data written" in out.stdout, out.stdout[-3000:]
    assert "no-such-case not available: not registered" in out.stdout
    assert "needs the no-such-plugin plug-in" in out.stdout
    assert str(real / "escaped.txt") in out.stdout and str(real / "cases" / "c.txt") not in out.stdout
    assert (real / "cases" / "c.txt").read_text() == "case"
    assert not list((tmp_path / "sessions").glob(f"{S.PREFIX}*"))  # the session removed itself


def test_the_sandbox_refuses_to_start_after_the_app_bound_its_paths(tmp_path):
    e = dict(os.environ, CHATLMP_TEST_ROOT=str(tmp_path))
    code = "import chatlmp.config\nfrom chatlmp.testing import sandbox\nsandbox.start()"
    out = subprocess.run([sys.executable, "-c", code], env=e, capture_output=True, text=True, timeout=120)
    assert out.returncode != 0 and "imported before the sandbox started" in out.stderr
    assert not list(tmp_path.iterdir())
