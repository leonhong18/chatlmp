# Skill recipe: IESO on Chat LMP

A recipe for the Chat LMP skill. The skill lives in the core (`skills/chatlmp/SKILL.md`), which this package does not
edit, so the recipe is kept here to be folded into that skill.

**When to use.** The user asks about Ontario prices, IESO, the Ontario Zonal Price, OEMP, Global Adjustment, intertie
prices or the Ontario back-cast.

**What to do first.** Run `chatlmp markets list --market ieso` and read `has` to see which data is loaded, then
`python -m chatlmp_ieso.guide` for the full statements. Every statement in the guide is also in the `--help` of the `ieso.*`
ops it touches, and in the `market_notes` of the `markets.*` results.

**Steps.**
1. Choose the op: `chatlmp markets decompose --market ieso` for the component identity,
   `chatlmp markets constraints --market ieso` for binding constraints, `chatlmp ieso interties --zone PQBE` for intertie
   prices, `chatlmp ieso oemp` for the load price.
2. If it refuses (exit 4), repeat the reason and its fix to the user. Never invent a price.
3. For a back-cast use `chatlmp markets backcast --market ieso --rung E0` or `--rung E1`, followed with `chatlmp jobs
   wait <job>` and `chatlmp jobs results <job>` when detached. `--rung E2` is a fundamental model of the reference price,
   needing `$CHATLMP_IESO_FUNDAMENTAL`: say it is inferred and never a re-clear, and read `scores`, not `ok`.
4. Quote the attribution notice (`attribution` in `ieso.*` results) with anything reproduced from IESO data.

**Never.** Ask for the real network model or CEII. Replay the day-ahead market: offers are never public. Show the Global
Adjustment as part of the market price. Compare an IESO price with a lossless price without removing the loss component.
Attribute a masked offer to a unit or a location. Present invented test data (a result led by `synthetic`, or with
`provenance.synthetic` true) as IESO's numbers.
