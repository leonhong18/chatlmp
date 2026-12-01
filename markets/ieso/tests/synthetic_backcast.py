"""A synthetic IESO world for the back-cast: invented prices with a known answer, written in IESO's exact file formats.

Three operating days, 21 pricing locations and two binding constraints. The reference price, the marginal loss factors,
the shift factors and the shadow prices are known, so E0 and E1 can be scored against the truth. The clip rule makes
the published components: one hour above the cap and one below the floor. Nothing here comes from a real file. Unlike
`synthetic.py` these files are generated at test time, never committed.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import synthetic as S

from chatlmp_ieso.rules.clipping import clip

REFERENCE = S.REFERENCE
LOCATIONS = (REFERENCE, *(f"N{i:02d}-LT.AG_T1" for i in range(20)))
INTERTIES = ("XA.ALPHAPORT_XASI:LMP", "XB.BRAVOPORT_XBSI:LMP", "XB.CHARLIEPORT_XBSI:LMP")
CONSTRAINTS = (" BASE CASE                      0 FX.ALPHA.T1N", " FIXTURE_CONT_A                 3 FX.BRAVO-CHARLIE.L1")
KEYS = tuple(" ".join(c.split()) for c in CONSTRAINTS)
DAYS = (date(2026, 11, 6), date(2026, 11, 7), date(2026, 11, 8))
FLOOR, CAP = -100.0, 2000.0
ABOVE_CAP = (DAYS[0], 18)  # hour-ending of an hour above the cap
BELOW_FLOOR = (DAYS[1], 4)


def _rounded(x: float) -> str:
    return f"{round(x, 2):.2f}"


@dataclass
class World:
    seed: int = 5
    sf: dict[str, tuple[float, float]] = field(default_factory=dict)
    mlf: dict[str, float] = field(default_factory=dict)
    mu: dict[tuple[date, int, int], float] = field(default_factory=dict)
    pref: dict[tuple[date, int], float] = field(default_factory=dict)
    loss_swing: float = 0.0  # how far a location's loss factor moves with the hour (0: constant, as the truth of E1's fit)

    def __post_init__(self):
        rnd = random.Random(self.seed)
        for loc in LOCATIONS:
            ref = loc == REFERENCE
            self.mlf[loc] = 0.0 if ref else round(rnd.uniform(-0.2, 0.3), 4)  # invented, round bounds
            self.sf[loc] = (0.0, 0.0) if ref else (round(rnd.uniform(-0.6, 0.6), 4), round(rnd.uniform(-0.6, 0.6), 4))
        for day in DAYS:
            for he in range(1, 25):
                self.pref[day, he] = round(30.0 + 25.0 * rnd.random() + 6.0 * he / 24.0, 2)
                self.mu[day, he, 0] = round(rnd.uniform(5.0, 80.0), 2) if rnd.random() < 0.7 else 0.0
                self.mu[day, he, 1] = round(rnd.uniform(5.0, 60.0), 2) if rnd.random() < 0.55 else 0.0
        self.pref[ABOVE_CAP] = 2100.0
        self.pref[BELOW_FLOOR] = -130.0

    def binding(self, day: date, he: int) -> int:
        return sum(self.mu[day, he, k] > 0 for k in (0, 1))

    def components(self, day: date, he: int, loc: str, step: float = 0.0) -> tuple[float, float, float, float]:
        """(LMP, PRef, loss, congestion) as published: the clip and re-split applied. `step` is a real-time drift."""
        p = self.pref[day, he] + step
        mlf = self.mlf[loc] * (1 + self.loss_swing * ((he % 5) - 2) / 2)
        loss = mlf * p
        cong = -sum(self.sf[loc][k] * self.mu[day, he, k] for k in (0, 1))
        c = clip(p, loss, cong, mlf, FLOOR, CAP)
        return c.lmp, c.pref, c.loss, c.congestion


def da_energy(w: World, day: date, created: str) -> str:
    lines = [S.title(created, day), "Delivery Hour,Pricing Location,LMP,Energy Loss Price,Energy Congestion Price"]
    for loc in LOCATIONS:
        for he in range(1, 25):
            lmp, _p, loss, cong = w.components(day, he, loc)
            lines.append(f"{he},{loc},{_rounded(lmp)},{_rounded(loss)},{_rounded(cong)}")
    return S._csv(lines)


def rt_energy(w: World, day: date, he: int, created: str) -> str:
    lines = [S.title(created, day), "Delivery Hour,Interval,Pricing Location,LMP,Energy Loss Price,Energy Congestion Price"]
    for loc in LOCATIONS:
        for k in range(1, 13):
            lmp, _p, loss, cong = w.components(day, he, loc, step=k * 0.03)
            lines.append(f"{he},{k},{loc},{_rounded(lmp)},{_rounded(loss)},{_rounded(cong)}")
    return S._csv(lines)


def da_intertie(w: World, day: date, created: str) -> str:
    body = [f"<DeliveryDate>{day.isoformat()}</DeliveryDate>"]
    names = ("Intertie LMP", "Energy Loss Price", "Energy Congestion Price", "External Congestion Price",
             "Net Interchange Scheduling Limit (NISL) Price")
    for i, loc in enumerate(INTERTIES):
        body += ["<IntertieLMPrice>", f"<IntertiePLName>{loc}</IntertiePLName>"]
        for comp in names:
            body += ["<Components>", f"<LMPComponent>{comp}</LMPComponent>"]
            for he in range(1, 25):
                _l, p, loss, cong = w.components(day, he, LOCATIONS[i + 1])
                ext, nisl = 4.0 if (i == 1 and he == 10) else 0.0, 6.0 if he == 9 else 0.0  # never in the clipped hour
                v = {names[0]: p + loss + cong + ext + nisl, names[1]: loss, names[2]: cong, names[3]: ext, names[4]: nisl}
                body += ["<HourlyLMP>", f"<DeliveryHour>{he}</DeliveryHour>", f"<LMP>{_rounded(v[comp])}</LMP>",
                         "</HourlyLMP>"]
            body.append("</Components>")
        body.append("</IntertieLMPrice>")
    return S.xml("DAHourlyIntertieLMP", "Day-Ahead Hourly Intertie Energy LMP Report", created, body)


def da_shadow(w: World, day: date, created: str) -> str:
    body = [f"<DELIVERYDATE>{day.isoformat()}</DELIVERYDATE>"]
    for k, c in enumerate(CONSTRAINTS):
        body += ["<HourlyPrice>", "<RunNo>1</RunNo>", f"<ConstraintName>{c}</ConstraintName>", "<ShadowPrices>"]
        for he in range(1, 25):
            body += [f"<Hour>{he}</Hour>", f"<ShadowPrice>{-w.mu[day, he, k]:g}</ShadowPrice>"]
        body += ["</ShadowPrices>", "</HourlyPrice>"]
    return S.xml("DAConstrShadowPrices", "Day-Ahead Constraint Shadow Prices Report", created, body)


def rt_shadow(w: World, day: date, he: int, created: str) -> str:
    body = [f"<DELIVERYDATE>{day.isoformat()}</DELIVERYDATE>"]
    for k, c in enumerate(CONSTRAINTS):
        body += ["<HourlyPrice>", f"<ConstraintName>{c}</ConstraintName>", f"<DeliveryHour>{he}</DeliveryHour>",
                 "<IntervalShadowPrices>"]
        for i in range(1, 13):
            body += [f"<Interval>{i}</Interval>", f"<ShadowPrice>{-w.mu[day, he, k]:g}</ShadowPrice>"]
        body += ["</IntervalShadowPrices>", "</HourlyPrice>"]
    return S.xml("RealtimeConstrShadowPrices", "Real-Time Constraints Shadow Prices Report", created, body)


def write(root: Path, w: World | None = None, *, shadow: bool = True) -> World:
    """Write the world's IESO-format files under `root`. `shadow=False`: the shadow prices have not been published."""
    w = w or World()
    root.mkdir(parents=True, exist_ok=True)
    S.mark(root)

    def put(name: str, text: str):
        (root / name).write_bytes(text.encode("utf-8"))

    for day in DAYS:
        stamp = f"{day:%Y%m%d}"
        put(f"PUB_DAHourlyEnergyLMP_{stamp}_v1.csv", da_energy(w, day, f"{day:%Y/%m/%d} 13:30:00"))
        put(f"PUB_DAHourlyIntertieLMP_{stamp}.xml", da_intertie(w, day, f"{day}T13:31:00"))
        put(f"PUB_DATotals_{stamp}.xml", S.da_totals(day, f"{day}T13:32:00"))
        if shadow:
            put(f"PUB_DAConstrShadowPrices_{stamp}_v1.xml", da_shadow(w, day, f"{day}T08:00:00"))
        for he in range(1, 25):
            put(f"PUB_RealtimeEnergyLMP_{stamp}{he:02d}_v12.csv", rt_energy(w, day, he, f"{day:%Y/%m/%d} 12:00:00"))
            if shadow:
                put(f"PUB_RealtimeConstrShadowPrices_{stamp}_v{he}.xml", rt_shadow(w, day, he, f"{day}T12:00:00"))
    return w
