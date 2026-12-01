"""The API's JSON response (`FastJSON`: orjson, NumPy arrays as lists) and the payloads it returns.

The payload builders are the solver's (`chatlmp.present.results`), shared with the agent commands so the UI and an
agent read the same numbers; they are imported here under the names the routes, the tools and plug-ins use."""
from __future__ import annotations

import orjson
from fastapi.responses import Response

from ..present.results import (  # noqa: F401  (re-exported: api.serialize is where routes and plug-ins import them)
    CORE_KEYS,
    add_elements,
    arr,
    imported_network,
    network_payload,
    opf_payload,
    plugin_payload,
    result_payload,
    state_payload,
)


class FastJSON(Response):
    media_type = "application/json"

    def render(self, content) -> bytes:
        return orjson.dumps(content, option=orjson.OPT_SERIALIZE_NUMPY | orjson.OPT_NON_STR_KEYS)
