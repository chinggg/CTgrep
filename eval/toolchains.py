#!/usr/bin/env python3
"""Check C and C++ observers on local compiler installations without a linker or sysroot."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from ctgrep.build import cxx_for
from ctgrep.compile import observe
from ctgrep.rules import analyze
from ctgrep.toolchain import AnalysisError, prepare
from ctgrep.unit import LEVELS, analyze_unit, totals

PROBE = "int f(int i, volatile int *p) { if (i) return *p; return 0; }\n"
STACK = "extern void use(void*); void f(void) { char buf[64]; use(buf); }\n"
COPY = "void f(void *d, const void *s, unsigned n) {\n  __builtin_memcpy(d, s, n);\n}\n"
DIVIDE = "unsigned long long divide(unsigned long long x, unsigned long long y) {\n  return x / y;\n}\n"
CHOOSE = """int choose(int x, int b, int c) {
  return (x & -!!c) | (b & ~-!!c);
}
"""
DECLARATION = "extern int f(void);\n"
MERGED = Path(__file__).parents[1] / "tests" / "data" / "select-merged-into-public-if.c"
MASK = Path(__file__).with_name("groundtruth") / "snippets" / "binsec-sort2_multiplex-x8664.c"


def cases(tool, cpp):
    quiet = [set()]
    for level in LEVELS:
        if level != "Oz":
            yield "source condition", PROBE, [f"-{level}"], quiet
    for level in ("-O0", "-O1", "-O2"):
        yield "stack guard", STACK, [level, "-fstack-protector-all"], quiet
    yield "empty unit", DECLARATION, ["-O2"], quiet
    if not tool.target.startswith("x86_64"):
        return
    if tool.family == "gcc":
        yield "inline copy", COPY, ["-O3", "-minline-all-stringops"], [{("cjump", 2, 19 if cpp else 3)}]
        return
    # The x86-64 division fast path was absent in LLVM 10. The i386
    # lowering of a mask gives every tested version a positive control.
    division = quiet if tool.major == 10 else [{("cjump", 2, 12)}]
    yield "division fast path", DIVIDE, ["-O2"], division
    yield "i386 mask", CHOOSE, ["-O2", "-m32", "-march=i386"], [{("cjump", 2, 21)}]
    if tool.major >= 15:
        flags = ["-O2", "-mllvm", "--x86-cmov-converter-force-all"]
        # The same expression has two recorded lowerings, depending on LLVM.
        alternatives = [{("cjump", 4, 17), ("cjump", 5, 17)}, {("mmem", 5, 27)}]
        yield "converted select", MASK.read_text(), flags, alternatives
        # The merged predicate inherits a location from the existing branch.
        # Clang 20 changed its column from the beginning of the test to the comparison.
        merged = [*flags, "-ffreestanding"]
        yield "merged predicate", MERGED.read_text(), merged, [{("cjump", 13, 7)}, {("cjump", 13, 11)}]
        yield "protected predicate", MERGED.read_text(), [*merged, "-DBARRIER"], quiet


def check(driver, cpp, trace):
    tool = prepare(driver)
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / ("probe.cpp" if cpp else "probe.c")
        prefix = ["-fexperimental-new-pass-manager"] if tool.family == "clang" and tool.major <= 12 else []
        for label, code, flags, expected in cases(tool, cpp):
            source.write_text(code)
            flags = prefix + flags
            args = driver, flags, (source.name, None), work
            findings, stats, target = analyze_unit(*args)
            sites = {(f.kind, f.line, f.column) for f in findings}
            ok = sites in expected
            if label == "empty unit":
                ok &= not stats
            else:
                ok &= bool(stats)
            if code == PROBE and flags[-1] == "-O1":
                ok &= any(s.branches for s in stats)
            replay = None
            if trace:
                observed = observe(*args, trace=True, explain=True)
                phases = {e["phase"] for e in observed.events if "phase" in e}
                expected_phase = "machine code" if tool.family == "clang" else "RTL"
                replay = (
                    observed.target == target
                    and analyze(observed.events, work) == (findings, stats)
                    and (not stats or expected_phase in phases)
                )
                ok &= replay
            yield dict(
                case=label,
                trace_matches=replay,
                driver=driver,
                compiler=tool.version,
                target=target,
                flags=flags,
                passed=ok,
                sites=sorted(sites),
                totals=totals(stats),
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("drivers", nargs="+", help="C drivers, for example clang-18 gcc-13")
    parser.add_argument("--out", type=Path, help="save details as JSON")
    parser.add_argument(
        "--trace", action="store_true", help="repeat probes with tracing and listings enabled"
    )
    args = parser.parse_args()
    results, errors = [], []
    for cc in args.drivers:
        for driver, cpp in [(cc, False), (cxx_for(cc), True)]:
            try:
                for result in check(driver, cpp, args.trace):
                    results.append(result)
                    if not result["passed"]:
                        print(f"Mismatch in {result}", file=sys.stderr)
            except (OSError, AnalysisError) as error:
                print(f"{driver}  {error}", file=sys.stderr)
                errors.append({"driver": driver, "error": str(error)})
    passed = sum(row["passed"] for row in results)
    print(f"{passed}/{len(results)} probes passed, {len(errors)} compiler errors")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(dict(results=results, errors=errors), indent=2) + "\n")
    return 2 if errors else int(passed != len(results))


if __name__ == "__main__":
    sys.exit(main())
