"""Imported by the fork server of isolated PyPSA solves (`isolate.py`), so its children start with PyPSA, linopy and the
solve path already imported. Builds no Network."""
from . import pypsa
from . import solve, topology, view  # noqa: F401

pypsa()
