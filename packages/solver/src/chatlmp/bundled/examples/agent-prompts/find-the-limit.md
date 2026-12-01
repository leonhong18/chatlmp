# Find the limit

Copy-paste prompt for an agent connected to Chat LMP (shell or MCP; see `docs/agents.md`
"Connect your agent").

> On the Texas2k case, I want to know exactly how much power can move from area 7 (Coast) to area 8 (South)
> before some branch is overloaded, both on DC and on AC. Use `chatlmp tune run` with a `root` objective
> (see `examples/tune/first-overload.yaml` for the shape) to find the transfer in MW that first pushes some
> branch's loading to 100%, once with `command: dc` and once with `command: ac`. Tell me the MW for each, which
> branch binds, and how far apart the DC and AC answers are and why. If a result carries a `notice`, quote it
> whole in your answer.

What a good answer covers: the two MW figures and the limiting branch; a sanity check against
`chatlmp ptdf --case texas2k --source area:7 --sink area:8` (DC is linear, so this should land close to the
DC tune result); the reason DC and AC differ (reactive limits, losses) if they do.
