# Recipe: Chat LMP on NYISO (for an agent skill)

A recipe to copy into an agent skill's recipes (the core's own skill is `skills/chatlmp/SKILL.md`). It repeats nothing the
tool prints: read `chatlmp nyiso proxy --help`.

**When to use it.** The question is about NYISO prices, proxy buses, CTS, constraints, reserves or the back-cast ladder.

**First contact.**

```sh
chatlmp markets list --market nyiso     # areas, components and which data this machine has
chatlmp markets guide --market nyiso    # what every market shares, and NYISO's signs, reference, time base, lag and terms
chatlmp nyiso proxy --help              # what NYISO adds (posted signs, zones, irregular intervals, RTC, files, terms)
chatlmp nyiso import --help             # filing the NYISO files the user downloaded (this package fetches nothing)
```

**Recipes.**

1. **Why was a location expensive?** `chatlmp markets decompose --market nyiso --day <day> --location <text>` gives
   energy, loss and congestion in canonical signs; NYISO posts congestion as -γC and shadow prices as -μ.
2. **What bound, and at what price?** `chatlmp markets constraints --market nyiso --day <day>`, flagging penalty-priced
   rows; `chatlmp markets sf --market nyiso --day <day> --constraint <text>` for shift factors at the point. That op is per
   day: for one hour, solve congestion = -Σ SF·μ from `markets decompose --interval <end UTC>` and `markets sf`, and say
   the μ is derived.
3. **A proxy bus or the interchange with a neighbour.** `chatlmp nyiso proxy --process rt --area PJM --start <day>`:
   components, the external zone that copies the bus, and scheduled-interface flow against limit.
4. **Would CTS have scheduled?** `chatlmp nyiso cts --bid 5 --external-price 38.5 --area PJM --start <day>`, naming your
   external-price assumption. For a status only: `chatlmp nyiso cts`.
5. **How exact is the model?** `chatlmp markets backcast --market nyiso --rung E0`, then `E1`, then `E2`.

**Refusals.** `unavailable` means no file is filed; the message says which file and how to get it (the user downloads it
from NYISO's public site, then `chatlmp nyiso import --files <folder>`). Never request or fetch CEII (Gold Book Table VI-1, the TCC model, power-flow cases), and never attribute a masked offer to a unit. Asked who
set a price, say no op names a marginal unit, and answer with the price, its components and the binding constraints.
A result led by a `synthetic` field read invented data: never present those numbers as NYISO's.
