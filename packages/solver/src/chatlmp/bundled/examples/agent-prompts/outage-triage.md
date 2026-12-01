# Outage triage

Copy-paste prompt for an agent connected to Chat LMP (shell or MCP; see `docs/agents.md`
"Connect your agent").

> Run full AC N-1 on the Texas2k case (`chatlmp n1 --case texas2k --detach`, then `chatlmp jobs wait` and
> `chatlmp jobs results`). From the worst outages, pick the single most damaging one, open it as an edit
> (`branch_status branch=<id> on=false`), and run AC on the resulting network to show me the actual voltage and
> loading picture. Then tell me: is this outage a thermal problem, a voltage problem, or both, and which single
> other action (a rating increase, a load shed, a generator redispatch) would fix it, checked by actually
> trying that edit too. If a result carries a `notice`, quote it whole in your answer.

What a good answer covers: the worst outage's id and what it violates; the AC state with it applied (max
loading, any bus below the convergence floor); one concrete follow-up edit, re-solved, showing the violation is
gone or reduced.
