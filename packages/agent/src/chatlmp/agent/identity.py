"""`chatlmp.base.identity` under its agent-layer name: this module is that one (`sys.modules`), so private names,
monkeypatch targets and `isinstance` checks behave as they did before it moved to the solver. Metric selectors, which
need the agent's targets, are `chatlmp.agent.selectors`."""
import sys

from ..base import identity as _impl

sys.modules[__name__] = _impl
