"""`chatlmp.base.errors` under its agent-layer name: this module is that one (`sys.modules`), so private names,
monkeypatch targets and `isinstance` checks behave as they did before it moved to the solver."""
import sys

from ..base import errors as _impl

sys.modules[__name__] = _impl
