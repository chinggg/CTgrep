"""Find the development files for the actual compiler and build its observers once."""

from __future__ import annotations

import fcntl
import hashlib
import os
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

NATIVE = Path(__file__).with_name("native")


class AnalysisError(Exception):
    """A missing observation must never be treated as an empty result."""

    def __init__(self, message: str, stderr: str = ""):
        super().__init__(message)
        self.stderr = stderr[-4000:]


def run(args, *, cwd=None, env=None, timeout=120, task="compiler", input_text=None):
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            env=env,
            input=input_text,
            timeout=timeout,
            capture_output=True,
            text=True,
            errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise AnalysisError(f"{task}: {error}") from error
    if proc.returncode:
        # Keep the diagnostic, not argv, which may contain private build flags.
        diagnostic = proc.stderr.strip() or proc.stdout.strip()
        reason = next((s for s in diagnostic.splitlines() if "error:" in s), "")
        reason = reason or next(iter(diagnostic.splitlines()), "no diagnostic")
        raise AnalysisError(f"{task} failed ({proc.returncode}): {reason[:400]}", diagnostic)
    return proc


def executable(name: str, cwd: str | None = None) -> str:
    if cwd and os.sep in name:
        name = os.path.join(cwd, name)
    path = shutil.which(name)
    if not path:
        raise AnalysisError(f"executable {name!r} not found")
    # Keep the driver's symlink name. clang++ and clang often share a binary.
    return os.path.abspath(path)


@dataclass(frozen=True)
class Toolchain:
    compiler: str
    family: str
    major: int
    version: str
    target: str
    plugin: Path
    codegen: Path | None = None
    llvm_version: str | None = None
    llvm_libdir: str | None = None

    def backend_environment(self, env: dict[str, str]) -> dict[str, str]:
        # A RUNPATH is searched after LD_LIBRARY_PATH. Prefer the selected
        # LLVM installation when two patch releases share a library name.
        if not self.llvm_libdir:
            return env
        paths = [self.llvm_libdir, env.get("LD_LIBRARY_PATH", "")]
        return {**env, "LD_LIBRARY_PATH": os.pathsep.join(p for p in paths if p)}


def _llvm_config(compiler: str, major: int) -> tuple[str, str]:
    override = os.getenv("CTGREP_LLVM_CONFIG")
    bindir = Path(compiler).resolve().parent
    candidates = (
        [override] if override else [str(bindir / "llvm-config"), f"llvm-config-{major}", "llvm-config"]
    )
    for candidate in candidates:
        path = shutil.which(candidate)
        if path:
            version = run([path, "--version"]).stdout.strip()
            if version.split(".")[0] == str(major):
                return os.path.abspath(path), version
    raise AnalysisError(
        f"Clang {major} needs matching LLVM development files. "
        f"Install llvm-{major}-dev or set CTGREP_LLVM_CONFIG to its llvm-config."
    )


def _identity(path: Path) -> tuple:
    stat = path.stat()
    return str(path.resolve()), stat.st_size, stat.st_mtime_ns


def _build(key: tuple, recipes: dict[str, list[str]]) -> Path:
    """Share a content-addressed build across parallel jobs and processes."""
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "ctgrep"
    cache = cache.expanduser().absolute()
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    digest = hashlib.sha256(repr((key, recipes)).encode())
    sources = {"gcc.cpp"} if "gcc.so" in recipes else {"clang.cpp", "codegen.cpp", "events.h"}
    for source in sorted(sources):
        digest.update((NATIVE / source).read_bytes())
    directory = cache / digest.hexdigest()[:24]
    with directory.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        directory.mkdir(exist_ok=True, mode=0o700)
        for name, command in recipes.items():
            dest = directory / name
            if dest.is_file():
                continue
            with tempfile.TemporaryDirectory(dir=directory) as tmp:
                output = Path(tmp) / name
                run([*command, "-o", output], cwd=NATIVE, timeout=300, task=f"building {name}")
                output.replace(dest)
    return directory


@lru_cache(maxsize=32)
def prepare(compiler: str) -> Toolchain:
    compiler = executable(compiler)
    version = run([compiler, "--version"]).stdout.partition("\n")[0]
    if not version:
        raise AnalysisError(f"{compiler!r} did not identify itself with --version")
    target = run([compiler, "-dumpmachine"]).stdout.strip()
    macros = run([compiler, "-dM", "-E", "-x", "c", "-"], input_text="").stdout
    defines = {s[1]: s[2] for line in macros.splitlines() if len(s := line.split(None, 2)) == 3}
    host = executable(os.environ.get("CTGREP_HOST_CXX", "c++"))
    host_key = _identity(Path(host))
    if "__clang_major__" in defines:
        major = int(defines["__clang_major__"])
        if major < 10:
            raise AnalysisError(f"Clang {major} is too old for this observer. Use Clang 10 or later.")
        config, llvm_version = _llvm_config(compiler, major)

        def flags(*args):
            return shlex.split(run([config, *args], task="llvm-config").stdout)

        common = [host, *flags("--cxxflags"), "-std=c++17", "-O1"]
        if flags("--assertion-mode") == ["OFF"]:
            common.append("-DNDEBUG")
        plugin = [*common, "-fPIC", "-shared", "clang.cpp"]
        recipes = {"clang.so": plugin}
        libdir = None
        if major >= 22:
            plugin.append("codegen.cpp")
        else:
            libraries = flags("--ldflags", "--libs", "--system-libs")
            libdir = run([config, "--libdir"], task="llvm-config").stdout.strip()
            recipes["codegen"] = [*common, "codegen.cpp", *libraries, f"-Wl,-rpath,{libdir}"]
        directory = _build((_identity(Path(compiler)), host_key, _identity(Path(config))), recipes)
        return Toolchain(
            compiler,
            "clang",
            major,
            version,
            target,
            directory / "clang.so",
            directory / "codegen" if "codegen" in recipes else None,
            llvm_version,
            libdir,
        )
    if "__GNUC__" in defines:
        major = int(defines["__GNUC__"])
        if major < 9:
            raise AnalysisError(f"GCC {major} is too old for this observer. Use GCC 9 or later.")
        plugin = run([compiler, "-print-file-name=plugin"]).stdout.strip()
        include = Path(plugin).resolve() / "include"
        if not (include / "gcc-plugin.h").is_file():
            raise AnalysisError(
                f"GCC {major} needs matching plugin headers. Install gcc-{major}-plugin-dev "
                f"for {target} (looked in {include})."
            )
        recipe = [host, "-std=c++17", "-O1", "-fno-rtti", "-fPIC", "-shared", "-I", str(include), "gcc.cpp"]
        headers = [_identity(include / file) for file in ("plugin-version.h", "configargs.h")]
        directory = _build((host_key, *headers), {"gcc.so": recipe})
        return Toolchain(compiler, "gcc", major, version, target, directory / "gcc.so")
    raise AnalysisError(f"unsupported compiler {version!r}. Use Clang or GCC.")
