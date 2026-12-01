"""The import report every importer returns next to its case: what was read, what was skipped, and why.

Warnings and skips aggregate by key, so a 50,000-record file with one recurring oddity yields one line with a
count and a few examples, not 50,000 lines.
"""
from __future__ import annotations

from dataclasses import dataclass, field

EXAMPLES = 3


@dataclass
class ImportReport:
    format: str  # "psse-raw", "psse-con", "psse-mon", "psse-sub", "cgmes", "matpower", "aux"
    version: str | None = None
    files: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)  # records read, by record type
    warnings: list[dict] = field(default_factory=list)  # {"key", "message", "count", "examples"}
    skipped: list[dict] = field(default_factory=list)  # {"record", "reason", "count", "examples"}
    notes: list[str] = field(default_factory=list)

    def count(self, record: str, n: int = 1) -> None:
        self.counts[record] = self.counts.get(record, 0) + n

    def warn(self, message: str, key: str | None = None, example: str | None = None) -> None:
        """Record a warning. Warnings sharing `key` (default: the message) fold into one entry with a count."""
        key = key or message
        for w in self.warnings:
            if w["key"] == key:
                w["count"] += 1
                if example is not None and len(w["examples"]) < EXAMPLES:
                    w["examples"].append(example)
                return
        self.warnings.append({"key": key, "message": message, "count": 1,
                              "examples": [] if example is None else [example]})

    def skip(self, record: str, reason: str, n: int = 1, example: str | None = None) -> None:
        """Record `n` skipped records of one type for one reason."""
        for s in self.skipped:
            if s["record"] == record and s["reason"] == reason:
                s["count"] += n
                if example is not None and len(s["examples"]) < EXAMPLES:
                    s["examples"].append(example)
                return
        self.skipped.append({"record": record, "reason": reason, "count": n,
                             "examples": [] if example is None else [example]})

    def merge(self, other: "ImportReport") -> None:
        """Fold a companion file's report (contingencies, costs, coordinates) into this one."""
        self.files += [f for f in other.files if f not in self.files]
        for k, v in other.counts.items():
            self.count(f"{other.format}:{k}" if k in self.counts else k, v)
        for w in other.warnings:
            key = f"{other.format}:{w['key']}"
            mine = next((x for x in self.warnings if x["key"] == key), None)
            if mine is None:
                self.warnings.append({**w, "key": key, "examples": list(w["examples"])})
            else:
                mine["count"] += w["count"]
                mine["examples"] = (mine["examples"] + w["examples"])[:EXAMPLES]
        for s in other.skipped:
            self.skip(s["record"], s["reason"], s["count"])
            for e in s["examples"]:
                mine = next(x for x in self.skipped if x["record"] == s["record"] and x["reason"] == s["reason"])
                if len(mine["examples"]) < EXAMPLES:
                    mine["examples"].append(e)
        self.notes += other.notes

    def as_dict(self) -> dict:
        return {"format": self.format, "version": self.version, "files": self.files, "counts": self.counts,
                "warnings": [{k: w[k] for k in ("message", "count", "examples")} for w in self.warnings],
                "skipped": self.skipped, "notes": self.notes}
