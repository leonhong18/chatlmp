"""`chatlmp.base.testhooks` under its agent-layer name: this module is that one (`sys.modules`), so its state (the
hits counted so far) is shared with the store's write paths, as before it moved to the solver."""
import sys

from ..base import testhooks as _impl

sys.modules[__name__] = _impl
