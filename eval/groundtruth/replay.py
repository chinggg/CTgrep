#!/usr/bin/env python3
"""Compare compiler observations with the paper artifact's unmodified reference tables."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from ctgrep import unit
from ctgrep.toolchain import AnalysisError, prepare

HERE = Path(__file__).resolve().parent
SOURCES = HERE / "snippets"
ARCHS = {
    "X8664": ["-target", "x86_64-linux-gnu"],
    "X8632": ["-target", "i386-linux-gnu", "-m32", "-march=i386"],
    "AArch64": ["-target", "aarch64-linux-gnu"],
    "ARM": ["-target", "arm-linux-gnueabihf"],
    "RISCV": ["-target", "riscv64-linux-gnu"],
    "MIPS64": ["-target", "mips64-linux-gnu"],
    "MIPS32": ["-target", "mips-linux-gnu"],
    "MIPS32EL": ["-target", "mipsel-linux-gnu"],
}
LEVELS = ("O0", "O1", "O2", "O3", "Ofast", "Os", "Oz")
KINDS = ("cjump", "mmem")
VERSIONS = ("14", "18", "20")
CMOV = "--x86-cmov-converter-force-all"


def compiler(version: str, cpp: bool) -> str:
    name = "clang++" if cpp else "clang"
    return os.path.join(os.getenv("CTGREP_TOOLCHAIN_BIN", ""), f"{name}-{version}")


def sysroot():
    root = os.getenv("CTGREP_SYSROOT")
    return [f"--sysroot={root}"] if root else []


@dataclass(frozen=True)
class Case:
    version: str
    arch: str
    level: str
    snippet: str

    def flags(self) -> list[str]:
        flags = ["-std=c++20"] if self.snippet.endswith(".cpp") else []
        flags += [
            *sysroot(),
            *ARCHS[self.arch],
            "-Wno-implicit-function-declaration",
            "-Wno-incompatible-pointer-types",
            f"-{self.level}",
        ]
        if self.snippet.startswith("binsec-"):
            # The artifact overrides the target in every BINSEC matrix cell.
            flags += ["-mllvm", CMOV, "-target", "x86_64-linux-gnu"]
        return flags

    def unsupported(self, diagnostic: str) -> str | None:
        if (
            self.version == "14"
            and self.snippet.startswith("binsec-")
            and "Unknown command line argument" in diagnostic
            and CMOV in diagnostic
        ):
            return "Clang 14 lacks forced cmov conversion"
        if (
            self.snippet == "hacl-point_mul-x8664.c"
            and self.arch in {"X8632", "ARM", "MIPS32", "MIPS32EL"}
            and "__int128 is not supported on this target" in diagnostic
        ):
            return "Target lacks __int128"
        return None


def compile_case(case: Case):
    driver = compiler(case.version, case.snippet.endswith(".cpp"))
    try:
        findings, stats, _ = unit.analyze_unit(driver, case.flags(), (case.snippet, None), str(SOURCES))
    except AnalysisError as error:
        return case, None, case.unsupported(error.stderr), str(error)
    return case, findings, None, unit.totals(stats)


def verify_inputs():
    """Only measure recall against the archived inputs, including empty cells."""
    manifest = (HERE / "SHA256SUMS").read_text().splitlines()
    if len(manifest) != 44:
        raise ValueError("the reference manifest needs 19 sources, 24 tables and compiler_configs.json")
    for entry in manifest:
        expected_hash, name = entry.split("  ", 1)
        if hashlib.sha256((HERE / name).read_bytes()).hexdigest() != expected_hash:
            raise ValueError(f"{name} differs from artifact-sp27-v1.1")


def read_expected(path: Path) -> dict:
    rows = defaultdict(set)
    with path.open(newline="") as file:
        for row in csv.DictReader(file, delimiter="\t"):
            if row["type"] not in KINDS:
                continue
            levels = set(row["optimization"].split("|"))
            if not levels.issubset(LEVELS):
                raise ValueError(f"{path} contains unexpected levels {levels}")
            key = row["file"], int(row["line"]), int(row["col"]), row["type"]
            rows[key].update(levels)
    return dict(rows)


def expected(version: str, arch: str):
    return read_expected(HERE / "expected" / f"clang{version}" / f"badsnippets_levels_{arch}_unique.csv")


def compare(version, arch, kind, expected, actual):
    reference = {key: levels for key, levels in expected.items() if key[-1] == kind}
    extra = {key: levels for key, levels in actual.items() if key[-1] == kind and key not in reference}
    missed = [
        f"{key[0]}:{key[1]}:{key[2]} -{level}"
        for key, levels in sorted(reference.items())
        for level in sorted(levels - actual.get(key, set()))
    ]
    added_pairs = [
        f"{key[0]}:{key[1]}:{key[2]} -{level}"
        for key, levels in sorted(actual.items())
        if key[-1] == kind
        for level in sorted(levels - reference.get(key, set()))
    ]
    pairs = sum(map(len, reference.values()))
    return dict(
        clang=version,
        target=arch,
        kind=kind,
        expected=len(reference),
        found=sum(key in actual for key in reference),
        pairs=pairs,
        pairs_found=pairs - len(missed),
        missed=missed,
        added_pairs=added_pairs,
        added=[
            f"{key[0]}:{key[1]}:{key[2]} [{'|'.join(sorted(levels))}]"
            for key, levels in sorted(extra.items())
        ],
    )


def additional_sites(references, observed):
    """Report source coordinates once, even if several targets expose them."""
    extra = defaultdict(list)
    for (version, arch), reference in references.items():
        for key, levels in observed[version, arch].items():
            if key not in reference:
                extra[key[:3]].append(dict(clang=version, target=arch, kind=key[3], levels=sorted(levels)))
    return [
        dict(
            file=file,
            line=line,
            column=column,
            occurrences=sorted(rows, key=lambda r: (r["clang"], r["target"], r["kind"])),
        )
        for (file, line, column), rows in sorted(extra.items())
    ]


def replay(versions, jobs):
    verify_inputs()
    snippets = sorted(p.name for p in SOURCES.iterdir() if p.suffix in {".c", ".cpp"})
    if len(snippets) != 19:
        raise ValueError("the ground-truth directory must contain all 19 snippets")
    references = {(v, a): expected(v, a) for v in versions for a in ARCHS}
    drivers = {}
    for version in versions:
        for cpp in (False, True):
            name = compiler(version, cpp)
            tool = prepare(name)
            if tool.family != "clang" or str(tool.major) != version:
                raise AnalysisError(f"{name} must be Clang {version}, got {tool.version}")
            drivers[Path(name).name] = tool.version
    cases = [Case(v, a, level, s) for v, a in references for level in LEVELS for s in snippets]
    found = defaultdict(lambda: defaultdict(set))
    totals, unsupported = Counter(), Counter()
    errors = []
    with ThreadPoolExecutor(jobs) as pool:
        for case, findings, reason, info in pool.map(compile_case, cases):
            if reason:
                unsupported[reason] += 1
            elif findings is None:
                errors.append({**vars(case), "error": info})
            else:
                totals.update(info)
                for f in findings:
                    found[case.version, case.arch][Path(f.file).name, f.line, f.column, f.kind].add(
                        case.level
                    )
    summary = [
        compare(v, a, kind, ref, found[v, a]) for (v, a), ref in references.items() for kind in KINDS
    ]
    results = defaultdict(Counter)
    for row in summary:
        counts = results[row["kind"]]
        counts.update({key: row[key] for key in ("expected", "found", "pairs", "pairs_found")})
        counts.update(added=len(row["added"]), added_pairs=len(row["added_pairs"]))
    return dict(
        compilers=drivers,
        attempted=len(cases),
        compiled=len(cases) - sum(unsupported.values()) - len(errors),
        unsupported=unsupported,
        errors=errors,
        results=results,
        totals=totals,
        additional_sites=additional_sites(references, found),
        summary=summary,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--jobs", "-j", type=int, default=min(8, os.cpu_count() or 1))
    parser.add_argument("--versions", nargs="+", choices=VERSIONS, default=VERSIONS)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        data = replay(args.versions, args.jobs)
    except (OSError, AnalysisError, ValueError, KeyError) as error:
        print(f"Cannot run the replay. {error}", file=sys.stderr)
        return 2
    (args.out / "summary.json").write_text(json.dumps(data, indent=2) + "\n")
    for kind, counts in data["results"].items():
        print(
            f"{kind}  {counts['found']}/{counts['expected']} positions, "
            f"{counts['pairs_found']}/{counts['pairs']} position and level pairs, "
            f"{counts['added']} additional positions, {counts['added_pairs']} additional pairs"
        )
    print(f"{len(data['additional_sites'])} distinct source coordinates across additional positions")
    print(f"{data['compiled']}/{data['attempted']} compiled, {len(data['errors'])} unexpected failures")
    for reason, count in data["unsupported"].items():
        print(f"  {count} unsupported  {reason}")
    if data["errors"]:
        print(data["errors"][0], file=sys.stderr)
        return 2
    return int(any(row["missed"] for row in data["summary"]))


if __name__ == "__main__":
    sys.exit(main())
