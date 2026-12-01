"""Test support for the core and for plug-in packages (docs/testing.md, "Plug-in packages' tests").

- `chatlmp.testing.sandbox`: the per-session data overlay and the leak guard; a plug-in extends the overlay with a
  `SandboxExtension` in the `chatlmp.sandbox` entry-point group.
- `chatlmp.testing.pytest_plugin`: loads both into pytest, with the `cases` and `plugins` markers and the shared
  fixtures (`env`, `texas`, `ieee118`, `ieee300`). A plug-in package's top-level `conftest.py`:

      pytest_plugins = ("chatlmp.testing.pytest_plugin",)

- `chatlmp.testing.names`: the earlier product name's check, run by each repository over its own files.

Importing this package binds no path (nothing here imports `chatlmp.config`), so a conftest can import it first.
"""
from .sandbox import SandboxExtension, SandboxError

__all__ = ["SandboxExtension", "SandboxError"]
