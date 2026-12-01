"""Results as JSON-ready payloads: what the API returns and what the agent commands build their frames from, so the
UI, the API, the CLI and the MCP tools show the same numbers.

- `results`: the network, a solve and an OPF (`api/serialize.py` re-exports them beside its `FastJSON`);
- `screening`: the N-1 ranking and the PTDF transfer view (the Contingency and Transfer tools' routes call them);
- `transfer`: transfer capability with contingencies (FCITC) and the hosting screen (`tools/transfer.py`'s routes);
- `values`: values as the command line and the shorthands write them (`bus:5001`, `area:5>area:8`, JSON).
"""
