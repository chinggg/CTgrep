"""Normalize POSIX compiler invocations without executing a database's shell text."""

from __future__ import annotations

import json
import os
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .flags import PAIRED
from .toolchain import AnalysisError, executable, run
from .unit import Job

C = {".c", ".i"}
CXX = {".C", ".cc", ".cp", ".cpp", ".cxx", ".c++", ".ii", ".CPP"}
LANGUAGES = {"c", "c++", "cpp-output", "c++-cpp-output"}
OUTPUTS = {
    "-o",
    "-MF",
    "-MT",
    "-MQ",
    "-MJ",
    "--serialize-diagnostics",
    "-serialize-diagnostics",
    "-dependency-file",
    "-dumpdir",
    "-dumpbase",
    "-aux-info",
    "-fdiagnostics-file",
}
SIDE_EFFECTS = (
    "-Wp,-MD,",
    "-Wp,-MMD,",
    "-MF",
    "-MT",
    "-MQ",
    "-MJ",
    "-save-temps",
    "--save-temps",
    "-fdump-",
    "-fopt-info",
    "-fsave-optimization-record",
    "-foptimization-record-",
    "-ftime-trace",
    "-fstack-usage",
    "-fcallgraph-info",
    "-gsplit-dwarf",
    "--serialize-diagnostics=",
    "-gen-cdb-fragment-path=",
)
SKIP = {"-E", "-S", "-M", "-MM", "-fsyntax-only", "-emit-llvm", "--version", "-###", "-dumpmachine"}


@dataclass
class Command:
    base: list[str] = field(default_factory=list)
    sources: list[tuple[str, str | None]] = field(default_factory=list)
    output: str | None = None
    skip: bool = False


def expand_response_files(args: list[str], cwd: str, seen=frozenset()) -> list[str]:
    expanded = []
    for arg in args:
        if not arg.startswith("@"):
            expanded.append(arg)
            continue
        path = (Path(cwd) / arg[1:]).resolve()
        if path in seen or len(seen) >= 32:
            raise AnalysisError(f"recursive compiler response file {path}")
        contents = shlex.split(path.read_text(encoding="utf-8"))
        expanded.extend(expand_response_files(contents, cwd, seen | {path}))
    return expanded


def parse(argv: list[str], cwd: str, *, declared: str | None = None) -> Command:
    """Drop side outputs, keep the language in effect at each source argument."""
    args = iter(expand_response_files(argv, cwd))
    cmd = Command()
    compile_only = False
    language = None
    positional = False

    def value(flag: str) -> str:
        operand = next(args, None)
        if operand is None:
            raise AnalysisError(f"{flag} needs a value")
        return operand

    for arg in args:
        if positional or not arg.startswith("-"):
            ext = Path(arg).suffix
            if (language in LANGUAGES or (not language and ext in C | CXX)) and (
                declared is None
                or os.path.abspath(os.path.join(cwd, arg)) == os.path.abspath(os.path.join(cwd, declared))
            ):
                cmd.sources.append((arg, language))
            elif ext not in {".S", ".s", ".asm", ".sx"}:
                # Unknown separate option operands belong to the compiler.
                cmd.base.append(arg)
        elif arg == "--":
            positional = True
        elif arg == "-":
            raise AnalysisError("cannot replay a source read from stdin")
        elif arg == "-c":
            compile_only = True
        elif arg in SKIP or arg.startswith("-print-"):
            cmd.skip = True
        elif arg in OUTPUTS:
            dest = value(arg)
            if arg == "-o":
                cmd.output = dest
        elif arg.startswith("-o") and not arg.startswith(("-objc", "-openmp", "-object-")):
            cmd.output = arg[2:]
        elif arg == "-x" or arg.startswith("-x"):
            language = value(arg) if arg == "-x" else arg[2:]
            if language == "none":
                language = None
        elif arg in PAIRED:
            operand = value(arg)
            if arg in {"-Xclang", "-Xpreprocessor"} and (
                operand in OUTPUTS or operand.startswith((*SIDE_EFFECTS, "-emit-", "-dump-"))
            ):
                raise AnalysisError(f"cannot safely replay {arg} {operand}")
            cmd.base.extend([arg, operand])
        elif arg not in {"-MD", "-MMD", "-MP", "-MG"} and not arg.startswith(SIDE_EFFECTS):
            cmd.base.append(arg)
    cmd.skip |= not cmd.sources or (not compile_only and declared is None)
    return cmd


def entry_jobs(
    entry: dict,
    *,
    cc: str | None = None,
    cxx: str | None = None,
    temporary: Callable[[Path], bool] | None = None,
) -> list[Job]:
    cwd = entry["directory"]
    source = entry.get("file")
    argv = entry.get("arguments")
    if argv is None:
        if not isinstance(entry.get("command"), str):
            raise AnalysisError("expected an arguments array or a command string")
        argv = shlex.split(entry["command"])
    if not isinstance(argv, list) or not argv or not all(isinstance(s, str) for s in argv):
        raise AnalysisError("expected an array of compiler arguments")
    if not os.path.isabs(cwd) or (source and not Path(cwd).is_dir()):
        raise AnalysisError(f"compile directory does not exist or is not absolute: {cwd!r}")
    if source and Path(source).suffix in {".s", ".S", ".sx", ".asm"}:
        return []
    while argv and Path(argv[0]).name in {"ccache", "sccache", "distcc", "icecc"}:
        argv = argv[1:]
    if not argv:
        raise AnalysisError("missing compiler after launcher")
    cmd = parse(argv[1:], cwd, declared=source)
    if cmd.skip:
        if source:
            raise AnalysisError(f"no matching C/C++ input for database entry {source!r}")
        return []
    jobs = []
    for path, lang in cmd.sources:
        # A combined configure/build script can remove both its probe and
        # its object (sometimes the entire directory) before replay starts.
        # Database entries and explicitly requested files are never probes.
        if source is None and temporary is not None:
            src = Path(cwd) / path
            obj = Path(cwd) / (cmd.output or src.with_suffix(".o").name)
            if not src.exists() and not obj.exists() and temporary(src):
                continue
        cpp = lang.startswith("c++") if lang else Path(path).suffix in CXX
        compiler = executable((cxx if cpp else cc) or argv[0], cwd)
        jobs.append(Job(compiler, cwd, path, lang, tuple(cmd.base)))
    return jobs


def database(path: Path, *, timeout: int = 120) -> list[dict]:
    ninja = path.name == "build.ninja"
    if ninja:
        # Ask Ninja to expand its own response files. The all-rules database
        # also contains linking, generated files and phony targets.
        commands = run(
            ["ninja", "-t", "compdb", "-x"], cwd=path.parent, timeout=timeout, task="Ninja compdb"
        ).stdout
    else:
        commands = path.read_text(encoding="utf-8")
    entries = json.loads(commands)
    if not isinstance(entries, list):
        raise AnalysisError(f"{path} must contain a JSON array")
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(key), str) and entry[key] for key in ("file", "directory")
        ):
            raise AnalysisError(f"{path} entry {number} needs directory and file fields")
    if ninja:
        return [
            row
            for row in entries
            if Path(row["file"]).suffix in C | CXX and "-c" in shlex.split(row["command"])
        ]
    return entries
