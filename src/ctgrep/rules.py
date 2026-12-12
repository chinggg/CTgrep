"""Both compilers emit the same facts. Decide what warrants review here."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import NamedTuple


class Location(NamedTuple):
    file: str
    line: int
    column: int

    @classmethod
    def read(cls, site: list, cwd: str) -> Location:
        path, line, col = site[:3]
        return cls(os.path.normpath(os.path.join(cwd, path)) if path else "", line, col)


class SourceView:
    """A translation-unit-wide view includes the origins of inlined functions."""

    rank = {"other": 0, "select": 1, "control": 2}

    def __init__(self, events: list[dict], cwd: str):
        self.parameters: dict[tuple[str, Location], int] = {}
        self.sites: dict[Location, str] = {}
        self.lines: dict[tuple[str, int], str] = {}
        for event in events:
            for site in event.get("source", ()):
                location = Location.read(site, cwd)
                if location.line and location.file:
                    if len(site) > 4:
                        self.parameters[event["function"], location] = site[4]
                    self._mark(self.sites, location, site[3])
                    self._mark(self.lines, location[:2], site[3])

    def _mark(self, table, key, role: str):
        if key not in table or self.rank[role] > self.rank[table[key]]:
            table[key] = role

    def classify(self, location: Location) -> str | None:
        return self.sites.get(location) or self.lines.get(location[:2])


@dataclass
class Finding:
    kind: str
    function: str
    file: str
    line: int
    column: int
    basis: str
    instruction: str
    select: list | None = None
    predicate: dict[str, int] | None = None

    def to_json(self) -> dict:
        return asdict(self)


@dataclass
class Stats:
    function: str
    branches: int = 0
    source: int = 0
    guards: int = 0
    unlocated: int = 0
    findings: int = 0


def analyze(events: list[dict], cwd: str) -> tuple[list[Finding], list[Stats]]:
    """Compare located machine decisions with the early IR at their origin.

    Branch statistics count instructions. Findings count source sites so
    unrolling a loop does not generate repeated diagnostics.
    """
    view = SourceView(events, cwd)
    findings: list[Finding] = []
    stats: list[Stats] = []
    for event in events:
        if "code" not in event:
            continue
        st = Stats(event["function"])
        sites: dict[tuple[str, Location, Location | None], Finding] = {}
        for decision in event["code"]:
            loc = Location.read(decision["at"], cwd)
            role = view.classify(loc)
            instruction = decision["instruction"]
            if "select" in decision:
                origin = Location.read(decision["select"], cwd)
                if role and view.classify(origin) == "other":
                    select = [*origin, decision["select"][3]]
                    sites["mmem", loc, origin] = Finding(
                        "mmem", st.function, *loc, "arithmetic", instruction, select
                    )
            else:
                st.branches += 1
                if decision.get("guard"):
                    st.guards += 1
                elif not role:
                    st.unlocated += 1
                elif role == "control":
                    early = view.parameters.get((st.function, loc))
                    late = decision.get("parameter")
                    if early and late and early != late:
                        sites["cjump", loc, None] = Finding(
                            "cjump",
                            st.function,
                            *loc,
                            "predicate",
                            instruction,
                            predicate={"source_parameter": early, "machine_parameter": late},
                        )
                    else:
                        st.source += 1
                else:
                    basis = "select" if role == "select" else "arithmetic"
                    sites["cjump", loc, None] = Finding("cjump", st.function, *loc, basis, instruction)
        st.findings = len(sites)
        findings.extend(sites.values())
        stats.append(st)
    return findings, stats
