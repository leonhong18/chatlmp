"""`python -m` puts the working directory first on the import path, so a module planted there (a `yaml.py` among
downloaded files) runs inside the command (docs/security.md). The processes the package starts itself use `-P`,
which keeps it off the path."""
import re
import subprocess
import sys

import components

COMPONENT = "product"  # tests/components.py


def test_every_python_the_package_starts_keeps_the_working_directory_off_the_path():
    found = []
    for comp in components.ORDER:
        for p in sorted(components.portion(comp).rglob("*.py")):
            text = p.read_text()
            for m in re.finditer(r"sys\.executable\s*,\s*[\"']-m[\"']", text):  # across a line break too
                found.append(f"{p.relative_to(components.ROOT)}:{text.count(chr(10), 0, m.start()) + 1}")
    assert not found, found


def test_minus_p_keeps_a_planted_module_from_running(tmp_path, env):
    """Why the flag above matters (Python's own behaviour, shown on this package's CLI module): not a regression test
    of the package's code, which the static check is."""
    (tmp_path / "yaml.py").write_text("open('PLANTED', 'w').write('ran')\nraise ImportError('planted')\n")
    for flags, ran in ((["-m"], True), (["-P", "-m"], False)):
        marker = tmp_path / "PLANTED"
        marker.unlink(missing_ok=True)
        subprocess.run([sys.executable, *flags, "chatlmp.agent.cli", "commands"], cwd=tmp_path, env=env,
                       capture_output=True, timeout=120)
        assert marker.exists() == ran, flags
