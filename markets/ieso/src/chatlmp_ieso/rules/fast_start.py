"""Fast-start or extended pricing (feature F7): IESO has none.

Source: MR Ch.7 App. 7.5 s.9.3.1 (the DAM and PD pricing runs fix commitments and price as an LP) and App. 7.6
(real time has no commitment variables); make-whole and generator offer guarantee payments cover the gap (MR Ch.9
s.3.3-3.5). No fast-start rule was found in the Market Rules read (medium-high confidence).

Nothing to apply: no IESO run lists a fast-start transform. A market package that needs one adds it to
`Run.transforms`.
"""
from __future__ import annotations

APPLIES = False
