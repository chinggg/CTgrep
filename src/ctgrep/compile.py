"""Run a compiler observation in isolation and validate both endpoints."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .flags import replay_flags
from .toolchain import AnalysisError, Toolchain, prepare, run


@dataclass
class Observations:
    toolchain: Toolchain
    target: str
    events: list[dict]
    diagnostics: str = ""


def _read(path: Path) -> list[dict]:
    try:
        with path.open(encoding="utf-8") as file:
            return [json.loads(line) for line in file]
    except (OSError, ValueError) as error:
        raise AnalysisError(f"missing or invalid compiler observations: {error}") from error


def observe(
    compiler: str,
    flags: list[str],
    source: tuple[str, str | None],
    cwd: str,
    *,
    trace=False,
    explain=False,
    timeout=120,
    bisect_limit=None,
) -> Observations:
    tool = prepare(compiler)
    flags, llvm_flags = replay_flags(tool, flags, cwd)
    src, language = source
    with tempfile.TemporaryDirectory(prefix="ctgrep-") as directory:
        tmp = Path(directory)
        events = tmp / "events.jsonl"
        env = dict(os.environ, CTGREP_EVENTS=str(events))
        for name, enabled in (("CTGREP_TRACE", trace), ("CTGREP_EXPLAIN", explain)):
            if enabled:
                env[name] = "1"
            else:
                env.pop(name, None)
        args = [tool.compiler, *flags, "-w", "-g", "-gcolumn-info", "-c"]
        output = tmp / "unit.o"
        if tool.family == "clang":
            args.append(f"-fpass-plugin={tool.plugin}")
            if tool.codegen:
                args.append("-emit-llvm")
                output = tmp / "unit.bc"
            if bisect_limit is not None:
                args.extend(["-mllvm", f"-opt-bisect-limit={bisect_limit}"])
        else:
            args.append(f"-fplugin={tool.plugin}")
        if language:
            args.extend(["-x", language])
        args.extend(["-o", str(output), src])
        first = run(args, cwd=cwd, env=env, timeout=timeout, task=f"{tool.family} analysis")
        data = _read(events)
        diagnostics = first.stderr
        if tool.family == "clang":
            levels = [e["level"] for e in data if e.get("llvm") == tool.major]
            if len(levels) != 1:
                raise AnalysisError("Clang did not run the CTgrep IR pass exactly once")
            if tool.codegen:
                env["CTGREP_EVENTS"] = str(tmp / "machine.jsonl")
                args = [
                    str(tool.codegen),
                    str(output),
                    f"-ctgrep-level={levels[0]}",
                    *llvm_flags,
                ]
                if bisect_limit is not None:
                    # Opt-bisect counts separately in each process.
                    remaining = bisect_limit
                    if remaining >= 0:
                        remaining -= first.stderr.count("BISECT: running pass (")
                    args.append(f"-opt-bisect-limit={remaining}")
                backend = run(
                    args,
                    cwd=cwd,
                    env=tool.backend_environment(env),
                    timeout=timeout,
                    task="LLVM code generation",
                )
                diagnostics += backend.stderr
                data.extend(_read(Path(env["CTGREP_EVENTS"])))
            if not data or not data[-1].get("target"):
                raise AnalysisError("LLVM did not finish the machine pass pipeline")
            target = data[-1]["target"]
        else:
            if not data or data[-1].get("gcc") != tool.major:
                raise AnalysisError("GCC did not finish the observation passes")
            target = f"{tool.target}/{data[-1]['bits']}"
        if any("code" in e for e in data) and not any("source" in e for e in data):
            raise AnalysisError("machine code was emitted without a source view")
        return Observations(tool, target, data, diagnostics)


def check(compiler: str, *, cxx=False) -> Toolchain:
    """A real compile catches missing hooks and incompatible plugin ABIs."""
    with tempfile.TemporaryDirectory(prefix="ctgrep-check-") as directory:
        path = Path(directory) / ("probe.cpp" if cxx else "probe.c")
        path.write_text("int probe(int i, volatile int *p) { if (i) return *p; return 0; }\n")
        tool = prepare(compiler)
        flags = ["-O1"]
        if tool.family == "clang" and tool.major <= 12:
            flags.append("-fexperimental-new-pass-manager")
        result = observe(compiler, flags, (path.name, None), directory)
        if not any(item.get("code") for item in result.events):
            raise AnalysisError("compiler self-test did not observe the probe branch")
        return result.toolchain
