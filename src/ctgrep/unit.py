"""One analysis job is one translation unit under one set of compiler flags."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import rules
from .compile import observe
from .flags import PAIRED
from .toolchain import AnalysisError, prepare

LEVELS = ("O0", "O1", "O2", "O3", "Og", "Os", "Oz", "Ofast")


def optimization_option(flags: tuple[str, ...]) -> str | None:
    """Expose just the last standard driver optimization switch in a public report."""
    option = None
    args = iter(flags)
    for flag in args:
        if flag in PAIRED:
            next(args, None)
        elif flag == "-O" or (flag.startswith("-O") and flag[1:] in LEVELS):
            option = flag
    return option


def analyze_unit(compiler: str, flags: list[str], source: tuple[str, str | None], cwd: str):
    """Small public entry point used by the paper replay."""
    result = observe(compiler, flags, source, cwd)
    findings, stats = rules.analyze(result.events, cwd)
    return findings, stats, result.target


def totals(stats: list[rules.Stats]) -> dict:
    keys = ("branches", "source", "guards", "unlocated", "findings")
    return {k: sum(getattr(s, k) for s in stats) for k in keys} | {"functions": len(stats)}


@dataclass(frozen=True)
class Job:
    compiler: str
    cwd: str
    source: str
    language: str | None
    flags: tuple[str, ...]
    variant: str = "build"

    @property
    def key(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self)).encode()).hexdigest()[:24]

    def at_level(self, level: str) -> Job:
        # The last -O wins. Keep earlier arguments, including option values
        # beginning with -O (e.g. arguments passed to a plugin).
        return replace(self, flags=(*self.flags, f"-{level}"), variant=level)

    @classmethod
    def from_record(cls, record: dict) -> Job:
        return cls(
            record["compiler"],
            record["cwd"],
            record["input"],
            record["language"],
            tuple(record["flags"]),
            record["variant"],
        )

    def observe(self, **kwargs):
        return observe(self.compiler, list(self.flags), (self.source, self.language), self.cwd, **kwargs)

    def analyze(self, timeout: int) -> dict:
        start = time.monotonic()
        path = Path(self.cwd) / self.source
        rec = asdict(self) | {
            "input": self.source,
            "optimization": optimization_option(self.flags),
            "source": str(path.resolve()),
            "findings": [],
            "functions": [],
            "totals": {},
        }
        try:
            tool = prepare(self.compiler)
            rec.update(compiler_version=tool.version, family=tool.family, major=tool.major)
            rec["digest"] = hashlib.sha256(path.read_bytes()).hexdigest()
            result = self.observe(timeout=timeout)
            findings, stats = rules.analyze(result.events, self.cwd)
            rec.update(
                target=result.target,
                findings=[f.to_json() for f in findings],
                functions=[asdict(s) for s in stats if s.findings or s.unlocated],
                totals=totals(stats),
            )
        except (AnalysisError, OSError, ValueError, KeyError) as error:
            rec["error"] = {"message": str(error), "stderr": getattr(error, "stderr", "")}
        rec["seconds"] = round(time.monotonic() - start, 3)
        return rec
