"""Values as the command line and the shorthands write them: a bus group `kind:id` (`bus:5001`, `area:5`,
`buses:1,2,3`, `system:all`), else JSON, else the text itself. A transfer direction's string form
(`area:5>area:8`, `present.transfer.Direction`) and the agent's shorthand edits (`agent/target.py`) read them alike."""
from __future__ import annotations

import json
import re
from typing import Any

GROUP = re.compile(r"^(bus|area|zone|buses|system):(.+)$")


def value(v: str) -> Any:
    m = GROUP.match(v)
    if m:
        ident: Any = m.group(2)
        if m.group(1) == "buses":
            ident = [int(x) for x in ident.split(",")]
        elif ident.lstrip("-").isdigit():
            ident = int(ident)
        return {"kind": m.group(1), "id": ident}
    try:
        return json.loads(v)
    except json.JSONDecodeError:
        return v
