"""Preserve driver semantics while collecting source locations for a private replay."""

from __future__ import annotations

from .toolchain import AnalysisError, Toolchain

# Only split switches for which the next operand could be mistaken for an
# input file or another switch. All other driver arguments stay in order.
PAIRED = {
    "-I",
    "-D",
    "-U",
    "-include",
    "-include-pch",
    "-imacros",
    "-isystem",
    "-iquote",
    "-idirafter",
    "-Xclang",
    "-fdebug-compilation-dir",
    "-ffile-compilation-dir",
    "-Xassembler",
    "-Xpreprocessor",
    "-Xlinker",
    "-mllvm",
    "-target",
    "--target",
    "-arch",
    "-isysroot",
    "--sysroot",
    "-resource-dir",
    "-ivfsoverlay",
    "-B",
    "-L",
    "-F",
    "-iframework",
    "-iprefix",
    "--param",
    "-specs",
}

# These llc options intentionally bypass part of the target pipeline.
PARTIAL = {"stop-after", "stop-before", "start-after", "start-before", "run-pass"}


def replay_flags(tool: Toolchain, flags: list[str], cwd: str) -> tuple[list[str], list[str]]:
    """Return driver arguments and the explicit options for a separate LLVM backend."""
    driver: list[str] = []
    llvm: list[str] = []
    lto = False
    clang = tool.family == "clang"
    args = iter(flags)
    for flag in args:
        if flag in PAIRED:
            value = next(args, None)
            if value is None:
                raise AnalysisError(f"{flag} needs a value")
            if clang and flag == "-mllvm":
                llvm.append(value)
            if clang and flag == "-Xclang" and value.startswith("-fdebug-prefix-map="):
                continue
            driver.extend([flag, value])
            continue

        name, _, value = flag.partition("=")
        if name in {"-fno-lto", "-flto"}:
            lto = name == "-flto"
        if clang:
            if name == "-mllvm":
                llvm.append(value)
            # Do not lose the checkout path to a reproducible build's debug
            # mapping. Keep the two non-debug mappings implied by -ffile-prefix-map.
            if name == "-fdebug-prefix-map" and "=" in value:
                continue
            if name == "-ffile-prefix-map" and "=" in value:
                driver.append(f"-fmacro-prefix-map={value}")
                if tool.major >= 12:
                    coverage = "profile" if tool.major == 12 else "coverage"
                    driver.append(f"-f{coverage}-prefix-map={value}")
                continue
        driver.append(flag)

    if lto:
        raise AnalysisError("LTO requires link-time analysis. Use a separate build without -flto.")
    for option in llvm:
        if option.partition("=")[0].lstrip("-") in PARTIAL:
            raise AnalysisError(f"cannot observe the full LLVM pipeline with -mllvm {option}")
    if clang:
        if tool.major <= 12 and "-fexperimental-new-pass-manager" not in driver:
            raise AnalysisError(
                f"Clang {tool.major} requires an explicit -fexperimental-new-pass-manager build"
            )
        driver.append(f"-fdebug-compilation-dir={cwd}")
    return driver, llvm
