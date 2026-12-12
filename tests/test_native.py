"""Exercise the actual compiler APIs on small, self-contained programs."""

import os
import subprocess
from pathlib import Path

import pytest
from helpers import CLANG, GCC, X86, needs_clang, needs_gcc

from ctgrep.compile import check, observe
from ctgrep.rules import analyze
from ctgrep.unit import analyze_unit


@needs_gcc
def test_gcc_reports_compiler_generated_copy_loop(tmp_path):
    if not check(GCC).target.startswith("x86_64"):
        pytest.skip("x86 string operations")
    src = tmp_path / "copy.c"
    src.write_text("void copy(void *d, const void *s, unsigned n) {\n    __builtin_memcpy(d, s, n);\n}\n")
    findings, _, target = analyze_unit(
        GCC, ["-O3", "-minline-all-stringops"], (src.name, None), str(tmp_path)
    )
    assert target.startswith("x86_64")
    assert [(f.kind, f.function, f.line) for f in findings] == [("cjump", "copy", 2)]


@needs_gcc
def test_gcc_source_select_can_lower_to_a_conditional_address(tmp_path):
    src = tmp_path / "source.c"
    src.write_text("int f(int *a, int *b, int c) { return *(c ? a : b); }\n")
    obs = observe(GCC, ["-O2"], (src.name, None), str(tmp_path), explain=True)
    listing = [item for event in obs.events for item in event.get("listing", [])]
    assert listing and all(item["opcode"] != item["text"] for item in listing)
    assert analyze(obs.events, str(tmp_path))[0] == []


@needs_clang
def test_selected_address_is_different_from_selected_store_data(tmp_path):
    src = tmp_path / "address.c"
    src.write_text("""
typedef unsigned long word;
unsigned read_selected(unsigned *x, unsigned *y, unsigned c) {
    word m = -(word)(c != 0);
    word select = ((word)x & m) | ((word)y & ~m);
    return *(unsigned *)select;
}
void store_data(unsigned *out, unsigned x, unsigned y, unsigned c) {
    unsigned m = -(c != 0);
    *out = (x & m) | (y & ~m);
}
""")
    findings, _, _ = analyze_unit(CLANG, ["-O2", *X86], (src.name, None), str(tmp_path))
    assert [(f.kind, f.function, f.line, f.select[1]) for f in findings] == [
        ("mmem", "read_selected", 6, 5)
    ]


@needs_clang
def test_clang_empty_translation_unit(tmp_path):
    (tmp_path / "empty.c").write_text("extern int declaration(void);\n")
    findings, stats, triple = analyze_unit(CLANG, ["-O2"], ("empty.c", None), str(tmp_path))
    assert not findings and not stats and triple


@needs_clang
def test_missing_development_files_are_actionable(tmp_path):
    env = dict(os.environ, CTGREP_LLVM_CONFIG=str(tmp_path / "absent"))
    proc = subprocess.run(
        [os.sys.executable, "-m", "ctgrep", "doctor", "--cc", CLANG],
        text=True,
        capture_output=True,
        env=env,
    )
    assert proc.returncode == 2 and "llvm-config" in proc.stderr


@needs_gcc
def test_gcc_missing_headers_are_actionable(tmp_path):
    driver = Path(tmp_path / "no-plugin-gcc")
    driver.write_text(
        f'#!/bin/sh\nif [ "$1" = -print-file-name=plugin ]; then echo /absent; exit 0; fi\n'
        f'exec "{GCC}" "$@"\n'
    )
    driver.chmod(0o755)
    proc = subprocess.run(
        [os.sys.executable, "-m", "ctgrep", "doctor", "--cc", driver], text=True, capture_output=True
    )
    assert proc.returncode == 2 and "plugin-dev" in proc.stderr


@needs_gcc
def test_gcc_stack_protection_does_not_hide_unrelated_decisions(tmp_path):
    if not check(GCC).target.startswith("x86_64"):
        pytest.skip("x86 string operations")
    src = tmp_path / "copy.c"
    src.write_text("void copy(void *d, const void *s, unsigned n) {\n    __builtin_memcpy(d, s, n);\n}\n")
    findings, (stats,), _ = analyze_unit(
        GCC, ["-O3", "-minline-all-stringops", "-fstack-protector-all"], (src.name, None), str(tmp_path)
    )
    assert [(f.kind, f.function, f.line) for f in findings] == [("cjump", "copy", 2)]
    assert stats.guards == 1


@needs_gcc
@pytest.mark.parametrize("level", ["-O0", "-O1", "-O2", "-Os"])
def test_gcc_recognizes_protector_on_either_edge(tmp_path, level):
    path = tmp_path / "stack.c"
    path.write_text("extern void use(void*);\nvoid f(void) { char buf[64]; use(buf); }\n")
    findings, (stats,), _ = analyze_unit(
        GCC, [level, "-fstack-protector-all"], (path.name, None), str(tmp_path)
    )
    assert not findings and stats.guards == 1


@needs_gcc
def test_gcc_trace_identifies_rtl_expansion(tmp_path):
    from ctgrep import passes

    if not check(GCC).target.startswith("x86_64"):
        pytest.skip("x86 string operations")
    src = tmp_path / "copy.c"
    src.write_text("void f(void *d, const void *s, unsigned n) {\n  __builtin_memcpy(d, s, n);\n}\n")
    args = GCC, ["-O3", "-minline-all-stringops"], (src.name, None), str(tmp_path)
    findings, _, _ = analyze_unit(*args)
    (steps,) = passes.trace(*args, [("f", str(src), 2, 3)], expected=[f.to_json() for f in findings])
    assert steps[-1]["level"] == "RTL"
    assert passes.introduced_by(steps, "cjump") == "expand"


@needs_gcc
def test_gcc_preserves_large_line_directives(tmp_path):
    path = tmp_path / "generated.c"
    path.write_text('#line 1234567 "original.c"\nint f(int x) { if (x==1) return 2; else return x+2; }\n')
    obs = observe(GCC, ["-O1"], (path.name, None), str(tmp_path))
    assert {s[1] for event in obs.events for s in event.get("source", [])} == {1234567}
