"""Localize a change with typed pass observations, independently of CI policy."""

from __future__ import annotations

from .compile import observe
from .rules import Location, analyze
from .toolchain import AnalysisError, prepare


def trace(compiler, flags, source, cwd, wanted, *, timeout=120, expected=None) -> list[list[dict]]:
    result = observe(compiler, flags, source, cwd, trace=True, timeout=timeout)
    if expected is not None:
        findings, _ = analyze(result.events, cwd)
        if [f.to_json() for f in findings] != expected:
            raise AnalysisError(
                "the trace did not reproduce the scan findings. Check the build and rescan."
            )
    traces: list[list[dict]] = [[] for _ in wanted]
    state: list[dict[str, list[str]]] = [{} for _ in wanted]
    origins: dict[Location, set[str]] = {}
    for event in result.events:
        for site in event.get("source", ()):
            origins.setdefault(Location.read(site, cwd), set()).add(event["function"])
    for event in result.events:
        if "decisions" not in event:
            continue
        phase, fn = event["phase"], event["function"]
        decisions: dict[Location, set[str]] = {}
        for site, word in event["decisions"]:
            decisions.setdefault(Location.read(site, cwd), set()).add(word)
        for i, (function, file, line, col) in enumerate(wanted):
            where = Location(file, line, col)
            # Before inlining, the transformation can occur in the callee.
            early = phase in {"IR", "GIMPLE"}
            if fn != function and (not early or fn not in origins.get(where, ())):
                continue
            if early and ("machine code" in state[i] or "RTL" in state[i]):
                continue
            now = sorted(decisions.get(where, set()))
            previous = state[i].get(phase)
            state[i][phase] = now
            if previous == now or (not now and not traces[i]):
                continue
            step = {"pass": event["pass"], "level": phase, "now": now}
            if event.get("before"):
                step["before"] = True
            traces[i].append(step)
    return traces


def introducing_step(steps: list[dict], kind: str) -> dict | None:
    """Start of the last uninterrupted run of the decision, if still present."""
    answer = None
    active = False
    for step in steps:
        if kind == "cjump":
            present = any(s == "conditional branch" or s.startswith("branch ") for s in step["now"])
        else:
            present = any(s == "select" or s.startswith("select ") for s in step["now"])
        if present and not active:
            answer = None if step.get("before") else step
        active = present
    return answer if active else None


def introduced_by(steps: list[dict], kind: str) -> str | None:
    step = introducing_step(steps, kind)
    return step["pass"] if step else None


def bisect(compiler, flags, source, cwd, kind, file, line, column, *, function=None):
    """Find an adjacent off/on transition, not necessarily a unique cause."""
    if prepare(compiler).family != "clang":
        raise AnalysisError("optimization bisection requires Clang")

    def trial(limit):
        result = observe(compiler, flags, source, cwd, bisect_limit=limit)
        findings, _ = analyze(result.events, cwd)
        hit = any(
            (f.kind, f.file, f.line, f.column) == (kind, file, line, column)
            and (not function or f.function == function)
            for f in findings
        )
        names = [
            text.partition(") ")[2].split(" on ")[0]
            for text in result.diagnostics.splitlines()
            if text.startswith("BISECT: running pass (")
        ]
        return hit, names

    reproduced, passes = trial(-1)
    if not reproduced or not passes:
        raise AnalysisError("opt-bisect did not reproduce the finding or reported no optional passes")
    if trial(0)[0]:
        return None
    low, high = 0, len(passes)
    while high - low > 1:
        middle = (low + high) // 2
        if trial(middle)[0]:
            high = middle
        else:
            low = middle
    present, names = trial(high)
    if not present or len(names) != high:
        raise AnalysisError("opt-bisect transition could not be verified")
    return names[-1]
