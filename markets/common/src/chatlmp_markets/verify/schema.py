"""`verification.json`: every "matched" and "verified" check for one market, with its measured figure or the reason it
was not measured, and the label those checks earn.

The checks (docs/markets: "Matched and verified"):

- **Matched**, on public-domain, ODbL or CC-BY data (OpenStreetMap; EIA; the Census Bureau; FERC Form 1 line ratings
  via PUDL, CC-BY-4.0, where used): N1 topology against OpenStreetMap, N2 against an official circuit-km
  total where one exists, N3 EIA-930 neighbour pairs, N4 area evidence (reported, no bar), G1 EIA-860 generators
  placed, L1 load equal to EIA-930 demand, L2 net interchange against EIA-930 after DC-OPF, and S1: the case solves.
  "Matched" means the case is consistent with the public data it was built from; it does not mean its topology,
  impedances, ratings, flows or prices match the operator's (`MEANING`, printed beside every label).
- **Verified**, Matched plus: S2 AC power flow, S3 DC-OPF, and P1 model prices against published prices over at least
  24 hours, with a minimum correlation and congestion-sign agreement (`P1_BAR`). P1 only ever runs on the user's
  machine from files the user downloaded, so "verified" is a local-only label by design: a document holding a P1
  result is marked `local_only: true`, `publishable: false`. `markets verify` solves one hour per run, so P1 cannot
  pass and no case can be verified by it until it solves a series of hours. A market whose terms rule out a price
  comparison (MISO) is at most "matched, not price-verified".

A check is `pass`, `fail`, `not_measured` (with the reason: never counted as passed), `reported` (a figure with no
bar: N4), or `not_applicable` (N2 only, where no official figure exists: it then counts toward matched unmeasured,
and the label says so in `counted_unmeasured`). A check that passes by construction says so (`by_construction`, with
why). A check may state its own bar where its producer measures it differently (`check(..., bar=...)`). S3's value is
the number of branch limits relaxed. The label is computed from the statuses, never set by hand (`labels`).
"""
from __future__ import annotations

from typing import Any

# 2 adds what every label is printed with: label_meaning, notice, local_only (and price_comparison, ceiling where they
# apply). `validate` still reads a version-1 document by its own rules, so a file written before stays valid until its
# producer writes it again, as version 2.
SCHEMA_VERSION = 2
V1_REQUIRED = ["schema_version", "market", "name", "built", "case", "hour", "inputs", "checks", "labels",
               "publishable", "caveats"]
CHECKS: dict[str, str] = {
    "N1": "Topology against OpenStreetMap",
    "N2": "Against an official circuit-km total",
    "N3": "EIA-930 neighbour pairs present",
    "N4": "Area evidence",
    "G1": "EIA-860 generators placed on buses",
    "L1": "Load equals EIA-930 demand",
    "L2": "Net interchange against EIA-930",
    "S1": "DC power flow",
    "S2": "AC power flow",
    "S3": "DC-OPF on fuel-based costs",
    "P1": "Model prices against published prices (local only)",
}
BARS: dict[str, str] = {
    "N1": "circuit-km per kV class within the footprint >= 0.90 of raw OpenStreetMap",
    "N2": "circuit-km >= 0.85 of the published figure, where one exists",
    "N3": "EIA-930 neighbour pairs present >= 90% (US); every published pair accounted for",
    "N4": "reported, no bar",
    "G1": "operable EIA-860 nameplate in the footprint placed on buses >= 95% by MW, and per fuel >= 90%",
    "L1": "hourly load equals EIA-930 demand, allocated to buses by EIA-861 sales (method reported)",
    "L2": "net interchange within 10% of EIA-930's for the chosen hour, or within 1% of the area's EIA-930 demand where "
          "that is larger, after DC-OPF",
    "S1": "the case solves: one island over all buses; generation minus load before the reference absorbs anything "
          "within 1 MW at the DC-OPF dispatch; every in-service branch's DC angle difference at most 30 degrees",
    "S2": "converges at the matched injections, voltages 0.9-1.1 p.u.",
    "S3": "optimal on fuel-based costs with no branch limit relaxed; binding constraints reported",
    "P1": "at least 24 hours compared, on the user's machine from user-supplied files: hub or zone price correlation "
          ">= 0.70 and congestion-sign agreement >= 0.70",
}
# The fine print of a bar, kept beside the short text (which the network build's checks copy word for word)
BAR_DETAIL: dict[str, str] = {
    "N1": "the network's lines and OpenStreetMap's raw lines are both clipped to the market's footprint; the headline is "
          "the ratio over all classes, and a class under 1% of the raw length is listed but not judged; the West's "
          "builds give route-km, not circuit-km",
    "S3": "the DC-OPF prices every branch limit as soft (a penalty per MW over); a solve that relaxes any limit fails, "
          "and the value is the number of limits relaxed",
    "L1": "the area's load is scaled to EIA-930's demand, so the ratio is 1 by construction; the allocation's share of "
          "EIA-861 sales placed is the figure that can fall short",
    "S1": "an equivalent branch (a slice's stand-in for an eliminated part of the network, kind `equivalent`) is left "
          "out of the angle rule and counted, its figures reported: its angle difference spans a whole eliminated "
          "path, not one branch; a whole network has none. The figures of a whole-network solve describe the whole "
          "interconnection; `market_area` gives the branches with an end in the market's own area",
    "L2": "the gap is also given as a share of the area's EIA-930 demand (gap_share_of_demand), the figure that "
          "compares across markets",
}
MATCHED = ("N1", "N2", "N3", "G1", "L1", "L2", "S1")  # N4 is reported, never a bar
VERIFIED = MATCHED + ("S2", "S3", "P1")
S1_ANGLE_DEG = 30.0
P1_BAR = {"hours": 24, "correlation": 0.70, "sign_agreement": 0.70}
MEANING = ("Matched means the case is consistent with the public data it was built from (OpenStreetMap's lines, EIA's "
           "generators, EIA-930's load and interchange). It does not mean its topology, impedances, ratings, flows or "
           "prices match {iso}'s. Verified adds a solved AC case, a DC-OPF with no limit relaxed and published prices "
           "matched over at least 24 hours, which only runs on your machine.")


def meaning(iso: str = "the operator") -> str:
    """The sentence printed beside every label."""
    return MEANING.format(iso=iso)
# S2 only: the AC power flow converges once synthetic reactive compensation (shunts or the like that public data does
# not show) is added as an explicit, labelled modelling assumption. Its own status, never a pass: until the rule for it
# is settled it does not earn "verified", and the label names it (`labels()["qualified"]`). The entry's figures must
# say what was added (`figures["compensation"]`).
COMPENSATED = "converges_with_compensation"
STATUSES = ("pass", "fail", "not_measured", "reported", "not_applicable")  # every check's
ONLY_FOR = {COMPENSATED: "S2"}  # the statuses one check alone may take
STATUS_TEXT = {COMPENSATED: "AC converges with synthetic reactive compensation"}


def statuses(cid: str) -> tuple[str, ...]:
    """The statuses check `cid` may take."""
    return STATUSES + tuple(s for s, c in ONLY_FOR.items() if c == cid)
NEEDS_REASON = ("fail", "not_measured", "not_applicable")
NO_BAR = ("N4",)  # a figure is reported, never judged
LABELS = ("verified", "matched", "matched, not price-verified", "not matched")

JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "verification.json",
    "type": "object",
    "required": ["schema_version", "market", "name", "built", "case", "hour", "inputs", "checks", "labels",
                 "label_meaning", "notice", "publishable", "local_only", "caveats"],
    "properties": {
        "schema_version": {"const": SCHEMA_VERSION},
        "market": {"type": "string"},
        "name": {"type": "string"},
        "built": {"type": "string", "description": "UTC time the file was written (ISO 8601)"},
        "case": {"type": "object", "required": ["id", "folder", "fingerprint", "buses", "branches", "generators"]},
        "hour": {"type": ["string", "null"], "description": "the EIA-930 hour (UTC, end of hour) the injections are for"},
        "inputs": {"type": "object", "additionalProperties": {"type": "object", "required": ["file"]}},
        "checks": {
            "type": "object",
            "required": list(CHECKS),
            "additionalProperties": False,
            "properties": {k: {
                "type": "object",
                "required": ["id", "name", "status", "bar", "value", "figures"],
                "properties": {
                    "id": {"const": k},
                    "status": {"enum": list(statuses(k))},
                    "value": {"type": ["number", "null"]},
                    "figures": {"type": "object"},
                    "reason": {"type": "string"},
                    "by_construction": {"type": "string", "description": "why this check passes by construction"},
                    "bar_detail": {"type": "string", "description": "the fine print of the shared bar"},
                },
            } for k in CHECKS},
        },
        "labels": {"type": "object", "required": ["label", "matched", "verified", "blocking"],
                   "properties": {"label": {"enum": list(LABELS)}}},
        "price_comparison": {"type": "boolean", "description": "false where the market's terms rule out comparing "
                                                               "model prices with its published ones (P1 refused)"},
        "label_meaning": {"type": "string", "description": "what the label means and does not mean"},
        "notice": {"type": "string", "description": "what the case is, printed with every result"},
        "publishable": {"type": "boolean", "description": "false once the file holds a figure derived from published "
                                                          "prices (P1); says nothing about whether the checks pass"},
        "local_only": {"type": "boolean", "description": "true when P1 ran on the user's machine"},
        "caveats": {"type": "array", "items": {"type": "string"}},
        "reproduce": {"type": "object", "description": "the command that measures this document again (`command`, "
                                                       "with placeholders for folders, `folders` saying what each "
                                                       "stands for, the input files by name: their sha256 are under "
                                                       "`inputs`)"},
    },
}


def check(cid: str, status: str, value: float | None = None, figures: dict | None = None, reason: str = "",
          source: str = "", by_construction: str = "", bar: str = "") -> dict:
    """One check's entry. `value` is the headline figure (a share, a ratio, a count); `figures` the rest;
    `by_construction` says why a pass is guaranteed by how the case or the check is built, when it is; `bar`
    replaces the shared bar text where the producer measures the check another way (and says how), and
    `BAR_DETAIL` adds the fine print of the shared bar."""
    if cid not in CHECKS:
        raise ValueError(f"unknown check {cid!r}: one of {', '.join(CHECKS)}")
    if status not in statuses(cid):
        raise ValueError(f"{cid}: status {status!r} must be one of {', '.join(statuses(cid))}")
    out = {"id": cid, "name": CHECKS[cid], "status": status, "bar": bar or BARS[cid],
           "value": None if value is None else float(value), "figures": dict(figures or {})}
    if not bar and cid in BAR_DETAIL:
        out["bar_detail"] = BAR_DETAIL[cid]
    if reason:
        out["reason"] = reason
    if source:
        out["source"] = source
    if by_construction:
        out["by_construction"] = by_construction
    return out


def not_measured(cid: str, reason: str) -> dict:
    return check(cid, "not_measured", reason=reason)


def labels(checks: dict[str, dict], price_comparison: bool = True) -> dict:
    """The label the statuses earn. Matched: every MATCHED check passes, S1 among them (N2 may be not_applicable,
    where no official figure exists: `counted_unmeasured` names it). Verified: Matched, S2, S3 and P1 pass (P1 over
    at least 24 hours, on the user's machine). With `price_comparison` False (a market whose terms rule it out) the
    most a case can be is "matched, not price-verified". `blocking` lists the checks in the way, in order: a check not
    measured blocks as much as one that fails. `by_construction` lists the passes the case's construction
    guarantees."""

    def ok(cid: str) -> bool:
        st = checks[cid]["status"]
        if cid == "N2":
            return st in ("pass", "not_applicable")
        return st == "pass"

    blocking_m = [c for c in MATCHED if not ok(c)]
    blocking_v = [c for c in VERIFIED if not ok(c)]
    matched = not blocking_m
    verified = not blocking_v and price_comparison
    label = ("verified" if verified else
             ("matched, not price-verified" if not price_comparison else "matched") if matched else "not matched")
    return {"label": label, "matched": matched,
            "verified": verified, "blocking": blocking_v,
            "counted_unmeasured": [c for c in CHECKS if checks[c]["status"] == "not_applicable"],
            "failing": [c for c in CHECKS if checks[c]["status"] == "fail"],
            "not_measured": [c for c in CHECKS if checks[c]["status"] == "not_measured"],
            "qualified": [f"{c}: {STATUS_TEXT[checks[c]['status']]}" for c in CHECKS
                          if checks[c]["status"] in STATUS_TEXT],
            "by_construction": [c for c in CHECKS if checks[c].get("by_construction")]}


def validate(doc: dict) -> list[str]:
    """What is wrong with a verification document (empty when it is well formed). Checks the structure, every status
    and reason, that the label follows from the statuses, and that a P1 result is never marked publishable."""
    errs: list[str] = []
    if not isinstance(doc, dict):
        return ["the document is not an object"]
    version = doc.get("schema_version")
    if version not in (1, SCHEMA_VERSION):
        return [f"schema_version {version!r}, expected {SCHEMA_VERSION} (or 1, a document written before it)"]
    for key in (JSON_SCHEMA["required"] if version == SCHEMA_VERSION else V1_REQUIRED):
        if key not in doc:
            errs.append(f"missing {key!r}")
    if errs:
        return errs
    for key in JSON_SCHEMA["properties"]["case"]["required"]:
        if key not in doc["case"]:
            errs.append(f"case: missing {key!r}")
    checks = doc["checks"]
    if not isinstance(checks, dict):
        return errs + ["checks is not an object"]
    if set(checks) != set(CHECKS):
        errs.append(f"checks: expected exactly {', '.join(CHECKS)}; got {', '.join(sorted(checks))}")
        return errs
    for cid, c in checks.items():
        for key in ("id", "name", "status", "bar", "value", "figures"):
            if key not in c:
                errs.append(f"{cid}: missing {key!r}")
        if c.get("id") != cid:
            errs.append(f"{cid}: id {c.get('id')!r}")
        st = c.get("status")
        if st in ONLY_FOR and ONLY_FOR[st] != cid:
            errs.append(f"{cid}: only {ONLY_FOR[st]} can be {st}")
            continue
        if st not in statuses(cid):
            errs.append(f"{cid}: status {st!r}")
            continue
        if st in NEEDS_REASON and not str(c.get("reason", "")).strip():
            errs.append(f"{cid}: a {st} check needs its reason")
        if st == "not_applicable" and cid != "N2":
            errs.append(f"{cid}: only N2 can be not_applicable")
        if st == COMPENSATED and not (c.get("figures") or {}).get("compensation"):
            errs.append(f"{cid}: {COMPENSATED} must say what was added (figures.compensation)")
        if st == "reported" and cid not in NO_BAR:
            errs.append(f"{cid}: has a bar, so it passes or fails, never just reported")
        if cid in NO_BAR and st in ("pass", "fail"):
            errs.append(f"{cid}: has no bar, so it is reported, never passed or failed")
        if st in ("pass", "fail", "reported", COMPENSATED) and c.get("value") is None and not c.get("figures"):
            errs.append(f"{cid}: a measured check needs its figure")
        v = c.get("value")
        if v is not None and not isinstance(v, (int, float)):
            errs.append(f"{cid}: value {v!r} is not a number")
    if not errs:
        want = labels(checks, doc.get("price_comparison", True) is not False)
        got = doc["labels"]
        for key in ("label", "matched", "verified", "blocking"):
            if got.get(key) != want[key]:
                errs.append(f"labels.{key} is {got.get(key)!r}; the statuses give {want[key]!r}")
        p1 = checks["P1"]["status"] != "not_measured"
        if p1 and doc.get("publishable") is not False:
            errs.append("a document with a P1 result must say publishable: false (published prices stay on the user's "
                        "machine)")
        if version == SCHEMA_VERSION:
            if p1 and doc.get("local_only") is not True:
                errs.append("a document with a P1 result must say local_only: true")
            if not str(doc.get("label_meaning", "")).startswith("Matched means"):
                errs.append("label_meaning must say what the label means and does not mean")
    return errs


__all__ = ["SCHEMA_VERSION", "CHECKS", "BARS", "MATCHED", "VERIFIED", "STATUSES", "COMPENSATED", "STATUS_TEXT",
           "JSON_SCHEMA", "MEANING", "P1_BAR", "S1_ANGLE_DEG", "check", "meaning", "not_measured", "labels", "validate"]
