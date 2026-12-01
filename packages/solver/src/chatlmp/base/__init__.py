"""The leaf modules every layer shares: typed errors (`errors`), canonical JSON and the fingerprints (`hashing`),
result frames (`frame`), element identity (`identity`), the artefact store (`store`) and the test-only stop points in
its write paths (`testhooks`).

They sit in the solver because solver modules use them (an edit naming no element raises `AgentError`, a session
names its rows with `Ids`, an upload writes its report with `store.atomic_write`). The agent layer imports them under
their earlier names, `chatlmp.agent.<name>`, which are the same module objects."""
