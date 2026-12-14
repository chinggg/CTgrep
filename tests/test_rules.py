"""The two oracles on real snippets (most from the paper's ground truth), compiled by a real clang."""

import subprocess

import pytest
from helpers import CLANG, X86, analyze, cross, needs_clang, snippet, where

pytestmark = needs_clang
CMOV_TO_BRANCH = ["-mllvm", "--x86-cmov-converter-force-all"]


def test_mask_select_turned_into_branch():
    # BINSEC sort2_multiplex: both masked selections become a jump under cmov conversion.
    findings, _ = analyze("binsec-sort2_multiplex-x8664.c", ["-O2", *CMOV_TO_BRANCH, *X86])
    assert where(findings, "cjump") == {("sort2_multiplex", 4, 17), ("sort2_multiplex", 5, 17)}


def test_selected_table_address():
    # wolfSSL Base64_Char2Val: a cmov picks the table index, then one load.
    findings, _ = analyze("wolfssl-Base64_Char2Val-x8664.c", ["-O2", *X86])
    assert where(findings, "mmem") == {("Base64_Char2Val", 52, 7)}
    assert findings[0].instruction.startswith("MOVZX32rm8") and findings[0].select[3].startswith("CMOV64rr")


def test_source_branches_are_not_findings():
    # gen_e has loops and ifs on every line around the leaking mask; only the mask is reported.
    findings, totals = analyze("godbolt-crypto_uint32_signed_negative_mask-x8664.c", ["-O1", *X86])
    assert where(findings) == {("gen_e", 101, 28)}
    assert totals["source"] == 7


@pytest.mark.parametrize("level", ["-O1", "-Os", "-O2", "-O3"])
def test_clangover(level):
    # Kyber reference poly_frommsg: clang >= 15 branches on the message bit on x86 (Purnal, 2024).
    findings, _ = analyze("kyber-poly_frommsg-clangover.c", [level, *X86])
    assert where(findings) == {("poly_frommsg", 16, 26)}


@pytest.mark.parametrize(
    "target", ["aarch64-linux-gnu", "riscv64-linux-gnu", "mips64-linux-gnu", "mipsel-linux-gnu"]
)
def test_other_targets_need_no_instruction_table(target):
    # BearSSL modpow: mask = -EQ(u, bits) becomes a branch on the secret `bits`. Conditional
    # branches are recognized from the block structure, the same way on every target.
    findings, _ = analyze("bearssl-modpow_opt-x86i386.c", ["-O3", *cross(target)])
    assert where(findings, "cjump") == {("br_i62_modpow_opt", 35, 27)}


def test_macro_call_site_is_not_exempt():
    # HACL* point_mul selects a table entry with a mask inside KRML_MAYBE_FOR15(...). clang compares
    # the secret window with 1..15 and branches. Every token of the macro has the location of
    # the macro call, where the source also calls a function; that must not hide the branch.
    findings, _ = analyze("hacl-point_mul-x8664.c", ["-O2", *X86])
    assert ("point_mul", 130, 5) in where(findings, "cjump")


def test_division_fast_path_is_reported():
    # x86-64 tests whether a 64-bit division fits in 32 bits: a branch on the operands at the '/'.
    findings, _ = analyze("bearssl-modpow_opt-x86i386.c", ["-O2", *X86])
    assert ("br_i62_modpow_opt", 26, 18) in where(findings, "cjump")


def test_vectorized_loop_is_not_a_finding():
    # The vector loop's back edge has no debug location in LLVM. It must not be reported at
    # the location of the instruction before it (the loop body).
    findings, totals = analyze("xor-loop.c", ["-O2", *X86])
    assert findings == [] and totals["unlocated"] >= 1 and totals["source"] >= 1


def test_stack_protector_check_is_a_guard():
    findings, totals = analyze("stack-buffer.c", ["-O2", "-fstack-protector-all", *X86])
    assert findings == [] and totals["guards"] == 1


def test_select_merged_into_a_source_branch():
    # `if (pub > 0) r = (x&m) | (y&~m);`: clang speculates the selection into the `if` and the cmov
    # converter turns it into a branch on the secret `bit` that carries the location of the `if`.
    example = "select-merged-into-public-if.c"
    flags = ["-O2", *CMOV_TO_BRANCH, *X86]
    (finding,), counts = analyze(example, flags)
    assert (finding.line, finding.column, finding.basis) == (13, 7, "predicate")
    assert finding.predicate == {"source_parameter": 4, "machine_parameter": 3}
    assert counts["source"] + 1 == counts["branches"]
    protected, _ = analyze(example, [*flags, "-DBARRIER"])
    assert not protected


@pytest.mark.parametrize(
    "target",
    [
        "x86_64-linux-gnu",
        "aarch64-linux-gnu",
        "arm-linux-gnueabihf",
        "mips64-linux-gnu",
        "mips-linux-gnu",
        "mipsel-linux-gnu",
    ],
)
def test_selected_address_across_instruction_sets(target):
    findings, _ = analyze("bearssl-modpow_opt-x8664.c", ["-O1", *cross(target)])
    assert ("br_i62_modpow_opt", 26, 31) in where(findings, "mmem")


@pytest.mark.parametrize(
    "target",
    [["aarch64-linux-gnu"], ["riscv64-linux-gnu", "-march=rv64gc_zicond"]],
    ids=["aarch64", "riscv64-zicond"],
)
def test_machine_outliner_keeps_selected_addresses(target):
    # At -Oz the MachineOutliner moves the load (AArch64) or the selection (RISC-V)
    # into OUTLINED_FUNCTION_N without source locations. Expect the sites of -Os.
    flags = [*cross(target[0]), *target[1:]]
    src = snippet("outlined-selected-load.c")
    asm = subprocess.run(
        [CLANG, "-Oz", *flags, "-g", "-S", "-o", "-", src], capture_output=True, text=True, check=True
    ).stdout
    assert "OUTLINED_FUNCTION_" in asm
    small, _ = analyze(src.name, ["-Os", *flags])
    smallest, _ = analyze(src.name, ["-Oz", *flags])
    assert {"index0", "index1", "index2"} <= {f for f, _, _ in where(small, "mmem")}
    assert where(smallest, "mmem") == where(small, "mmem")
    assert not {f for f, _, _ in where(smallest) if f.startswith("value")}
