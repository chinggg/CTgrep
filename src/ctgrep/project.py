"""Resolve a project build without parsing Makefiles, CI scripts or build output."""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .toolchain import AnalysisError

# Strings are explicitly requested shell commands. Lists are passed directly
# to exec, including user arguments after the CLI's "--".
Command = str | list[str]
Database = Path | Literal["discover"]


@dataclass(frozen=True)
class Recipe:
    name: str
    configure: Command | None = None
    build: Command | None = None
    # None captures driver calls. A script may generate a database in a
    # directory that is only known after the build.
    database: Database | None = None


def _metadata(directory: Path) -> Path | None:
    for name in ("compile_commands.json", "build.ninja", "CMakeCache.txt"):
        if (directory / name).is_file():
            return directory / name
    return None


def _candidates(root: Path, depth: int = 0):
    """Inspect direct children and common nested layouts such as out/build/release."""
    for child in sorted(root.iterdir()):
        if child.name == ".git" or not child.is_dir():
            continue
        if data := _metadata(child):
            yield data
        elif not child.is_symlink() and depth < 2 and (depth or child.name in {"out", "build"}):
            yield from _candidates(child, depth + 1)


def _existing(root: Path) -> Path | None:
    # A project's top-level symlink often explicitly selects a build profile.
    if data := _metadata(root):
        return data
    paths: dict[Path, Path] = {}
    for item in _candidates(root):
        paths.setdefault(item.resolve(), item)
    if len(paths) > 1:
        choices = ", ".join(shlex.quote(str(p.parent.relative_to(root))) for p in list(paths.values())[:8])
        raise AnalysisError(f"Multiple build directories found ({choices}). Select one with --compdb DIR.")
    return next(iter(paths.values()), None)


def database_path(root: Path, requested: Database) -> Path:
    if requested == "discover":
        data = _existing(root)
        if not data:
            raise AnalysisError("No build metadata found after the script. Select it with --compdb DIR.")
    elif requested.is_dir():
        data = _metadata(requested) or requested / "compile_commands.json"
    else:
        data = requested
    if data.name == "CMakeCache.txt":
        directory = shlex.quote(os.path.relpath(data.parent, root))
        raise AnalysisError(
            f"CMake build {directory} has no compilation database. "
            f"Enable it with cmake -B {directory} -DCMAKE_EXPORT_COMPILE_COMMANDS=ON and rerun the scan."
        )
    return data


def _build_directory(command: list[str]) -> Path | None:
    """Honor the directory selected by a native build command, even in a matrix."""
    tool = Path(command[0]).name
    if tool == "cmake" and command[1:2] == ["--build"] and len(command) > 2:
        if not command[2].startswith("-"):
            return Path(command[2])
    if tool in {"ninja", "ninja-build"} or (tool == "meson" and command[1:2] == ["compile"]):
        for i, arg in enumerate(command):
            if arg.startswith("-C") and len(arg) > 2:
                return Path(arg[2:])
            if arg == "-C" and i + 1 < len(command):
                return Path(command[i + 1])
        return Path(".")
    return None


def _cmake(directory: Path, build: Command | None = None) -> Recipe:
    dest = str(directory)
    return Recipe(
        "CMake",
        ["cmake", "-S", ".", "-B", dest, "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON"],
        build or ["cmake", "--build", dest],
        directory,
    )


def _meson(directory: Path, build: Command | None = None) -> Recipe:
    dest = str(directory)
    return Recipe("Meson", ["meson", "setup", dest], build or ["meson", "compile", "-C", dest], directory)


def _autotools(root: Path, build: Command | None = None) -> Recipe | None:
    if (root / "configure").is_file():
        return Recipe("configure and Make", ["./configure"], build or ["make"])
    if any((root / file).is_file() for file in ("configure.ac", "configure.in")):
        return Recipe("Autotools", "autoreconf -fi && ./configure", build or ["make"])
    return None


def resolve(
    root: Path,
    *,
    build_dir: Path,
    configure: str | None,
    build: Command | None,
    compdb: str | None,
    fresh: bool,
) -> Recipe:
    """Prefer explicit requests, then an existing build, then project defaults."""
    if compdb:
        return Recipe("explicit compilation database", configure, build, root / compdb)
    make = any((root / file).is_file() for file in ("GNUmakefile", "makefile", "Makefile"))
    cmake = (root / "CMakeLists.txt").is_file()
    meson = (root / "meson.build").is_file()
    autotools = _autotools(root, build)
    if configure or build:
        if isinstance(build, list):
            tool = Path(build[0]).name
            directory = _build_directory(build)
            if directory is not None:
                path = root / directory
                if fresh and not configure and not path.exists() and path.resolve().is_relative_to(root):
                    if tool == "cmake" and cmake:
                        return _cmake(path, build)
                    if tool == "meson" and meson:
                        return _meson(path, build)
                return Recipe("native build", configure, build, path)
            if fresh and not configure and not make and autotools and tool in {"make", "gmake"}:
                # Preserve a request to use a different makefile or project.
                if not any(
                    a.startswith(("-f", "-C", "--file", "--makefile", "--directory")) for a in build[1:]
                ):
                    return autotools
        # Native configure steps cache absolute driver paths. Keep the
        # original PATH throughout a custom CMake or Meson build.
        if (cmake or meson) and not (make or autotools):
            return Recipe("project build", configure, build, "discover")
        return Recipe("build command", configure, build or ["make"])

    # A checked-in database cannot describe a fresh temporary Git checkout.
    if not fresh and (data := _existing(root)):
        return Recipe(str(data.relative_to(root)), database=data)
    if make:
        return Recipe("Make", build=["make"])
    if autotools and (root / "configure").is_file():
        return autotools
    if cmake:
        return _cmake(build_dir)
    if meson:
        return _meson(build_dir)
    if autotools:
        return autotools
    if (root / "build.ninja").is_file():
        return Recipe("Ninja", build=["ninja"], database=root / "build.ninja")
    raise AnalysisError(
        "No compilation database or recognized build system found. "
        "Use --compdb DIR or pass your normal build after -- (for example -- ./ci/build.sh)."
    )
