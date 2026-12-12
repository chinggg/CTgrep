#!/usr/bin/env python3
"""Replay the 19 Appendix A examples with the saved language, target and compiler options."""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from pathlib import Path

from replay import ARCHS, HERE, SOURCES, VERSIONS, compiler, expected, sysroot, verify_inputs

from ctgrep.toolchain import AnalysisError, prepare
from ctgrep.unit import analyze_unit


def references():
    sites = set()
    for version in VERSIONS:
        for arch in ARCHS:
            sites.update(expected(version, arch))
    # Clang 15 was only used in the original examples. Two of its examples
    # have no matching entries in the Clang 14, 18 and 20 tables. Pin the
    # multiplication in precompute and the table-selection macro in point_mul.
    sites.add(("botan-key_schedule-riscv64.cpp", 7, 22, "cjump"))
    sites.add(("hacl-point_mul-x8664.c", 130, 5, "cjump"))
    return sites


def check(config, sites, releases):
    version = config["compiler_name"].split()[-1]
    major = version.split(".")[0]
    cpp = config["language"] == "c++"
    if releases:
        driver = releases / version / "bin" / ("clang++" if cpp else "clang")
    else:
        driver = compiler(major, cpp)
    tool = prepare(str(driver))
    if tool.family != "clang" or str(tool.major) != major:
        raise AnalysisError(f"{driver} must be Clang {major}, got {tool.version}")
    exact = tool.llvm_version == version and bool(
        re.search(rf"\bversion {re.escape(version)}\b", tool.version)
    )
    if releases and not exact:
        raise AnalysisError(
            f"expected Clang and LLVM {version}, got {tool.version} and LLVM {tool.llvm_version}"
        )
    flags = shlex.split(config["target_options"]) + shlex.split(config["options"]) + sysroot()
    snippet = config["snippet"]
    kind = "mmem" if snippet == "bearssl-modpow_opt-x8664.c" else "cjump"
    findings, _, target = analyze_unit(str(driver), flags, (snippet, config["language"]), str(SOURCES))
    locations = [(Path(f.file).name, f.line, f.column, f.kind) for f in findings]
    matches = [loc for loc in locations if loc in sites and loc[0] == snippet and loc[-1] == kind]
    return dict(
        snippet=snippet,
        kind=kind,
        requested=version,
        compiler=tool.version,
        llvm=tool.llvm_version,
        exact_version=exact,
        flags=flags,
        target=target,
        matched=matches,
        observed=locations,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--releases", type=Path, help="require exact releases under DIR/X.Y.Z/bin")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        verify_inputs()
    except (OSError, ValueError) as error:
        parser.error(str(error))
    configs = json.loads((HERE / "compiler_configs.json").read_text())
    if len({c["snippet"] for c in configs}) != 19 or len(configs) != 19:
        parser.error("compiler_configs.json must contain one entry per Appendix A snippet")
    sites = references()
    results = []
    errors = []
    for config in configs:
        try:
            row = check(config, sites, args.releases)
        except (AnalysisError, OSError) as exc:
            errors.append({"snippet": config["snippet"], "error": str(exc)})
            print(f"{config['snippet']}  {exc}", file=sys.stderr)
            continue
        results.append(row)
        print(f"{row['snippet']:55} {row['kind']}  {'match' if row['matched'] else 'MISSED'}")
    matched = sum(bool(row["matched"]) for row in results)
    exact = sum(row["exact_version"] for row in results)
    data = dict(matched=matched, exact_versions=exact, errors=errors, examples=results)
    (args.out / "original.json").write_text(json.dumps(data, indent=2) + "\n")
    print(f"{matched}/19 examples matched, {exact}/19 exact compiler versions, {len(errors)} errors")
    return 2 if errors else int(matched != 19)


if __name__ == "__main__":
    sys.exit(main())
