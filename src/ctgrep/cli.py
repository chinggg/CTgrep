"""Command-line entry point. All analysis commands use the same exit policy."""

from __future__ import annotations

import argparse
import os
import shlex
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__, build, compile, inspect, passes, report, workflow
from .match import build_label
from .toolchain import AnalysisError
from .unit import LEVELS

SCAN_DIR = Path("ctgrep-scan")
DIFF_DIR = Path("ctgrep-diff")


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def _jobs(parser):
    parser.add_argument(
        "-j",
        "--jobs",
        type=positive,
        default=min(8, os.cpu_count() or 1),
        help="parallel analysis jobs (default up to 8)",
    )


def _build_options(parser, *, ci=False):
    output = "ctgrep-out" if ci else f"{SCAN_DIR}, {DIFF_DIR} with --baseline"
    parser.add_argument(
        "-C",
        "--directory",
        "--repo",
        type=Path,
        default=Path("."),
        help="project root (default current directory)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("ctgrep-out") if ci else None,
        help=f"report directory (default {output})",
    )
    overrides = parser.add_argument_group("Build overrides")
    inputs = overrides.add_mutually_exclusive_group()
    inputs.add_argument(
        "--compdb", metavar="PATH", help="select a compilation database or Ninja build directory"
    )
    inputs.add_argument(
        "--file", metavar="PATH", help="one source file relative to -C, pass compiler flags after --"
    )
    overrides.add_argument(
        "--configure", metavar="CMD", help="shell command before collecting compile commands"
    )
    overrides.add_argument(
        "--build", metavar="CMD", help="shell build command (or pass the original command after --)"
    )
    overrides.add_argument("--cc", help="override the project's C compiler")
    overrides.add_argument("--cxx", help="override the C++ compiler (inferred with --cc)")
    analysis = parser.add_argument_group("Analysis and reports")
    analysis.add_argument(
        "--levels",
        metavar="LEVEL",
        nargs="+",
        choices=LEVELS,
        help="also check these levels (" + " ".join(LEVELS) + ")",
    )
    analysis.add_argument(
        "--timeout", type=positive, default=900, help="seconds per build or configure step (default 900)"
    )
    analysis.add_argument(
        "--unit-timeout", type=positive, default=120, help="seconds per compiler invocation (default 120)"
    )
    analysis.add_argument(
        "--fail-on", choices=("new", "never"), help="default new when comparing, never for a first scan"
    )
    analysis.add_argument(
        "--limit",
        type=positive,
        default=25,
        help="display up to this many sites (default 25, all in JSON and SARIF)",
    )
    analysis.add_argument(
        "--trace",
        action=argparse.BooleanOptionalAction,
        default=ci,
        help=f"include compiler pass history in the report (default {'on' if ci else 'off'})",
    )
    _jobs(analysis)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ctgrep",
        usage="%(prog)s COMMAND [OPTIONS]",
        description="Review compiler changes to constant-time C and C++ code.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples
  ctgrep scan
  ctgrep trace
  ctgrep scan -- make -j4
  ctgrep ci
  ctgrep help scan""",
    )
    p.add_argument("--version", action="version", version=f"ctgrep {__version__}")
    commands = p.add_subparsers(
        title="commands",
        dest="cmd",
        required=True,
        prog=p.prog,
        metavar="COMMAND",
        help="use 'ctgrep COMMAND --help' for all options",
    )
    scan = commands.add_parser(
        "scan",
        usage="%(prog)s [options] [-- COMMAND [ARG ...]]",
        help="check the current project or one file",
        description="Use a compilation database or Ninja build if present. Otherwise build the project.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples
  ctgrep scan
  ctgrep scan -- make -j4 library
  ctgrep scan --file src/field.c -- -O2
  ctgrep scan --baseline previous/inventory.json

Run ctgrep trace after a scan to see the compiler passes for each finding.""",
    )
    _build_options(scan)
    scan.add_argument(
        "--baseline",
        type=Path,
        help="previous scan directory or inventory.json, relative to the calling directory",
    )
    ci = commands.add_parser(
        "ci",
        usage="%(prog)s [--base REF] [options] [-- COMMAND [ARG ...]]",
        help="compare two Git commits for new findings",
        description="Compare two fresh builds. Use the project's default build or pass a command after --.",
        epilog="For example, ctgrep ci --base origin/main -- make -j4 library.",
    )
    _build_options(ci, ci=True)
    ci.add_argument("--base", help="base revision (default CI event base or the head's first parent)")
    ci.add_argument("--head", default="HEAD", help="candidate revision (default HEAD)")
    ci.set_defaults(baseline=None)
    trace = commands.add_parser(
        "trace",
        help="follow findings through compiler passes",
        description="Replay a local scan and show when each reported decision changed.",
        epilog="For example, ctgrep trace --at src/field.c:42 --json passes.json",
    )
    explain = commands.add_parser(
        "explain",
        help="show annotated machine instructions",
        description="Show the functions with findings in a local scan, or inspect a single record.",
        epilog="For example, ctgrep explain --function unpack",
    )
    location = f"scan or record (uses {SCAN_DIR} or {DIFF_DIR})"
    trace.add_argument("records", type=Path, nargs="*", metavar="PATH", help=location)
    explain.add_argument("record", type=Path, nargs="?", metavar="PATH", help=location)
    for sub in (trace, explain):
        sub.add_argument("--at", metavar="LOCATION", help="filter by file:line or file:line:column")
    trace.add_argument("--bisect", action="store_true", help="also check LLVM's optional pass transition")
    trace.add_argument("--json", metavar="FILE", type=Path, help="save the full trace as a JSON array")
    _jobs(trace)
    explain.add_argument("--function", metavar="SYMBOL", help="show only this machine function")
    doctor = commands.add_parser(
        "doctor",
        help="test the compiler and development headers",
        description="Build the compiler plugin and test it on a small program.",
    )
    doctor.add_argument("--cc", default=os.environ.get("CC", "cc"), help="C compiler (default $CC or cc)")
    doctor.add_argument("--cxx", help="also check a C++ compiler")
    help_cmd = commands.add_parser("help", help="show help for a command")
    help_cmd.add_argument("topic", choices=commands.choices, nargs="?", help="command to describe")
    help_cmd.set_defaults(topics=commands.choices)
    return p


def _default_scan(command: str) -> Path:
    available = [d for d in (SCAN_DIR, DIFF_DIR) if d.is_dir()]
    if len(available) == 1:
        return available[0]
    if available:
        raise AnalysisError(
            f"Found two local scans. Choose 'ctgrep {command} {SCAN_DIR}' or 'ctgrep {command} {DIFF_DIR}'."
        )
    raise AnalysisError(
        f"No local scan found. Run 'ctgrep scan' first or use 'ctgrep {command} PATH' "
        "with the output directory from a local scan."
    )


def _show_passes(row: dict):
    if reason := row.get("trace_error"):
        print(f"  Trace unavailable. {reason}", file=sys.stderr)
        return
    if not row["passes"]:
        print("  No pass observations at this location.")
        return
    origin = passes.introducing_step(row["passes"], row["kind"])
    for step in row["passes"]:
        name = ("before " if step.get("before") else "") + step["pass"]
        print(f"  {name}" + ("  <== introduced here" if step is origin else ""))
        print(f"    {step['level']}  {', '.join(step['now']) or 'gone'}")


def _trace(args) -> int:
    paths = args.records or [_default_scan("trace")]
    groups = (group for path in paths for group in inspect.local_findings(path, args.at))
    results = []
    with ThreadPoolExecutor(args.jobs) as pool:
        for rows in pool.map(lambda group: inspect.trace_record(*group, bisect=args.bisect), groups):
            for row in rows:
                results.append(row)
                print(
                    f"{row['file']}:{row['line']}:{row['column']}  {row['kind']}  "
                    f"{row['function']} [{build_label(row)}]"
                )
                _show_passes(row)
                if args.bisect:
                    print(f"  Optional pass transition  {row['needs'] or 'already present at limit 0'}")
    if not results:
        if args.at:
            raise AnalysisError(f"no findings at {args.at}")
        print("No findings to trace.", file=sys.stderr)
    if args.json:
        report.save(args.json, results)
    return 0


def _run(args, flags: list[str]) -> int:
    if args.cmd == "doctor":
        for name, cpp in [(args.cc, False), (args.cxx, True)]:
            if name:
                tool = compile.check(name, cxx=cpp)
                llvm = f"  LLVM {tool.llvm_version}" if tool.llvm_version else ""
                print(f"OK  {name}  {tool.version}{llvm}  {tool.target}\n    {tool.plugin}")
        return 0
    if args.cmd == "trace":
        return _trace(args)
    if args.cmd == "explain":
        inspect.explain(args.record or _default_scan("explain"), args.function, args.at)
        return 0
    if args.cmd == "scan" and args.output is None:
        args.output = DIFF_DIR if args.baseline else SCAN_DIR
    if args.file and (args.build or args.configure):
        raise AnalysisError("--file cannot be combined with --configure or --build")
    plan = build.Plan(
        cc=args.cc,
        cxx=args.cxx,
        configure=args.configure,
        build=args.build,
        compdb=args.compdb,
        file=args.file,
        flags=flags,
        jobs=args.jobs,
        levels=args.levels or [],
        timeout=args.timeout,
        unit_timeout=args.unit_timeout,
    )
    data = workflow.ci(args, plan) if args.cmd == "ci" else workflow.scan(args, plan)
    units = "compilation" if data["units"] == 1 else "compilations"
    sites = "site" if len(data["new"]) == 1 else "sites"
    print(
        f"CTgrep {data['status']}  {data['units']} {units}, {len(data['new'])} {sites} to review, "
        f"{data['known']} known, {len(data['incomplete'])} incomplete"
    )
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for line in report.github_annotations(data, args.limit):
            print(line)
        return data["exit_code"]
    for message in data["build_failures"][: args.limit]:
        print(f"ctgrep: {message}", file=sys.stderr)
    for f in data["new"][: args.limit]:
        origin = f"  {f['introduced_by']}" if args.cmd == "ci" and f.get("introduced_by") else ""
        print(
            f"{f['file']}:{f['line']}:{f['column']}  {f['kind']}  {f['function']} [{build_label(f)}]  "
            f"{f['instruction']}{report.repeats(f)}{origin}"
        )
        if args.cmd == "scan" and ("passes" in f or "trace_error" in f):
            _show_passes(f)
    for error in data["incomplete"][: args.limit]:
        print(
            f"ctgrep: {error['side']} {error['unit']} ({error['variant']}) {error['error']}",
            file=sys.stderr,
        )
    print(f"Reports in {args.output}/")
    if args.cmd == "scan" and data["new"] and data["exit_code"] != 2 and not args.trace:
        if args.output == SCAN_DIR and not DIFF_DIR.is_dir():
            print("Run 'ctgrep trace' to see the compiler passes.")
        else:
            print(f"To see the compiler passes, run\n  ctgrep trace {shlex.quote(str(args.output))}")
    return data["exit_code"]


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    split = argv.index("--") if "--" in argv else len(argv)
    p = parser()
    if not argv:
        p.print_help()
        return 0
    args = p.parse_args(argv[:split])
    remaining = argv[split + 1 :]
    if split < len(argv) and not getattr(args, "file", None):
        if args.cmd not in {"ci", "scan"} or not remaining:
            p.error("use scan or ci followed by -- and a build command")
        if args.build:
            p.error("choose either --build or a command after --")
        args.build, remaining = remaining, []
    if args.cmd == "help":
        args.topics.get(args.topic, p).print_help()
        return 0
    try:
        return _run(args, remaining)
    except (AnalysisError, OSError, ValueError, KeyError) as error:
        print(f"ctgrep: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
