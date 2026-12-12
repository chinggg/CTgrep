"""Compiler command-line parsing (capture.command)."""

from ctgrep import command


def test_compile_command():
    cmd = command.parse(
        ["-O2", "-MD", "-MF", "a.d", "-Wp,-MD,x.d", "-DX=1", "-I", "inc", "-c", "a.c", "-o", "a.o"], "/"
    )
    assert cmd.sources == [("a.c", None)] and cmd.output == "a.o" and not cmd.skip
    assert cmd.base == ["-O2", "-DX=1", "-I", "inc"]


def test_commands_that_are_not_analyzed():
    assert command.parse(["-E", "a.c"], "/").skip  # preprocessing
    assert command.parse(["a.o", "-o", "prog"], "/").skip  # link step
    assert command.parse(["-c", "x.S"], "/").skip  # assembly


def test_response_files_and_languages(tmp_path):
    (tmp_path / "inner.rsp").write_text('-I "two words" -DMSG=2 -include config.c -MMD -MFoutput.d')
    (tmp_path / "flags.rsp").write_text('@inner.rsp -c -xc input.dat -xc++ "my lib.cc" -x none other.c')
    cmd = command.parse(["@flags.rsp"], str(tmp_path))
    assert cmd.base == ["-I", "two words", "-DMSG=2", "-include", "config.c"]
    assert cmd.sources == [("input.dat", "c"), ("my lib.cc", "c++"), ("other.c", None)]


def test_response_cycle_is_an_error(tmp_path):
    import pytest

    (tmp_path / "loop").write_text("@loop")
    with pytest.raises(command.AnalysisError, match="recursive"):
        command.parse(["@loop"], str(tmp_path))


def test_side_outputs_are_not_replayed():
    args = [
        "-O3",
        "-MJcompile.json",
        "-serialize-diagnostics",
        "diag.txt",
        "-save-temps=obj",
        "-gsplit-dwarf",
        "-ftime-trace",
        "-fstack-usage",
        "-c",
        "one.c",
        "-oout.o",
    ]
    cmd = command.parse(args, "/")
    assert cmd.base == ["-O3"]
    assert cmd.output == "out.o"


def test_preserve_operands_for_the_compiler():
    cmd = command.parse(["-c", "-include", "f.c", "-Xclang", "-O3", "-fno-lto", "a.c"], "/")
    assert cmd.sources == [("a.c", None)]
    assert cmd.base == ["-include", "f.c", "-Xclang", "-O3", "-fno-lto"]


def test_replay_preserves_paired_operands_and_rejects_partial_codegen(tmp_path):
    import pytest

    from ctgrep.flags import replay_flags
    from ctgrep.toolchain import Toolchain

    tool = Toolchain("clang", "clang", 18, "18.0", "x86_64", tmp_path)
    flags = ["-include", "-flto", "-Xpreprocessor", "-fdebug-prefix-map=/x=/y", "-mllvm", "-flag"]
    driver, backend = replay_flags(tool, flags, "/work")
    assert driver == [*flags, "-fdebug-compilation-dir=/work"]
    assert backend == ["-flag"]
    for args in (["-mllvm", "-stop-before=finalize-isel"], ["-mllvm=--start-after=finalize-isel"]):
        with pytest.raises(command.AnalysisError, match="full LLVM pipeline"):
            replay_flags(tool, args, "/work")


def test_public_option_does_not_expose_operands_or_unrecognized_arguments():
    from ctgrep.unit import optimization_option

    assert optimization_option(("-O3", "-Os", "-Xclang", "-O0", "-DPRIVATE=1")) == "-Os"
    assert optimization_option(("-Xassembler", "-O2", "-DVERBOSE", "-Other-private-option")) is None
