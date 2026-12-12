"""Which pass introduced a finding (passes): the examples of the paper's Section 7."""

from helpers import CLANG, SNIPPETS, X86, cross, needs_clang, snippet

from ctgrep import passes

pytestmark = needs_clang


def trace(name, flags, function, line, column):
    src = snippet(name)
    (steps,) = passes.trace(
        CLANG, flags, (src.name, None), str(src.parent), [(function, str(src), line, column)]
    )
    return steps, passes.introduced_by(steps, "cjump")


def test_clangover_x86():
    steps, by = trace("kyber-poly_frommsg-clangover.c", ["-Os", *X86], "poly_frommsg", 16, 26)
    assert [(s["pass"].split(" on ")[0].split(" (")[0], s["now"]) for s in steps] == [
        ("InstCombinePass", ["select"]),
        ("X86 DAG->DAG Instruction Selection", ["select CMOV32rr"]),
        ("X86 cmov Conversion", ["branch JCC_1"]),
    ]
    assert by == "X86 cmov Conversion (x86-cmov-conversion)"
    src = snippet("kyber-poly_frommsg-clangover.c")
    assert (
        passes.bisect(CLANG, ["-Os", *X86], (src.name, None), str(src.parent), "cjump", str(src), 16, 26)
        == "X86 cmov Conversion"
    )


def test_a_pass_that_cannot_be_switched_off():
    # RISC-V has no conditional move: the select becomes a branch when pseudo-instructions are
    # expanded. Bisection can only name the optional pass that formed the select.
    flags = ["-O1", *cross("riscv64-linux-gnu")]
    steps, by = trace("binsec-ct_select_u32_v3-x8664.c", flags, "ct_select_u32_v3", 6, 18)
    assert steps[0]["pass"].startswith("InstCombinePass") and steps[0]["now"] == ["select"]
    assert by == "Finalize ISel and expand pseudo-instructions (finalize-isel)"
    src = SNIPPETS / "binsec-ct_select_u32_v3-x8664.c"
    assert (
        passes.bisect(CLANG, flags, (src.name, None), str(src.parent), "cjump", str(src), 6, 18)
        == "InstCombinePass"
    )


def test_select_optimize_on_aarch64():
    # clangover on AArch64 needs the flags of the paper's Table 1; the branch is made in the IR.
    flags = [
        "-O3",
        "-mllvm",
        "-select-opti-loop-cycle-gain-threshold=0",
        "-mllvm",
        "-disable-loop-level-heuristics",
        *cross("aarch64-linux-gnu"),
    ]
    _, by = trace("kyber-poly_frommsg-clangover.c", flags, "poly_frommsg", 16, 26)
    assert by == "Optimize selects (select-optimize)"
