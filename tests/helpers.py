"""Regression fixtures pin Clang 18 because pass names and generated code vary by release."""

import functools
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ctgrep import unit

DATA = Path(__file__).parent / "data"  # snippets made for the tests
SNIPPETS = Path(__file__).parents[1] / "eval/groundtruth/snippets"  # the paper's ground truth
TOOLCHAIN_BIN = os.environ.get("CTGREP_TOOLCHAIN_BIN")
SYSROOT = os.environ.get("CTGREP_SYSROOT")
X86 = ["-target", "x86_64-linux-gnu"]


def find_compiler(*names):
    for name in names:
        path = shutil.which(name, path=TOOLCHAIN_BIN) if TOOLCHAIN_BIN else None
        if path or (path := shutil.which(name)):
            return path
    return None


CLANG = find_compiler("clang-18")
if not CLANG and (fallback := find_compiler("clang")):
    if "clang version 18." in subprocess.check_output([fallback, "--version"], text=True):
        CLANG = fallback


def gcc_with_headers():
    for name in [os.getenv("CTGREP_TEST_GCC", "gcc"), *(f"gcc-{v}" for v in range(16, 8, -1))]:
        if path := shutil.which(name):
            plugin = subprocess.check_output([path, "-print-file-name=plugin"], text=True).strip()
            if (Path(plugin) / "include/gcc-plugin.h").is_file():
                return path
    return None


GCC = gcc_with_headers()
needs_clang = pytest.mark.skipif(not CLANG, reason="Clang 18 not available")
needs_gcc = pytest.mark.skipif(not GCC, reason="gcc not available")


def snippet(name):
    """A snippet by file name, from tests/data or the paper's ground truth."""
    return DATA / name if (DATA / name).exists() else SNIPPETS / name


def analyze(name, flags):
    """Compile a snippet with `flags`; returns (findings, totals)."""
    src = snippet(name)
    findings, stats, _ = unit.analyze_unit(CLANG, flags, (src.name, None), str(src.parent))
    return findings, unit.totals(stats)


def where(findings, kind=None):
    return {(f.function, f.line, f.column) for f in findings if kind is None or f.kind == kind}


@functools.cache
def _cross_flags(target):
    flags = ([f"--sysroot={SYSROOT}"] if SYSROOT else []) + ["-target", target]
    probe = subprocess.run(
        [CLANG, *flags, "-x", "c", "-c", "-o", os.devnull, "-"],
        input="#include <stdint.h>\n",
        capture_output=True,
        text=True,
    )
    return flags if probe.returncode == 0 else None


def cross(target):
    """Flags for a cross target, or skip the test when its headers are missing."""
    flags = _cross_flags(target)
    if flags is None:
        pytest.skip(f"no C headers for {target} (install crossbuild-essential-* or set CTGREP_SYSROOT)")
    return flags


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def new_repo(path, files):
    path.mkdir()
    git(path, "init", "-q")
    git(path, "config", "user.email", "t@t")
    git(path, "config", "user.name", "t")
    commit(path, files, "base")
    return path


def commit(repo, files, tag):
    for name, text in files.items():
        (repo / name).write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", tag)
    git(repo, "tag", tag)


def ctgrep(*args, cwd=None):
    return subprocess.run(
        [str(Path(sys.executable).parent / "ctgrep"), *map(str, args)],
        capture_output=True,
        text=True,
        cwd=cwd,
        env={**os.environ, "GITHUB_ACTIONS": "false"},
    )


def ci(tmp_path, base, head, build, cc=CLANG, extra=()):
    """Run `ctgrep ci` on a two-commit repository; returns (exit status, report)."""
    repo = new_repo(tmp_path / "repo", base)
    commit(repo, head, "head")
    out = tmp_path / "out"
    r = ctgrep(
        "ci",
        "--repo",
        repo,
        "--base",
        "base",
        "--head",
        "head",
        "--output",
        out,
        "--cc",
        cc,
        "--build",
        build,
        *extra,
    )
    return r.returncode, json.loads((out / "report.json").read_text())
