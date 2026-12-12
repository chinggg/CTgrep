"""Collect commands from a compilation database or a build. Replay them in one place."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import project, vcs
from .command import CXX, database, entry_jobs
from .toolchain import AnalysisError, prepare
from .unit import Job


@dataclass
class Plan:
    cc: str | None = None
    cxx: str | None = None
    configure: str | None = None
    build: project.Command | None = None
    compdb: str | None = None
    file: str | None = None
    flags: list[str] = field(default_factory=list)
    levels: list[str] = field(default_factory=list)
    jobs: int = 4
    timeout: int = 900
    unit_timeout: int = 120


def cxx_for(cc: str) -> str:
    """Keep the selected compiler's target prefix and version suffix."""
    path = Path(cc)
    if match := re.fullmatch(r"(.*-)?(clang|gcc|cc)(-[\d.]+)?", path.name):
        prefix, driver, version = match.groups("")
        cpp = {"clang": "clang++", "gcc": "g++", "cc": "c++"}[driver]
        return str(path.with_name(prefix + cpp + version))
    return "c++"


# Only intercept compiler drivers that were already executable on the build
# PATH. In particular, do not introduce cc, clang or gcc into a toolchain
# where configure would originally have selected another driver.
_DRIVER = re.compile(r"(?:[\w.+-]+-)?(?:cc|c\+\+|gcc|g\+\+|clang|clang\+\+)(?:-[\d.]+)?")


def _path_drivers(env: dict) -> dict[str, str]:
    drivers: dict[str, str] = {}
    for directory in os.get_exec_path(env):
        if not os.path.isabs(directory):
            continue
        try:
            with os.scandir(directory) as files:
                for file in files:
                    if file.name not in drivers and _DRIVER.fullmatch(file.name):
                        if file.is_file() and os.access(file.path, os.X_OK):
                            drivers[file.name] = file.path
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue
    return drivers


def _drivers(root: Path, plan: Plan, env: dict) -> Path:
    """Preserve project compiler choices unless the caller gave an override."""
    drivers = _path_drivers(env)
    selected = (("CC", "cc", plan.cc), ("CXX", "c++", plan.cxx or plan.cc))
    aliases: dict[str, str] = {}
    for variable, generic, override in selected:
        requested = env.get(variable)
        if not requested:
            continue
        path = shutil.which(requested, path=env.get("PATH"))
        if not path:
            # CC can itself be a command like "ccache clang -m32". Leave
            # that command intact and capture the driver underneath it.
            if override and variable == "CC":
                raise AnalysisError(f"executable {requested!r} not found")
            continue
        real = os.path.abspath(path)
        name = Path(requested).name
        if override:
            drivers[generic] = real
        if drivers.get(name) == real:
            # Keep a reusable driver name in Autotools-generated Makefiles.
            env[variable] = name
        elif override or os.path.isabs(requested):
            aliases[variable] = f"ctgrep-{generic}"
            drivers[aliases[variable]] = real

    key = hashlib.sha256(repr(sorted(drivers.items())).encode()).hexdigest()[:16]
    root = root / key
    root.mkdir(exist_ok=True, parents=True)
    for variable, name in aliases.items():
        env[variable] = str(root / name)
    for name, real in drivers.items():
        command = shlex.join([sys.executable, "-I", str(Path(__file__).with_name("wrapper.py")), real])
        driver = root / name
        driver.write_text(
            "#!/bin/sh\n"
            f'if [ -z "$CTGREP_CAPTURE" ]; then exec {shlex.quote(real)} "$@"; fi\n'
            f'exec {command} "$@"\n',
            encoding="utf-8",
        )
        driver.chmod(0o755)
    return root


def _run(command: project.Command | None, cwd: Path, env: dict, log: Path, timeout: int, *, live=False):
    if not command:
        return
    if isinstance(command, str):
        argv, display = ["bash", "-o", "pipefail", "-c", command], command
    else:
        argv, display = command, shlex.join(command)
    with log.open("a", encoding="utf-8") as file:
        print("$", display, file=file, flush=True)
        with subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdout=None if live else file,
            stderr=None if live else subprocess.STDOUT,
            start_new_session=True,
        ) as proc:
            try:
                status = proc.wait(timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if isinstance(error, KeyboardInterrupt):
                    raise
                raise AnalysisError(f"build timed out after {timeout}s. See {log}") from error
            if status:
                detail = "" if live else f". See {log}"
                raise AnalysisError(f"build failed with exit {status}{detail}")


def collect(plan: Plan, root: Path, out: Path, env: dict, *, fresh=False) -> tuple[str, list[dict]]:
    env["PWD"] = str(root)
    if plan.cc:
        env["CC"] = plan.cc
        env["CXX"] = cxx_for(plan.cc)
    if plan.cxx:
        env["CXX"] = plan.cxx
    if plan.file:
        cc = env.get("CC", "cc")
        driver = env.get("CXX", cxx_for(cc)) if Path(plan.file).suffix in CXX else cc
        return "single file", [
            {"directory": str(root), "file": plan.file, "arguments": [driver, *plan.flags, "-c", plan.file]}
        ]
    log = out / "build.log"
    log.write_text("")
    recipe = project.resolve(
        root,
        build_dir=root / ".ctgrep-build" if fresh else out / "build",
        configure=plan.configure,
        build=plan.build,
        compdb=plan.compdb,
        fresh=fresh,
    )
    label = " ".join(recipe.name.splitlines())
    print(f"CTgrep using {label}", flush=True)
    log.write_text(f"Input: {label}\n")
    live = isinstance(plan.build, list)
    if recipe.database is not None:
        env.setdefault("CMAKE_EXPORT_COMPILE_COMMANDS", "ON")
        _run(recipe.configure, root, env, log, plan.timeout)
        _run(recipe.build, root, env, log, plan.timeout, live=live)
        path = project.database_path(root, recipe.database)
        if recipe.database == "discover":
            label = " ".join(os.path.relpath(path, root).splitlines())
            print(f"CTgrep using {label}", flush=True)
        return label, database(path, timeout=plan.timeout)

    # Keep compiler probes outside capture. Make, Autotools and shell
    # scripts retain their own CC/CXX, compiler flags and make targets.
    env.pop("CTGREP_CAPTURE", None)
    if isinstance(plan.build, str):
        env.setdefault("CC", "cc")
        env.setdefault("CXX", "c++")
    drivers = _drivers(out / "drivers", plan, env)
    _run(recipe.configure, root, env, log, plan.timeout)
    with tempfile.TemporaryDirectory(prefix="ctgrep-commands-") as directory:
        env["CTGREP_CAPTURE"] = directory
        env["CTGREP_DRIVER_DIR"] = str(drivers)
        env["PATH"] = str(drivers) + os.pathsep + env["PATH"]
        _run(recipe.build, root, env, log, plan.timeout, live=live)
        return label, [json.loads(p.read_bytes()) for p in Path(directory).glob("*.json")]


def analyze(
    plan: Plan, root: Path, out: Path, *, checkout: Path | None = None
) -> tuple[list[dict], list[str], dict]:
    """One failed job must not erase the other jobs or turn the run green."""
    out.mkdir(parents=True, exist_ok=True)
    records, errors = [], []
    jobs: dict[str, Job] = {}
    method = "unavailable"
    ignored: list[Path] = []

    def temporary(path: Path) -> bool:
        if vcs.tracked(root, path):
            return False
        ignored.append(path)
        return True

    try:
        method, entries = collect(
            plan,
            root,
            out,
            vcs.environment(checkout) if checkout else os.environ.copy(),
            fresh=bool(checkout),
        )
    except (OSError, AnalysisError, ValueError) as error:
        entries = []
        errors.append(str(error))
    for n, entry in enumerate(entries, 1):
        try:
            # Unless the user selected an override, respect each database driver.
            kwargs = {"cc": plan.cc, "cxx": plan.cxx or (cxx_for(plan.cc) if plan.cc else None)}
            for job in entry_jobs(entry, temporary=temporary, **kwargs if entry.get("file") else {}):
                if checkout and not (Path(job.cwd) / job.source).resolve().is_relative_to(checkout):
                    raise AnalysisError(
                        f"{job.source!r} is outside the temporary checkout. "
                        "Regenerate the compilation database with --configure in each revision."
                    )
                for variant in [job, *(job.at_level(level) for level in plan.levels)]:
                    jobs[variant.key] = variant
        except (AnalysisError, OSError, ValueError) as error:
            errors.append(f"compile command {n}: {error}")
    if ignored:
        print(f"CTgrep excluded {len(ignored)} temporary compilations. See {out / 'build.log'}.")
        with (out / "build.log").open("a", encoding="utf-8") as log:
            for path in ignored:
                print(f"Excluded after source and object removal: {path}", file=log)
    if not jobs and not errors:
        errors.append(
            "No C/C++ objects were captured. Use a clean build after -- or select a database with --compdb DIR."
        )
    for compiler in sorted({job.compiler for job in jobs.values()}):
        try:
            prepare(compiler)
        except (AnalysisError, OSError) as error:
            errors.append(str(error))
            jobs = {k: j for k, j in jobs.items() if j.compiler != compiler}
    directory = out / "records"
    directory.mkdir(exist_ok=True)
    with ThreadPoolExecutor(plan.jobs) as pool:
        items = sorted(jobs.items())
        work = (job for _, job in items)
        for (key, _), record in zip(
            items, pool.map(lambda job: job.analyze(plan.unit_timeout), work), strict=True
        ):
            # Report locations are relative to the project, even in out-of-tree builds.
            record["project_root"] = str(checkout or root)
            path = directory / f"{key}.json"
            path.write_text(json.dumps(record, indent=2) + "\n")
            record["_path"] = str(path)
            records.append(record)
    manifest = [Path(r["_path"]).name for r in records]
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return records, errors, {"method": method, "temporary": len(ignored)}
