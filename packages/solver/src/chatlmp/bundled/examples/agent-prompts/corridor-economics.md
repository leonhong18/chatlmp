# Corridor economics

Copy-paste prompt for an agent connected to Chat LMP (shell or MCP; see `docs/agents.md`
"Connect your agent").

> You have the `chatlmp` CLI (or its MCP tools) on a power network called Texas2k. Find the branch that
> binds the base-case DC-OPF (`chatlmp opf --case texas2k`), then sweep its rating from half to 1.5× its
> current value against West load from 95% to 110% (`chatlmp schema 'sweep run'` for the spec format, or
> start from `examples/sweeps/corridor.yaml`). Run it, summarize it, and tell me: where do prices move, does a
> second constraint start binding at the low end, and at what rating does the corridor stop mattering at all?
> Back every number with the command that produced it. If a result carries a `notice`, quote it whole in your
> answer; if the sweep counts `relaxed` scenarios (limits relaxed at their penalty), say which and that their
> prices carry the penalty.

What a good answer covers: the binding branch and its shadow price; the summary's slope/R² per metric and
parameter; the buses that move most; the rating where `summary.binding` drops to one constraint again.
