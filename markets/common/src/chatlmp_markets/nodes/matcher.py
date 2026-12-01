"""The pricing-node matcher: which physical site a market's station is.

It places any market's stations by name matching, research-located sites and the station graph. A **target** is a
market station (an ERCOT settlement-point code, a PJM bus-model substation, an SPP EMS station),
known by its code-side names, kV levels and a zone label. A **site** is a candidate physical yard (an OpenStreetMap
substation), known by its site-side names and kV tags. **Anchors** are what public records say about a target's
place: the site a decoder or a research reading names (`site`), a position such as an EIA-860 plant (`position`), or an area such
as a county point or published coordinates with a stated radius (`locality`).

**Evidence classes** of a candidate site (`classes`):
- `name`: a code-side name matches a site-side name (`Lexicon.tier`: exact, prefix, abbreviation), or is similar;
- `anchor`: an independent anchor names the site (a decoder's site id, say);
- `adjacency`: a published neighbour (`graph.StationGraph`) is placed and a circuit at the element's kV runs one
  site-hop from its site to this one (`graph.SiteGraph.reach`);
- `locality`: the site is within the anchor's radius of a `locality` anchor;
- `position`: the site is within POSITION_KM of a `position` anchor (it informs p, never corroborates alone).

**Scoring.** A conditional logit over the target's candidate sites plus "none of these" (`fit`, with the features as
parameters), trained on the targets already placed with their own placement hidden, four ways (as
is, names suppressed, true site removed, both). `p` is the probability the site is the target.

**The auto-accept rule** (its gate compares counts, and a near miss is wrong: "What precision means" below): a site
is placed only when
(a) p ≥ ACCEPT (0.97); (b) its grade is high by `grade` (the grade the curation queue shows; registry adjacency may
resolve a same-name rival); (c) two independent classes agree: a name or an anchor, plus adjacency or locality;
(d) no voltage contradiction and zone-consistent; and (e) the last blind holdout (`holdout`) measures precision ≥ 99%
at ACCEPT on at least MIN_SAMPLE accepts (`gate`). When the gate is not open, nothing is placed: every site stays a
suggestion for the curation queue.

**What precision means.** An accept is right when it is the reference's own site: the same site id when the reference
names one; only when it names none (a curated point on the map) is a pick within `MatchConfig.right_km` of the
reference's position right. A different site within `right_km` of a reference that names its site is a near miss,
counted wrong and reported apart (`near`).

**Masked offer codes never feed the matcher** (docs/interfaces.md, "Masked-supply back-cast"): a target whose
origin is `masked_offer` (or any label naming masked data), or whose id or name matches a masked pattern the market
declares, is refused (`MaskedCodeError`); no name of a masked source joins a target; no anchor drawn from a masked
source, or keyed by a masked code, is evidence; and the curated, anchor and research steps are guarded as the pass is.
"""
from __future__ import annotations

import difflib
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Literal

import numpy as np
from scipy.optimize import minimize
from scipy.spatial import cKDTree

from .graph import SiteGraph, StationGraph
from .lexicon import TIER_NAMES, Lexicon, kv_match

KM = 111.0
ACCEPT = 0.97  # the auto-accept rule's p threshold
PRECISION = 0.99  # its floor on the blind holdout precision at ACCEPT
MIN_SAMPLE = 50  # fewer accepts than this measure nothing ("unmeasured", neither passed nor failed)
HELD = 1.01  # the threshold when the gate is not open: above any p
THRESHOLDS = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.97, 0.98, 0.99)
METHODS = ("match-graph", "match-fusion")  # adjacency corroborates the site; else the locality does
MASKED_ORIGINS = ("masked_offer",)
OWNER_CURATED = "owner-curated"  # the review of the curation owner's rows (`curation.effective`): the reference
FEATURES = ["name_exact", "name_prefix", "name_abbrev", "name_primary", "name_sources", "name_rival", "name_sim",
            "anchor_id", "graph_1hop", "graph_2hop", "graph_miss", "has_anchor_nb", "nb_far",
            "has_locality", "locality_far", "has_position", "position_far",
            "volt_match", "volt_mismatch", "zone_share", "occupied"]
F = {f: i for i, f in enumerate(FEATURES)}
# L-BFGS-B as SciPy sets it by default, pinned so a fit does not move with a SciPy release (the core's FIT_OPTIONS)
FIT_OPTIONS = {"maxcor": 10, "ftol": 2.220446049250313e-09, "gtol": 1e-05, "maxiter": 15000, "maxfun": 15000}
L2 = 0.5
TIER_SCORE = {3: 1.0, 2: 0.8, 1: 0.55}
VOLT_SCORE = {"match": 1.0, "partial": 0.7, "unknown": 0.6, "mismatch": 0.0}


class MaskedCodeError(ValueError):
    """A masked offer code reached the matcher: its identity is never inferred."""


# ---- records ------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Target:
    """A market station to place. `names`: normalised code-side name → source; `kvs`: its levels; `zone`: the label
    zone consistency compares (a load zone, an area); `origin`: what published the id (`masked_offer` is refused)."""

    id: str
    names: Mapping[str, str] = field(default_factory=dict)
    kvs: frozenset = frozenset()
    zone: str | None = None
    owner: str | None = None
    origin: str = "published"


@dataclass(frozen=True)
class Site:
    """A candidate physical yard. `names`: normalised site-side name → source (`osm`, `hifld`, `form1`, ...);
    `graph_key`: its key in the `SiteGraph`, if it is on it."""

    id: object
    lon: float
    lat: float
    kvs: tuple = ()
    names: Mapping[str, str] = field(default_factory=dict)
    name: str = ""
    in_footprint: bool = True
    graph_key: str | None = None


@dataclass(frozen=True)
class Anchor:
    """What a public record says about where a target is. `kind`: `site` (it names a site), `position` (a point,
    such as an EIA-860 plant), `locality` (an area: within `radius_km` of the point). `independent` is False for a
    record that copies an earlier match (it is then no evidence and no veto: it places nothing, adds no class or
    feature, and is no reference). `row` ties anchors from one record; two anchors are one record when their rows
    match, or, when either has no `row`, when they share `source` and `detail`: give `row` to tell records apart.

    `basis` names the targets whose positions the anchor was built from (a locality centred on the references whose
    loss and congestion series are closest, say). Wherever those targets are hidden (`Matcher.state(hide)`, so every
    fold of the blind holdout), the anchor is hidden with them: a held-out target is never located from a hidden
    fold-mate's true position. Empty (the default) for a record that rests on no target's position."""

    target: str
    kind: Literal["site", "position", "locality"]
    lon: float | None = None
    lat: float | None = None
    site: object | None = None
    confidence: str = "high"
    source: str = ""
    detail: str = ""
    radius_km: float | None = None
    independent: bool = True
    row: str | None = None
    basis: tuple = ()

    def __post_init__(self):
        b = self.basis
        object.__setattr__(self, "basis", (b,) if isinstance(b, str) else tuple(str(t) for t in (b or ())))


@dataclass(frozen=True)
class Placement:
    """Where a target is placed and how: `method` (`curated`, an anchor step's, a matcher pass's), `review` (`auto`,
    or the curation provenance)."""

    target: str
    site: object | None
    lon: float
    lat: float
    method: str
    confidence: str = "high"
    evidence: str = ""
    review: str = "auto"
    site_name: str = ""


@dataclass(frozen=True)
class MatchConfig:
    """The matcher's constants. The defaults are a starting point; a market overrides what its network needs."""

    accept: float = ACCEPT
    precision: float = PRECISION
    min_sample: int = MIN_SAMPLE
    ref_lat: float | None = None  # the latitude of the equirectangular projection (default: the sites' median)
    site_km: float = 2.0  # a rival is another site farther than this
    right_km: float = 1.5  # a pick this close is right when the truth names no site id; else a near miss
    pool_km: float = 40.0
    pool_n: int = 25
    zone_k: int = 12
    zone_ok: float = 0.25
    reach_km: tuple = ((300.0, 150.0), (0.0, 60.0))  # (from kV, reach of one line from a placed neighbour)
    locality_ok_km: float = 20.0
    position_km: float = 5.0
    position_scale_km: float = 15.0
    locality_scale_km: float = 50.0
    kv_rel: float = 0.06
    primary_sources: tuple = ("osm",)  # site-side sources a high grade needs (the site names itself)
    ungraded_sources: tuple = ()  # code-side sources the grade does not see (names from a project list, say)
    blind_sources: tuple = ("decoder", "research")  # code-side sources hidden in the blind holdout
    rounds: int = 4
    # regexes of a market's masked offer codes. No default a market can forget: None (undeclared) refuses a Matcher;
    # () declares a market that publishes no masked codes
    masked_patterns: tuple | None = None

    def reach(self, kvs: Iterable[float]) -> float:
        top = max(kvs, default=0.0)
        for kv, r in self.reach_km:
            if top >= kv:
                return r
        return self.reach_km[-1][1]


def masked_label(label: object) -> bool:
    """Whether an origin or source label names masked data, in any spelling an adapter gives it (`masked_offer`,
    `masked_bid`, `Masked-Offer`, `pjm-masked-bids`): refused by default, so a new adapter's label is never let
    through for being spelt differently."""
    return "masked" in str(label or "").casefold()


def guard(targets: Iterable[Target], patterns: Sequence[str] = (), anchors: Iterable[Anchor] = (),
          ids: Iterable[str] = ()) -> None:
    """Refuse masked offer codes on every way into placement: a target of a masked origin, an id or
    code-side name that matches one of the market's masked patterns, a name from a masked source; an anchor drawn from
    a masked source or keyed by a masked code; and any other target id given (`ids`: curated rows, research targets)
    that matches a pattern. A masked label is any that names masked data (`masked_label`), not one exact spelling.
    Every check only refuses: nothing here reads what a masked record says."""
    rx = [re.compile(p) for p in patterns or ()]

    def coded(s) -> bool:
        return any(r.fullmatch(str(s)) for r in rx)

    for t in targets:
        if t.origin in MASKED_ORIGINS or masked_label(t.origin):
            raise MaskedCodeError(f"target {t.id!r} is a masked offer code (origin {t.origin!r}): masked codes never "
                                  "feed the matcher")
        for s in (t.id, *t.names):
            if coded(s):
                raise MaskedCodeError(f"target {t.id!r}: {s!r} matches a masked offer code pattern")
        for n, src in t.names.items():
            if masked_label(src):
                raise MaskedCodeError(f"target {t.id!r}: name {n!r} comes from a masked source ({src})")
    for a in anchors:
        if masked_label(a.source):
            raise MaskedCodeError(f"anchor of {a.target!r}: its source {a.source!r} is masked data, and a masked offer "
                                  "is never evidence of where anything is")
        if coded(a.target):
            raise MaskedCodeError(f"anchor of {a.target!r}: the target matches a masked offer code pattern")
    for i in ids:
        if coded(i):
            raise MaskedCodeError(f"target {i!r} matches a masked offer code pattern: masked codes are never placed")


# ---- geometry ---------------------------------------------------------------------------------------------------
class _Geo:
    def __init__(self, ref_lat: float):
        self.cos = math.cos(math.radians(ref_lat))

    def km(self, lon0, lat0, lon1, lat1):
        return np.hypot((np.asarray(lon1, float) - lon0) * self.cos, np.asarray(lat1, float) - lat0) * KM

    def xy(self, lon, lat):
        return np.c_[np.asarray(lon, float) * self.cos, np.asarray(lat, float)]


def _ref_lat(sites: Sequence[Site], ref: float | None) -> float:
    if ref is not None:
        return float(ref)
    return float(np.median([s.lat for s in sites])) if sites else 40.0


def _vmax(kvs: Iterable[float]) -> float:
    return max((float(v) for v in kvs), default=math.nan)


# ---- placement bookkeeping ------------------------------------------------------------------------------------
def is_barred(bars: Iterable[tuple] | None, site: object, lon: float, lat: float, geo: _Geo, bar_km: float = 0.5) -> bool:
    """A rejected (site, lon, lat): the same site (ids compared as text), or within `bar_km` of the position;
    (None, nan, nan) rejects any automatic placement."""
    for sid, blon, blat in bars or ():
        if sid is None and not np.isfinite(blon):
            return True
        if sid is not None and site is not None and _sid(sid) == _sid(site):
            return True
        if np.isfinite(blon) and float(geo.km(blon, blat, lon, lat)) <= bar_km:
            return True
    return False


def apply(placed: dict[str, Placement], rows: Mapping[str, Placement], targets: Iterable[str], *,
          barred: Mapping[str, list] | None = None, held: Iterable[str] = (), veto: Mapping[str, tuple] | None = None,
          veto_km: float = 5.0, ref_lat: float = 31.0, masked: Sequence[str] = ()) -> int:
    """Place `rows` on targets still unplaced (in `targets`, not in `placed`), except the `held` ones (a curated
    reject keeps a target unplaced), rows barred there, rows more than `veto_km` from the target's confident
    independent position (`veto`), and rows with no finite position. Returns how many were placed. A row or target
    whose id matches a `masked` pattern is refused (`guard`)."""
    geo = _Geo(ref_lat)
    held, known = set(held), set(targets)
    guard((), masked, ids=[*rows, *known])
    n = 0
    for t, r in rows.items():
        if t not in known or t in placed or t in held:
            continue
        if veto and t in veto and float(geo.km(veto[t][0], veto[t][1], r.lon, r.lat)) > veto_km:
            continue
        if barred and is_barred(barred.get(t), r.site, r.lon, r.lat, geo):
            continue
        if not (np.isfinite(r.lon) and np.isfinite(r.lat)):
            continue
        placed[t] = r
        n += 1
    return n


def veto_positions(anchors: Iterable[Anchor]) -> dict[str, tuple[float, float]]:
    """Target → (lon, lat) where an independent record is highly confident of its own position (`site` or
    `position` anchors, never a locality): an automatic match far from it is another station."""
    out = {}
    for a in anchors:
        if (a.kind in ("site", "position") and a.confidence == "high" and a.independent and a.lon is not None
                and a.lat is not None and np.isfinite(a.lon) and np.isfinite(a.lat)):
            out[a.target] = (float(a.lon), float(a.lat))
    return out


def _one_record(a: Anchor, b: Anchor) -> bool:
    """Two anchors from one record (`Anchor`): the same `row`, or, when either has none, the same source and detail."""
    if a.row is not None and b.row is not None:
        return a.row == b.row
    return (a.source, a.detail) == (b.source, b.detail)


def _sid(v: object) -> str | None:
    """A site id as text, the form every site id is compared in: an OSM id 42, a float 42.0 a table gave it, and a
    market's text id "42" are one site; "0042" is another. None (or NaN) is no site."""
    if v is None or isinstance(v, bool):
        return None if v is None else str(v)
    if isinstance(v, (int, np.integer)):
        return str(int(v))
    if isinstance(v, (float, np.floating)):
        if not math.isfinite(v):
            return None
        return str(int(v)) if float(v).is_integer() else repr(float(v))
    return str(v)


class _ByText(dict):
    """Site id → its row, keyed and looked up as text (`_sid`), so a curated or barred id read back from a CSV finds
    its site whatever type the market gave the id."""

    def __init__(self, items: Iterable[tuple[object, int]] = ()):
        super().__init__((_sid(k), v) for k, v in items)

    def __getitem__(self, k):
        return super().__getitem__(_sid(k))

    def __contains__(self, k) -> bool:
        return super().__contains__(_sid(k))

    def get(self, k, default=None):
        return super().get(_sid(k), default)


def _site_index(sites: Sequence[Site]) -> dict:
    return _ByText((s.id, j) for j, s in enumerate(sites))


def place_anchored(targets: Mapping[str, Target], sites: Sequence[Site], anchors: Iterable[Anchor],
                   placed: Mapping[str, Placement], *, max_km: float = 1.5, kv_tol: float = 0.12, check_kv: bool = True,
                   zone_k: int = 12, zone_ok: float = 0.25, confidences: tuple = ("high", "medium"),
                   method: str = "anchor", confidence: str = "medium", ref_lat: float | None = None,
                   masked: Sequence[str] = ()) -> dict[str, Placement]:
    """The anchor step (an anchor with `independent=False`, such as a row copied from the market's own table, places
    nothing): each unplaced target an independent `site` or `position` anchor locates (confidence in `confidences`)
    goes on the site the anchor names, else the nearest site within `max_km` of its position; the site must be within `max_km` of the position, carry a compatible voltage
    (its top level within `kv_tol` of the target's, when both are known; `check_kv=False` where the site's tags are
    known stale) and be zone-consistent (≥ `zone_ok` of the `zone_k` nearest placed targets in the target's zone).
    The targets and the anchors are guarded (`guard`)."""
    anchors = list(anchors)
    guard(targets.values(), masked, anchors)
    geo = _Geo(_ref_lat(sites, ref_lat))
    by_id = _site_index(sites)
    xy = geo.xy([s.lon for s in sites], [s.lat for s in sites]) if sites else np.zeros((0, 2))
    tree = cKDTree(xy) if len(xy) else None
    anchored = [p for p in placed.values() if np.isfinite(p.lon) and np.isfinite(p.lat)]
    atree = cKDTree(geo.xy([p.lon for p in anchored], [p.lat for p in anchored])) if anchored else None
    azone = np.array([targets[p.target].zone if p.target in targets else None for p in anchored], dtype=object)
    rows: dict[str, Placement] = {}
    for a in anchors:
        t = targets.get(a.target)
        if (t is None or a.target in placed or not a.independent or a.kind not in ("site", "position")
                or a.confidence not in confidences
                or a.lon is None or a.lat is None or not (np.isfinite(a.lon) and np.isfinite(a.lat))):
            continue
        j = by_id.get(a.site) if a.site is not None else None
        if j is None and tree is not None:
            d, jj = tree.query([a.lon * geo.cos, a.lat])
            j = int(jj) if d * KM <= max_km else None
        if j is None:
            continue
        s = sites[j]
        if float(geo.km(a.lon, a.lat, s.lon, s.lat)) > max_km:
            continue
        vs, vt = _vmax(s.kvs), _vmax(t.kvs)
        if check_kv and np.isfinite(vs) and np.isfinite(vt) and abs(vs - vt) > kv_tol * vt:
            continue
        if atree is not None and t.zone is not None:
            _, i = atree.query([s.lon * geo.cos, s.lat], k=min(zone_k, len(azone)))
            if np.mean(azone[np.atleast_1d(i)] == t.zone) < zone_ok:
                continue
        rows[a.target] = Placement(a.target, s.id, float(s.lon), float(s.lat), method, confidence,
                                   f"{a.source} {a.detail}".strip()[:400], "auto", s.name or a.detail)
    return rows


def locate_research(sites: Sequence[Site], anchors: Iterable[Anchor], placed: Mapping[str, Placement],
                    targets: Iterable[str], unlocated: Iterable[str] = (), *, snap_km: float = 0.3,
                    method: str = "research", ref_lat: float | None = None, masked: Sequence[str] = ()
                    ) -> tuple[dict[str, Placement], list[str]]:
    """The research-located step: each `site` anchor of a target (curated ones left
    out) on the site it names, else the site within `snap_km` of its position; and the automatically placed targets
    to unplace: one the research looked for and found nowhere (`unlocated`) whose site another target's research row
    takes. A research row outranks an automatic match (curated > research-located > auto). The anchors and the target
    ids are guarded (`guard`; `masked` is the market's patterns)."""
    geo = _Geo(_ref_lat(sites, ref_lat))
    known = set(targets)
    anchors = list(anchors)
    guard((), masked, anchors, ids=known)
    by_id = _site_index(sites)
    tree = cKDTree(geo.xy([s.lon for s in sites], [s.lat for s in sites])) if sites else None
    curated = {t for t, p in placed.items() if p.method == "curated"}
    out: dict[str, Placement] = {}
    given: dict[object, str] = {}
    for a in anchors:
        if a.kind != "site" or not a.independent or a.target not in known or a.target in curated:
            continue
        j = by_id.get(a.site) if a.site is not None else None
        if j is None and tree is not None and a.lon is not None:
            d, jj = tree.query([a.lon * geo.cos, a.lat])
            j = int(jj) if d * KM <= snap_km else None
        if j is None:
            continue
        s = sites[j]
        prior = placed.get(a.target)
        was = f"; replaces {prior.method} {prior.site_name}" if prior is not None and _sid(prior.site) != _sid(s.id) else ""
        out[a.target] = Placement(a.target, s.id, float(s.lon), float(s.lat), method, a.confidence,
                                  f"{a.source} [{a.confidence}]{was}"[:400], "auto", s.name or a.detail)
        given[_sid(s.id)] = a.target
    off = []
    for t in sorted(set(unlocated) & known):
        p = placed.get(t)
        if t in curated or t in out or p is None or p.site is None:
            continue
        if given.get(_sid(p.site), t) != t:
            off.append(t)
    return out, off


def displaced(placed: Mapping[str, Placement], got: Mapping[str, Placement], off: Iterable[str]) -> list[str]:
    """The targets of `off` to unplace once the research rows are corroborated (`got`): those whose site went to a
    target that passed."""
    given = {_sid(p.site) for p in got.values() if p.site is not None}
    return [t for t in off if _sid(placed[t].site) in given]


# ---- the grade (what the curation queue shows) ------------------------------------------------------------------------
def grade(cands: Sequence[Mapping], reach: float, site_km: float = 2.0, primary: Sequence[str] = ("osm",),
          ref_lat: float = 31.0) -> str:
    """Grade the first candidate. high: an anchor's site id, or an exact/prefix name a primary source gives, no
    voltage contradiction, inside the footprint, within a line's reach of any placed neighbour, and no other site (>
    `site_km`) matching as well by name, unless the first is `adjacent` and none of those rivals is. medium: some name
    evidence and no voltage contradiction. low: position only. Candidates are dicts with `voltage`, `name_score`,
    `name_tier`, `alias_len`, `lon`, `lat`, `decoder`, `names` ([{source}]), `neighbor_km`, `in_footprint` and,
    optionally, `adjacent`."""
    geo = _Geo(ref_lat)
    top = cands[0]
    if top["voltage"] == "mismatch" or top["name_score"] <= 0:
        return "low"
    rivals = [c for c in cands[1:] if (c["name_tier"], c["alias_len"]) >= (max(top["name_tier"], 1), top["alias_len"])
              and float(geo.km(top["lon"], top["lat"], c["lon"], c["lat"])) > site_km]
    if top.get("adjacent") and not any(c.get("adjacent") for c in rivals):
        rivals = []
    named = top["decoder"] or any(n["source"] in primary for n in top["names"]) and top["name_tier"] >= 2
    near = top["neighbor_km"] is None or top["neighbor_km"] <= reach
    if top["name_tier"] >= 2 and named and not rivals and near and top["in_footprint"]:
        return "high"
    if top["name_tier"] >= 1 or top["name_score"] >= 0.5:
        return "medium"
    return "low"


# ---- the model ----------------------------------------------------------------------------------------------------
@dataclass
class Model:
    w: np.ndarray
    b0: float  # utility of "none of these"
    n: int = 0
    report: dict = field(default_factory=dict)
    features: tuple = tuple(FEATURES)

    def probs(self, X: np.ndarray) -> np.ndarray:
        if not len(X):
            return np.zeros(0)
        u = X @ self.w
        m = max(u.max(), self.b0)
        e = np.exp(u - m)
        return e / (e.sum() + np.exp(self.b0 - m))

    def contributions(self, x: np.ndarray) -> dict[str, float]:
        return {f: round(float(self.w[i] * x[i]), 2) for i, f in enumerate(self.features)
                if x[i] and abs(self.w[i] * x[i]) >= 0.05}

    def as_dict(self) -> dict:
        return {"weights": {f: round(float(v), 3) for f, v in zip(self.features, self.w)}, "none": round(float(self.b0), 3),
                "targets": self.n, **self.report}


def fit(groups: list[tuple[np.ndarray, int]], l2: float = L2, features: Sequence[str] | None = None) -> Model:
    """Conditional logit with a "none of these" option: maximise Σ log P(true site) (P(none) when the truth is not a
    candidate, index -1) with an L2 penalty. Reproducible to the bit: the row products are numpy's own loops
    (`einsum`), never a threaded BLAS call, and the optimiser's settings are pinned (FIT_OPTIONS)."""
    groups = [(X, y) for X, y in groups if len(X)]
    if not groups:
        nf = len(features or FEATURES)
        return Model(np.zeros(nf), 0.0, 0, {"converged": False, "loss": None}, tuple(features or FEATURES))
    X = np.vstack([g[0] for g in groups])
    gid = np.concatenate([np.full(len(g[0]), k) for k, g in enumerate(groups)])
    y = np.array([g[1] for g in groups])
    start = np.cumsum([0] + [len(g[0]) for g in groups])[:-1]
    has = y >= 0
    nf = X.shape[1]

    def f(theta):
        w, b0 = theta[:nf], theta[nf]
        u = np.einsum("ij,j->i", X, w)
        m = np.maximum(np.maximum.reduceat(u, start), b0)
        e = np.exp(u - m[gid])
        z = np.add.reduceat(e, start) + np.exp(b0 - m)
        lse = m + np.log(z)
        chosen = np.where(has, u[start + np.maximum(y, 0)], b0)
        loss = -(chosen - lse).sum() + l2 * (w @ w)
        p = e / z[gid]
        g_w = np.einsum("ij,i->j", X, p) - X[start[has] + y[has]].sum(0) + 2 * l2 * w
        p0 = np.exp(b0 - m) / z
        g_b = p0.sum() - (~has).sum()
        return loss, np.r_[g_w, g_b]

    r = minimize(f, np.zeros(nf + 1), jac=True, method="L-BFGS-B", options=FIT_OPTIONS)
    feats = tuple(features) if features else (tuple(FEATURES) if nf == len(FEATURES) else tuple(f"f{i}" for i in range(nf)))
    return Model(r.x[:nf], float(r.x[nf]), len(groups), {"converged": bool(r.success), "loss": round(float(r.fun), 2)},
                 feats)


# ---- evidence classes and the policy ------------------------------------------------------------------------------
def classes(x: np.ndarray, cfg: MatchConfig = MatchConfig()) -> list[str]:
    """The independent kinds of evidence a site has (module docstring)."""
    out = []
    if x[F["name_exact"]] or x[F["name_prefix"]] or x[F["name_abbrev"]] or x[F["name_sim"]]:
        out.append("name")
    if x[F["anchor_id"]]:
        out.append("anchor")
    if x[F["graph_1hop"]]:
        out.append("adjacency")
    if x[F["has_locality"]] and x[F["locality_far"]] <= 0:  # within the anchor's radius: locality_far is ≤ 0
        out.append("locality")
    if x[F["has_position"]] and x[F["position_far"]] * cfg.position_scale_km <= cfg.position_km:
        out.append("position")
    return out


def evidence_class(x: np.ndarray, cfg: MatchConfig = MatchConfig()) -> str:
    return "+".join(classes(x, cfg)) or "weak"


def policy_ok(x: np.ndarray, cfg: MatchConfig = MatchConfig(), locality_from_anchor: bool = False) -> bool:
    """Besides p, the grade and the gate: no voltage contradiction, zone-consistent, and a name or an anchor plus
    adjacency or locality. A locality from the same record as the anchor id is one record, not two classes, unless a
    name is there too."""
    c = set(classes(x, cfg))
    if locality_from_anchor and "name" not in c:
        c.discard("locality")
    return bool(x[F["volt_mismatch"]] == 0 and x[F["zone_share"]] >= cfg.zone_ok and c & {"name", "anchor"}
                and c & {"adjacency", "locality"})


def method_of(x: np.ndarray) -> str:
    return METHODS[0] if x[F["graph_1hop"]] else METHODS[1]


def _at_least(right: int, accepted: int, floor: float) -> bool:
    """right / accepted ≥ floor, on the counts: exact, never on a rounded precision (189/191 is 98.95%, below 99%,
    though it rounds to 0.990). The floor is read as the decimal it is written as (0.99 is 99/100)."""
    return Fraction(int(right)) >= Fraction(repr(float(floor))) * int(accepted)


def gate(rep: dict | None, accept: float = ACCEPT, floor: float = PRECISION, min_n: int = MIN_SAMPLE) -> dict:
    """The auto-accept rule's precision condition on a holdout report (`Matcher.holdout`): the blind precision at
    `accept`, a point estimate over every fold, at least `floor` on at least `min_n` accepts, and no method with
    `min_n` accepts of its own below `floor`. `ok` is True only then; None when nothing is measured; False when it is
    below the floor or was measured at another threshold. The floor is compared with the counts
    (`right >= floor * accepted`), never with the precision the report rounds for display."""
    if rep is None:
        return {"ok": None, "floor": floor, "min_n": min_n, "why": "no holdout yet"}
    if rep.get("reference_rule", "owner") != "owner":
        return {"ok": False, "floor": floor, "min_n": min_n,
                "why": f"a diagnostic holdout (reference {rep.get('reference_rule')!r}: curated rows that are not the "
                       "owner's count as truth) measures those labels and opens nothing"}
    if not np.isclose(float(rep.get("accept", -1.0)), accept):
        return {"ok": False, "floor": floor, "min_n": min_n,
                "why": f"the holdout was measured at p >= {rep.get('accept')}, not {accept}: re-run it"}
    row = rep["all"]["blind"].get(str(accept)) or {}
    by = {m: v for m, v in rep.get("by_method", {}).items() if v.get("accepted")}
    methods = {m: v["precision"] for m, v in by.items()}
    out = {"floor": floor, "min_n": min_n, "accept": accept, "accepted": row.get("accepted", 0),
           "right": row.get("right", 0), "precision": row.get("precision"), "ci95": row.get("ci95"), "by_method": methods,
           "unmeasured": sorted(m for m, v in by.items() if v["accepted"] < min_n)}
    low = [f"{m} {v['precision']:.3f} ({v['right']}/{v['accepted']})" for m, v in by.items()
           if v["accepted"] >= min_n and not _at_least(v["right"], v["accepted"], floor)]
    if out["accepted"] < min_n:
        return {"ok": None, **out, "why": f"{out['accepted']} accepts at p >= {accept}, fewer than {min_n}: unmeasured"}
    if not _at_least(out["right"], out["accepted"], floor) or low:
        why = (f"blind precision {out['precision']:.3f} ({out['right']}/{out['accepted']})"
               + (f" ({', '.join(low)})" if low else "") + f" is below {floor:.0%}")
        return {"ok": False, **out, "why": why}
    return {"ok": True, **out, "why": f"blind precision {out['right']}/{out['accepted']} at p >= {accept}"}


def auto_accept(top: Mapping, gate_ok: bool | None, accept: float = ACCEPT) -> bool:
    """The whole auto-accept rule for a scored site: p, grade high, the policy, and an open gate."""
    return bool(gate_ok is True and top["p"] >= accept and top["grade"] == "high" and top["policy_ok"])


def wilson(k: int, n: int) -> list[float] | None:
    if not n:
        return None
    z, p = 1.96, k / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(c - h, 3), round(c + h, 3)]


# ---- the pass -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Mode:
    names: bool = True  # use the target's code-side names
    anchors: bool = True  # use its anchors (False in the blind holdout)
    drop: tuple | None = None  # (lon, lat): no site within right_km of it (the target missing from the source)
    located: bool = True  # its own anchor site joins with the anchor class (off in training: it is the label)


@dataclass
class State:
    """Where the placed targets are, for one run (hidden targets left out; `hidden` names them, and an anchor whose
    `basis` meets them is hidden too). The indexes over it (`index`) are built once and rebuilt only after `touch()`,
    which the pass calls when it places targets."""

    pos: dict[str, tuple[float, float, object]]  # target → lon, lat, site id
    graph_at: dict[str, str]  # target → its site's graph key
    hidden: frozenset = frozenset()
    _ix: dict | None = field(default=None, repr=False, compare=False)

    def copy(self) -> "State":
        return State(dict(self.pos), dict(self.graph_at), self.hidden)

    def touch(self) -> None:
        self._ix = None

    def index(self, geo: "_Geo", zone_of: Mapping[str, Target], graph_sites: frozenset) -> dict:
        if self._ix is None:
            codes = list(self.pos)
            holders: dict[str, list[str]] = defaultdict(list)  # site id as text → the targets on it
            for o, (_, _, sid) in self.pos.items():
                if sid is not None:
                    holders[_sid(sid)].append(o)
            self._ix = {"codes": codes,
                        "tree": cKDTree(geo.xy([self.pos[o][0] for o in codes], [self.pos[o][1] for o in codes])) if codes else None,
                        "zone": np.array([zone_of[o].zone if o in zone_of else None for o in codes], dtype=object),
                        "holders": holders, "free": graph_sites - set(self.graph_at.values()), "reach": {}}
        return self._ix


@dataclass
class Result:
    placed: dict[str, dict]  # target → the site it was placed on (p, evidence, round)
    scored: dict[str, list[dict]]  # target → its scored sites, for every target left open
    model: Model
    rounds: list[int]
    accept: float
    gate: dict

    def placements(self) -> dict[str, Placement]:
        out = {}
        for t, top in self.placed.items():
            m = method_of(top["x"])
            ev = f"{m} p={top['p']:.3f}, grade high, {top['classes']}: " + "; ".join(top["evidence"][:4])
            out[t] = Placement(t, top["site"], top["lon"], top["lat"], m, "high", ev[:500], "auto", top["site_name"])
        return out

    def suggestions(self, k: int = 3) -> list[dict]:
        """The top sites of every target the pass looked at, placed ones (rank 1, `accepted`) and open ones: the
        curation queue's suggestions."""
        rows = []
        for t, sites in sorted([*((t, [s]) for t, s in self.placed.items()), *self.scored.items()]):
            for rank, x in enumerate(sites[:k], 1):
                rows.append({"target": t, "rank": rank, "site": x["site"], "site_name": x["site_name"],
                             "lon": round(x["lon"], 6), "lat": round(x["lat"], 6), "p": round(x["p"], 4),
                             "accepted": t in self.placed, "grade": x["grade"], "classes": x["classes"],
                             "policy_ok": x["policy_ok"], "evidence": " · ".join(x["evidence"])})
        return rows

    def report(self) -> dict:
        tops = [v[0] for v in self.scored.values() if v]
        return {"accept": self.accept, "gate": self.gate, "placed": len(self.placed), "rounds": self.rounds,
                "open": len(self.scored), "by_method": dict(Counter(method_of(t["x"]) for t in self.placed.values())),
                "open_held_by": {"below p": sum(t["p"] < self.accept for t in tops),
                                 "not grade high": sum(t["p"] >= self.accept and t["grade"] != "high" for t in tops),
                                 "policy": sum(t["p"] >= self.accept and t["grade"] == "high" and not t["policy_ok"]
                                               for t in tops)},
                "model": self.model.as_dict()}


class Matcher:
    """One market's matching problem: its targets, the candidate sites, anchors, both graphs, and the placements so
    far (curated ones first: the matcher never touches a placed target). `barred` and `held` are the curated
    rejects (`curation.effective`): a barred site is never a candidate, a held target is never placed."""

    def __init__(self, targets: Iterable[Target], sites: Sequence[Site], *, lexicon: Lexicon | None = None,
                 anchors: Iterable[Anchor] = (), station_graph: StationGraph | None = None,
                 site_graph: SiteGraph | None = None, placements: Mapping[str, Placement] | None = None,
                 barred: Mapping[str, list] | None = None, held: Iterable[str] = (),
                 config: MatchConfig = MatchConfig(), reference: Literal["owner", "all-curated"] = "owner"):
        if reference not in ("owner", "all-curated"):
            raise ValueError(f"reference {reference!r}: 'owner' (the owner's curated rows are the reference) or "
                             "'all-curated' (a diagnostic: every curated row is, and the gate never opens on it)")
        self.reference = reference
        if config.masked_patterns is None:
            raise MaskedCodeError("MatchConfig.masked_patterns is undeclared: a market states the patterns of its masked "
                                  "codes, or () when it publishes none, so a new adapter never runs with the guard "
                                  "silently open (e.g. MatchConfig(masked_patterns=(r'\\d{8}',)))")
        self.targets = {t.id: t for t in targets}
        anchors = list(anchors)
        guard(self.targets.values(), config.masked_patterns, anchors, ids=list(placements or ()))
        self.sites = list(sites)
        self.lexicon = lexicon or Lexicon()
        self.cfg = config
        self.ref_lat = _ref_lat(self.sites, config.ref_lat)
        self.geo = _Geo(self.ref_lat)
        self.anchors: dict[str, list[Anchor]] = defaultdict(list)
        for a in anchors:
            if a.target in self.targets:
                self.anchors[a.target].append(a)
        self.sgraph = station_graph or StationGraph()
        self.graph = site_graph
        self.placed = dict(placements or {})
        self.barred = dict(barred or {})
        self.held = set(held)  # curated rejects: scored for the queue, never placed by the pass
        self.by_id = _site_index(self.sites)
        self.xy = self.geo.xy([s.lon for s in self.sites], [s.lat for s in self.sites]) if self.sites else np.zeros((0, 2))
        self.tree = cKDTree(self.xy) if len(self.xy) else None
        self.lon = np.array([s.lon for s in self.sites], float)
        self.lat = np.array([s.lat for s in self.sites], float)
        self.graph_sites = frozenset(site_graph.sites()) if site_graph is not None else frozenset()
        self.rows_of: dict[str, list[int]] = defaultdict(list)
        for j, s in enumerate(self.sites):
            if s.graph_key:
                self.rows_of[s.graph_key].append(j)
        self.first2: dict[str, list[tuple[int, str, str]]] = defaultdict(list)  # → (site row, name, source)
        for j, s in enumerate(self.sites):
            for n, src in s.names.items():
                if n:
                    self.first2[n[:2]].append((j, n, src))

    # ---- state ---------------------------------------------------------------------------------------------
    def state(self, hide: Iterable[str] = ()) -> State:
        hide = set(hide)
        pos, at = {}, {}
        for t, p in self.placed.items():
            if t in hide or not (np.isfinite(p.lon) and np.isfinite(p.lat)):
                continue
            pos[t] = (p.lon, p.lat, p.site)
            j = self.by_id.get(p.site)
            if j is not None and self.sites[j].graph_key:
                at[t] = self.sites[j].graph_key
        return State(pos, at, frozenset(hide))

    def truth(self) -> dict[str, tuple[float, float, object, str]]:
        """Reference positions: curated by the curation's owner, else an independent `site` anchor, else a confident
        automatic placement. Only the owner's decisions are a curated reference (`review` "owner-curated", what
        `curation.effective` gives the owner's rows): an agent's curated row, or a curated placement that states no
        owner provenance, still places its target but never trains the model or is held out as truth
        (`not_reference`). A matcher built with `reference="all-curated"` takes every curated row: a diagnostic of
        what those labels would measure, whose holdout `gate` never opens."""
        out = {}
        for t, p in self.placed.items():
            if p.method == "curated" and (p.review == OWNER_CURATED or self.reference == "all-curated"):
                out[t] = (p.lon, p.lat, p.site, "curated")
        for t, anchors in self.anchors.items():
            for a in anchors:
                if t not in out and a.kind == "site" and a.independent and a.site in self.by_id:
                    s = self.sites[self.by_id[a.site]]
                    out[t] = (s.lon, s.lat, s.id, "anchor")
        for t, p in self.placed.items():
            if t not in out and p.confidence in ("high", "medium") and p.method not in (*METHODS, "curated"):
                out[t] = (p.lon, p.lat, p.site, "auto")
        return out

    def not_reference(self) -> dict[str, int]:
        """The curated placements `truth` leaves out of the reference, counted by their review (provenance)."""
        if self.reference == "all-curated":
            return {}
        return dict(Counter(p.review for p in self.placed.values() if p.method == "curated" and p.review != OWNER_CURATED))

    # ---- candidates ----------------------------------------------------------------------------------------
    def candidates(self, tid: str, S: State, mode: Mode = Mode()) -> tuple[list[dict], np.ndarray]:
        """Candidate sites for target `tid` (its own placement ignored) and their feature matrix."""
        cfg, t = self.cfg, self.targets[tid]
        names = dict(t.names) if mode.names else {}
        if not mode.anchors:
            names = {k: v for k, v in names.items() if not str(v).startswith(cfg.blind_sources)}
        hits: dict[int, tuple] = {}  # j → (tier, graded, alias length, pair, site source)
        graded: dict[int, tuple[int, int]] = {}
        srcs: dict[int, set[str]] = defaultdict(set)
        for c, csrc in names.items():
            for j, n, nsrc in self.first2.get(c[:2], ()):
                tr = self.lexicon.tier(c, n)
                if not tr:
                    continue
                srcs[j].add(nsrc)
                ok = not str(csrc).startswith(cfg.ungraded_sources) if cfg.ungraded_sources else True
                key = (tr, ok, len(c))
                if key > hits.get(j, (0, False, 0))[:3]:
                    hits[j] = (*key, f"{c} ({csrc}) ~ {n} ({nsrc})", nsrc)
                if ok and (tr, len(c)) > graded.get(j, (0, 0)):
                    graded[j] = (tr, len(c))
        pool = set(hits)
        anchors = self.anchors.get(tid, [])
        if S.hidden:  # an anchor built from a hidden target's position is hidden with it (`Anchor.basis`)
            anchors = [a for a in anchors if S.hidden.isdisjoint(a.basis)]
        if not mode.anchors:  # blind: no record that locates the target itself (a site anchor, a blind source)
            anchors = [a for a in anchors if a.kind != "site" and not str(a.source).startswith(cfg.blind_sources)]
        own = {}  # site row → the anchor naming it
        if mode.located:
            for a in anchors:
                if a.kind == "site" and a.independent:
                    j = self.by_id.get(a.site)
                    if j is None and a.lon is not None and self.tree is not None:
                        d, jj = self.tree.query([a.lon * self.geo.cos, a.lat])
                        j = int(jj) if d * KM <= 0.3 else None
                    if j is not None:
                        own[j] = a
        pool |= set(own)
        pts = [(a.lon, a.lat, a) for a in anchors if a.kind in ("position", "locality") and a.independent
               and a.lon is not None]
        if self.tree is not None:
            for lon, lat, _ in pts:
                idx = self.tree.query_ball_point([lon * self.geo.cos, lat], cfg.pool_km / KM)
                if idx:
                    d = self.geo.km(lon, lat, self.lon[idx], self.lat[idx])
                    pool |= {int(idx[k]) for k in np.argsort(d)[: cfg.pool_n]}
        # graph: the anchored neighbours and what a circuit reaches from their sites
        reached: dict[int, tuple[int, float, str, float]] = {}  # j → (hops, km, neighbour, kV)
        nb_pos = []
        ix = S.index(self.geo, self.targets, self.graph_sites)
        for n, kv, _, _src in self.sgraph.neighbours(tid):
            if n == tid or n not in S.pos:
                continue
            nb_pos.append((n, S.pos[n][0], S.pos[n][1]))
            y = S.graph_at.get(n)
            if self.graph is None or y is None:
                continue
            if (y, kv) not in ix["reach"]:
                ix["reach"][(y, kv)] = self.graph.reach(y, kv, ix["free"])
            for key, (h, km) in ix["reach"][(y, kv)].items():
                for j in self.rows_of.get(key, ()):
                    if j not in reached or (h, km) < reached[j][:2]:
                        reached[j] = (h, km, n, kv)
        pool |= set(reached)
        if mode.drop is not None:
            dl = self.geo.km(mode.drop[0], mode.drop[1], self.lon, self.lat)
            pool = {j for j in pool if dl[j] > cfg.right_km}
        ptree, pcodes, pzone = ix["tree"], ix["codes"], ix["zone"]
        n_other = len(pcodes) - (tid in S.pos)
        reach = cfg.reach(t.kvs)
        kvt = [k for k in t.kvs if k >= 60]
        rows = sorted(pool)
        best_tier = {j: hits[j][0] for j in rows if j in hits}
        out, X = [], np.zeros((len(rows), len(FEATURES)))
        for r, j in enumerate(rows):
            s = self.sites[j]
            x = X[r]
            ev = []
            h = hits.get(j)
            sim = 0.0
            if h:
                x[F[f"name_{TIER_NAMES[h[0]]}"]] = 1
                x[F["name_primary"]] = float(h[4] in cfg.primary_sources)
                x[F["name_sources"]] = min(len(srcs[j]), 3) / 3
                rivals = [k for k, tr in best_tier.items() if k != j and tr >= h[0]
                          and float(self.geo.km(s.lon, s.lat, self.lon[k], self.lat[k])) > cfg.site_km]
                x[F["name_rival"]] = float(bool(rivals))
                ev.append(f"name {TIER_NAMES[h[0]]}: {h[3]}")
            elif names and s.names:
                sim = max(difflib.SequenceMatcher(None, c, n).ratio() for c in names for n in s.names)
                if sim >= 0.5:
                    x[F["name_sim"]] = sim
                    ev.append(f"name similar {sim:.2f}")
                else:
                    sim = 0.0
            a = own.get(j)
            if a is not None:
                x[F["anchor_id"]] = 1
                ev.append(f"anchor id ({a.source}, {a.confidence}): {a.detail}".rstrip(": "))
            g = reached.get(j)
            if g:
                x[F["graph_1hop"]] = float(g[0] == 1)
                x[F["graph_2hop"]] = float(g[0] == 2)
                ev.append(f"graph: {g[0]}-hop {g[3]:g} kV from {g[2]} ({g[1]:.1f} km)")
            if nb_pos:
                x[F["has_anchor_nb"]] = 1
                x[F["graph_miss"]] = float(not g)
                nd = min(float(self.geo.km(lo, la, s.lon, s.lat)) for _, lo, la in nb_pos)
                x[F["nb_far"]] = min(nd / reach, 3.0)
            nbk = min((float(self.geo.km(lo, la, s.lon, s.lat)) for _, lo, la in nb_pos), default=None)
            loc = [(float(self.geo.km(p[0], p[1], s.lon, s.lat)), p[2]) for p in pts if p[2].kind == "locality"]
            if loc:
                d, la = min(loc, key=lambda v: v[0])
                x[F["has_locality"]] = 1
                radius = la.radius_km if la.radius_km is not None else cfg.locality_ok_km
                x[F["locality_far"]] = min((d - radius) / cfg.locality_scale_km, 3.0)
                if d <= radius:
                    ev.append(f"locality: {d:.1f} km from {la.source} {la.detail}".strip())
            posn = [(float(self.geo.km(p[0], p[1], s.lon, s.lat)), p[2]) for p in pts if p[2].kind == "position"]
            if posn:
                d, pa = min(posn, key=lambda v: v[0])
                x[F["has_position"]] = 1
                x[F["position_far"]] = min(d / cfg.position_scale_km, 3.0)
                if d <= cfg.position_km:
                    ev.append(f"position: {d:.1f} km from {pa.source} {pa.detail}".strip())
            volt = _volt(kvt, s.kvs, cfg.kv_rel)
            x[F["volt_match"]] = float(volt == "match")
            x[F["volt_mismatch"]] = float(volt == "mismatch")
            if n_other > 0 and t.zone is not None:  # the zone_k nearest placed targets, the target itself left out
                _, i = ptree.query([s.lon * self.geo.cos, s.lat], k=min(cfg.zone_k + 1, len(pcodes)))
                i = [k for k in np.atleast_1d(i) if pcodes[k] != tid][: cfg.zone_k]
                x[F["zone_share"]] = float(np.mean(pzone[i] == t.zone))
            else:
                x[F["zone_share"]] = 1.0
            hold = [o for o in ix["holders"].get(_sid(s.id), ()) if o != tid]
            x[F["occupied"]] = float(bool(hold))
            gt = graded.get(j, (0, 0))
            out.append({"site": s.id, "site_name": s.name, "lon": float(s.lon), "lat": float(s.lat), "row": j,
                        "kv": list(s.kvs), "evidence": ev, "occupied": hold, "in_footprint": s.in_footprint,
                        "tier": gt[0], "alias_len": 99 if a is not None else gt[1], "sim": sim,
                        "sources": sorted(srcs.get(j, ())) if h else [], "nb_km": nbk, "volt": volt,
                        "anchor": a is not None, "anchor_row": a.row if a is not None else None,
                        "_anchor": a})
        return out, X

    def _cand_dict(self, site: dict, x: np.ndarray) -> dict:
        return {"voltage": site["volt"] if site["volt"] == "mismatch" else "match", "adjacent": bool(x[F["graph_1hop"]]),
                "name_score": 1.0 if site["tier"] or site["anchor"] else site["sim"],
                "name_tier": 3 if site["anchor"] else site["tier"], "alias_len": site["alias_len"],
                "lon": site["lon"], "lat": site["lat"], "decoder": site["anchor"],
                "names": [{"source": s} for s in site["sources"]], "neighbor_km": site["nb_km"],
                "in_footprint": site["in_footprint"]}

    def score(self, tid: str, S: State, model: Model, mode: Mode = Mode()) -> list[dict]:
        """The target's candidate sites with p, grade, classes and the policy, best first (barred sites left out)."""
        sites, X = self.candidates(tid, S, mode)
        bars = self.barred.get(tid)
        if bars:
            keep = [i for i, s in enumerate(sites) if not is_barred(bars, s["site"], s["lon"], s["lat"], self.geo)]
            sites, X = [sites[i] for i in keep], X[keep]
        if not sites:
            return []
        p = model.probs(X)
        order = np.argsort(-p, kind="stable")
        cands = [self._cand_dict(sites[i], X[i]) for i in order]
        reach = self.cfg.reach(self.targets[tid].kvs)
        out = []
        locs = [a for a in self.anchors.get(tid, []) if a.kind == "locality"]
        for k, i in enumerate(order):
            s = dict(sites[i])
            x = X[i]
            g = grade([cands[k], *cands[:k], *cands[k + 1:]], reach, self.cfg.site_km, self.cfg.primary_sources,
                      self.ref_lat)
            own = s.pop("_anchor")
            same = own is not None and any(_one_record(own, a) for a in locs)
            out.append({**s, "p": float(p[i]), "x": x, "grade": g, "classes": evidence_class(x, self.cfg),
                        "policy_ok": policy_ok(x, self.cfg, locality_from_anchor=same),
                        "contributions": model.contributions(x)})
        return out

    # ---- training ------------------------------------------------------------------------------------------
    def train(self, exclude: Iterable[str] = (), S: State | None = None) -> Model:
        """Fit on every reference target not in `exclude`, its own placement ignored, four ways: as is, names
        suppressed, true site removed (labelled "none"), and both."""
        exclude = set(exclude)
        S = S or self.state()
        groups = []
        for t, truth in sorted(self.truth().items()):
            if t in exclude or t not in self.targets:
                continue
            St = S  # the target's own placement is left out by `candidates`
            for mode in (Mode(located=False), Mode(names=False, located=False),
                         Mode(located=False, drop=truth[:2]), Mode(names=False, located=False, drop=truth[:2])):
                sites, X = self.candidates(t, St, mode)
                if len(X):
                    groups.append((X, -1 if mode.drop is not None else self._label(sites, truth)))
        return fit(groups)

    def _label(self, sites: list[dict], truth: tuple) -> int:
        lon, lat, sid, _ = truth
        for i, s in enumerate(sites):
            if _sid(sid) is not None and _sid(s["site"]) == _sid(sid):
                return i
        d = [float(self.geo.km(lon, lat, s["lon"], s["lat"])) for s in sites]
        return int(np.argmin(d)) if d and min(d) <= self.cfg.right_km else -1

    # ---- the pass ------------------------------------------------------------------------------------------
    def run(self, model: Model | None = None, gate_report: dict | None = None, accept: float | None = None,
            todo: Iterable[str] | None = None, hide: Iterable[str] = (), modes: Mapping[str, Mode] | None = None,
            rounds: int | None = None, force: bool = False) -> Result:
        """The pass over every unplaced target (or `todo`). Each round places the sites the auto-accept rule allows
        (one target per site per round: the likeliest), and the next round rescores their neighbours and the targets
        whose sites they took. Without an open gate (`gate(gate_report)`), nothing is placed; `force` skips the gate
        (the holdout measures the pass with it)."""
        accept = self.cfg.accept if accept is None else accept
        g = gate(gate_report, accept, self.cfg.precision, self.cfg.min_sample)
        gate_ok = True if force else g["ok"]
        S = self.state(hide)
        todo = sorted(set(self.targets) - set(self.placed) if todo is None else set(todo))
        model = model or self.train(exclude=set(todo), S=S)
        modes = modes or {}
        open_ = set(todo)
        placed: dict[str, dict] = {}
        scored: dict[str, list[dict]] = {}
        counts = []
        touch = set(open_)
        for k in range(self.cfg.rounds if rounds is None else rounds):
            for t in sorted(touch):
                scored[t] = self.score(t, S, model, modes.get(t, Mode()))
            claim: dict[object, str] = {}
            for t in sorted(touch, key=lambda t: (-scored[t][0]["p"] if scored[t] else 0.0, t)):
                top = scored[t][0] if scored[t] else None
                if top and t not in self.held and auto_accept(top, gate_ok, accept):
                    claim.setdefault(top["site"], t)
            new = sorted(claim.values())
            for t in new:
                top = {**scored[t][0], "round": k + 1}
                placed[t] = top
                open_.discard(t)
                S.pos[t] = (top["lon"], top["lat"], top["site"])
                key = self.sites[top["row"]].graph_key
                if key:
                    S.graph_at[t] = key
            S.touch()
            counts.append(len(new))
            if not new:
                break
            taken = {placed[t]["site"] for t in new}
            touch = {n for t in new for n in self.sgraph.neighbour_codes(t) if n in open_}
            touch |= {t for t in open_ if any(x["site"] in taken for x in scored.get(t, [])[:3])}
            if not touch:
                break
        return Result(placed, {t: scored[t] for t in sorted(open_) if t in scored}, model, counts, accept, g)

    # ---- the blind holdout ---------------------------------------------------------------------------------
    def holdout(self, folds: int = 5, thresholds: Sequence[float] = THRESHOLDS, seed: int = 0,
                accept: float | None = None) -> dict:
        """Measure the pass blind: the curated and anchor-located targets are split into `folds`; each fold is
        hidden (placement, anchors, the names of the blind sources, and every anchor whose `basis` names a target of
        the fold, whichever target it locates), the model refitted without it, and the
        pass run on it at each threshold. `blind` counts accepts and right ones; `not_in_source` runs it again with
        the true site removed, where every accept is a false accept. The report feeds `gate`.

        Right is the reference's own site: the same site id when the reference names one, else a pick within
        `right_km` of its position. A different site within `right_km` of a reference that names its site id is a
        near miss: wrong, and counted apart in `near` (and flagged in `wrong`). `precision` is right / accepted,
        rounded to three places for display; `gate` compares the counts."""
        accept = self.cfg.accept if accept is None else accept
        truth = {t: v for t, v in self.truth().items() if v[3] in ("curated", "anchor") and t in self.targets}
        refs = sorted(truth)
        rng = np.random.default_rng(seed)
        order = [refs[i] for i in rng.permutation(len(refs))]
        parts = [order[i::folds] for i in range(folds)] if refs else []
        res = {"blind": defaultdict(lambda: [0, 0, 0]), "not_in_source": defaultdict(lambda: [0, 0, 0])}
        by_method: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
        wrong = []
        for part in parts:
            if not part:
                continue
            hide = set(part)
            model = self.train(exclude=hide, S=self.state(hide))
            for mname, mk in (("blind", lambda t: Mode(anchors=False)),
                              ("not_in_source", lambda t: Mode(anchors=False, drop=truth[t][:2]))):
                for th in thresholds:
                    r = self.run(model, accept=th, todo=part, hide=hide, modes={t: mk(t) for t in part}, force=True)
                    for t, top in r.placed.items():
                        verdict = self._right(top, truth[t]) if mname == "blind" else "wrong"
                        ok, near = verdict == "right", verdict == "near"
                        res[mname][th][0] += 1
                        res[mname][th][1] += int(ok)
                        res[mname][th][2] += int(near)
                        if np.isclose(th, accept) and mname == "blind":
                            by_method[method_of(top["x"])][0] += 1
                            by_method[method_of(top["x"])][1] += int(ok)
                            by_method[method_of(top["x"])][2] += int(near)
                            if not ok:
                                wrong.append({"target": t, "site": top["site"], "p": round(top["p"], 4), "near": near})
        n = len(refs)
        out = {"accept": accept, "folds": folds, "reference": dict(Counter(v[3] for v in truth.values())),
               "not_reference": self.not_reference(), "reference_rule": self.reference, "all": {}}
        for mname, d in res.items():
            out["all"][mname] = {}
            for th in thresholds:
                acc, right, near = d[th] if th in d else (0, 0, 0)
                row = {"n": n, "accepted": acc, "right": right, "near": near,
                       "precision": round(right / acc, 3) if acc else None, "ci95": wilson(right, acc)}
                if mname == "not_in_source":
                    row = {"n": n, "accepted": acc, "right": 0, "false_accept_rate": round(acc / n, 3) if n else None}
                out["all"][mname][str(th)] = row
        out["by_method"] = {m: {"accepted": a, "right": r, "near": nr, "precision": round(r / a, 3) if a else None}
                            for m, (a, r, nr) in by_method.items()}
        out["wrong"] = wrong
        return out

    def _right(self, top: dict, truth: tuple) -> Literal["right", "near", "wrong"]:
        """An accept against its reference (`holdout`, "What precision means" in the module docstring): `right` on
        the reference's own site id, or within `right_km` of a reference that names no site; `near` for another site
        within `right_km` of a reference that names its site; else `wrong`."""
        lon, lat, sid, _ = truth
        close = float(self.geo.km(lon, lat, top["lon"], top["lat"])) <= self.cfg.right_km
        if _sid(sid) is None:  # no site id (None, or NaN from a table): the distance rule
            return "right" if close else "wrong"
        if _sid(top["site"]) == _sid(sid):
            return "right"
        return "near" if close else "wrong"


def _volt(kv_t: list[float], kv_s: Iterable[float], rel: float = 0.06) -> str:
    """The curation queue's voltage check: match when the target's top level is on the site, partial when another
    is, mismatch when none is; unknown when the site has no tag."""
    kv_s = list(kv_s)
    if not kv_s:
        return "unknown"
    if not kv_t:
        return "partial"
    near = [any(kv_match(o, k, rel) for o in kv_s) for k in kv_t]
    if near[kv_t.index(max(kv_t))]:
        return "match"
    return "partial" if any(near) else "mismatch"


def with_names(t: Target, extra: Mapping[str, str]) -> Target:
    """A target with more code-side names (kept where it already has the name)."""
    return replace(t, names={**dict(extra), **dict(t.names)})


__all__ = ["Target", "Site", "Anchor", "Placement", "MatchConfig", "Matcher", "Model", "Mode", "Result", "State",
           "MaskedCodeError", "FEATURES", "METHODS", "ACCEPT", "PRECISION", "MIN_SAMPLE", "THRESHOLDS",
           "guard", "apply", "is_barred", "veto_positions", "place_anchored", "locate_research", "displaced", "grade",
           "fit", "classes", "evidence_class", "policy_ok", "method_of", "gate", "auto_accept", "wilson", "with_names"]
