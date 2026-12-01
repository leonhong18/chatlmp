"""`chatlmp.bundled` (the solver's packaged data and its `examples/` resolver) under its agent-layer name: this module
is that one (`sys.modules`), as before the data moved to the solver."""
import sys

from .. import bundled as _impl

sys.modules[__name__] = _impl
