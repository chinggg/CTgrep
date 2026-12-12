"""`ctgrep ci` and `ctgrep scan` end to end on generated repositories."""

import json

from helpers import CLANG, GCC, ci, ctgrep, needs_clang, needs_gcc, new_repo, snippet

pytestmark = needs_clang
SIMPLE = "unsigned long f(unsigned long x, unsigned long y) { return x + y; }\n"
CMOV_TO_BRANCH = "-mllvm --x86-cmov-converter-force-all"


def test_removed_barrier_is_a_new_finding_with_its_pass(tmp_path):
    leaky = snippet("binsec-sort2_multiplex-x8664.c").read_text()
    fixed = leaky.replace("  out2[0]", '  __asm__("" : "+r"(c));\n  out2[0]')
    rc, report = ci(tmp_path, {"s.c": fixed}, {"s.c": leaky}, f"$CC -v -O2 {CMOV_TO_BRANCH} -c s.c -o s.o")
    assert rc == 1 and report["status"] == "regression"
    assert {f["line"] for f in report["new"]} == {4, 5}
    assert {f["introduced_by"] for f in report["new"]} == {"X86 cmov Conversion (x86-cmov-conversion)"}
    assert "X86 cmov Conversion" in (tmp_path / "out/summary.md").read_text()


def test_ordinary_loop_passes(tmp_path):
    rc, report = ci(
        tmp_path,
        {"s.c": SIMPLE},
        {"s.c": SIMPLE + snippet("xor-loop.c").read_text()},
        "$CC -O2 -c s.c -o s.o",
    )
    assert rc == 0 and report["status"] == "pass" and report["new"] == []
    assert [n["function"] for n in report["notes"]] == ["xor_into"]  # branches without a location: a note


def test_known_finding_stays_known_when_code_moves(tmp_path):
    leaky = snippet("binsec-sort2_multiplex-x8664.c").read_text()
    rc, report = ci(
        tmp_path,
        {"s.c": leaky},
        {"s.c": "/* moved */\n\n" + leaky.replace("out2", "renamed")},
        f"$CC -O2 {CMOV_TO_BRANCH} -c s.c -o s.o",
    )
    assert rc == 0 and report["known"] == 2 and report["new"] == []


def test_build_that_names_cc_itself_is_built_with_the_given_clang(tmp_path):
    rc, report = ci(tmp_path, {"s.c": SIMPLE}, {"s.c": "// edit\n" + SIMPLE}, "cc -O2 -c s.c -o s.o")
    assert rc == 0 and report["units"] == 1 and "clang" in report["configs"][0]


@needs_gcc
def test_gcc_uses_its_own_compiler_passes(tmp_path):
    rc, report = ci(
        tmp_path, {"s.c": SIMPLE}, {"s.c": "// edit\n" + SIMPLE}, "$CC -O2 -c s.c -o s.o", cc=GCC
    )
    assert rc == 0 and report["status"] == "pass"
    assert report["units"] == 1 and "gcc" in report["configs"][0].lower()


def test_scan_lists_findings_and_reports_a_failed_build(tmp_path):
    repo = new_repo(tmp_path / "repo", {"poly.c": snippet("kyber-poly_frommsg-clangover.c").read_text()})
    r = ctgrep(
        "scan",
        "-C",
        repo,
        "-o",
        tmp_path / "scan",
        "--cc",
        CLANG,
        "--levels",
        "O1",
        "--build",
        "$CC -Os -c poly.c -o poly.o",
    )
    inventory = json.loads((tmp_path / "scan/inventory.json").read_text())
    assert r.returncode == 0 and {(f["variant"], f["line"]) for f in inventory["findings"]} == {
        ("build", 16),
        ("O1", 16),
    }
    r = ctgrep("trace", tmp_path / "scan", "--at", "poly.c:16")
    assert "X86 cmov Conversion" in r.stdout and "introduced here" in r.stdout
    r = ctgrep("scan", "-C", repo, "-o", tmp_path / "scan2", "--cc", CLANG, "--build", "$CC -c missing.c")
    assert r.returncode == 2 and "build failed" in r.stderr
