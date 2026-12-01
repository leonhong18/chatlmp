"""`chatlmp.base.store` under its agent-layer name: this module is that one (`sys.modules`), so private names,
monkeypatch targets and its locks behave as they did before it moved to the solver."""
import sys

from ..base import store as _impl

sys.modules[__name__] = _impl
