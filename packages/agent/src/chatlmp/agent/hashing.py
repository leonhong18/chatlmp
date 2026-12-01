"""`chatlmp.base.hashing` under its agent-layer name: this module is that one (`sys.modules`), so private names,
monkeypatch targets and cached functions behave as they did before it moved to the solver."""
import sys

from ..base import hashing as _impl

sys.modules[__name__] = _impl
