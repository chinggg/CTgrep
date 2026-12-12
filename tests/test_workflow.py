"""Public commands in temporary projects, including incomplete analyses."""

import json
import shlex
import shutil
from pathlib import Path

import pytest
from helpers import CLANG, commit, ctgrep, needs_clang, new_repo, snippet

SIMPLE = "int add(int a, int b) { return a + b; }\n"
EXAMPLE = "kyber-poly_frommsg-clangover.c"


def read(directory, name="report.json"):
    return json.loads((directory / name).read_bytes())


def database(root, *entries):
    (root / "compile_commands.json").write_text(json.dumps(entries))


def command(root, source, *extra):
    return {"directory": str(root), "file": source, "arguments": [CLANG, "-c", "-O2", source, *extra]}


def scan(root, out, *options, status=0):
    proc = ctgrep("scan", "-C", root, "-o", out, *options)
    assert proc.returncode == status, (proc.stderr, proc.stdout)
    result = read(out)
    assert result["exit_code"] == status
    invocation = read(out, "report.sarif")["runs"][0]["invocations"][0]
    assert invocation["executionSuccessful"] == (status != 2)
    assert read(out, "inventory.json")["complete"] == (status != 2)
    return result


@needs_clang
def test_saved_inventory_moves_between_worktrees(tmp_path):
    base = tmp_path / "before"
    head = tmp_path / "after"
    base.mkdir()
    head.mkdir()
    example = snippet(EXAMPLE).read_text()
    (base / "poly.c").write_text(example)
    (head / "poly.c").write_text("/* moved down */\n\n" + example)
    original = tmp_path / "first"
    options = ["--cc", CLANG, "--file", "poly.c", "--", "-Os"]
    result = scan(base, original, *options)
    assert result["status"] == "review"
    assert result["new"][0]["line"] == 16
    assert str(base) not in (original / "inventory.json").read_text()
    moved = scan(head, tmp_path / "moved", "--baseline", original, *options)
    assert (moved["known"], moved["new"], moved["resolved"]) == (1, [], 0)
    (head / "poly.c").write_text(SIMPLE)
    fixed = scan(head, tmp_path / "fixed", "--baseline", original / "inventory.json", *options)
    assert (fixed["known"], fixed["resolved"]) == (0, 1)
    result = scan(base, tmp_path / "review", "--fail-on", "new", *options, status=1)
    assert result["status"] == "review"
    result = scan(base, tmp_path / "new", "--baseline", tmp_path / "fixed", *options, status=1)
    assert result["status"] == "regression"
    result = scan(
        base, tmp_path / "advisory", "--baseline", tmp_path / "fixed", "--fail-on", "never", *options
    )
    assert result["status"] == "regression" and len(result["new"]) == 1


@needs_clang
def test_database_response_files_and_side_outputs(tmp_path):
    lib = tmp_path / "space in library"
    lib.mkdir()
    (lib / "one file.c").write_text(SIMPLE)
    (lib / "c++ unit.cpp").write_text("template<class T> T add(T x, T y) { return x+y; }\n")
    for output in ["unit.o", "unit.d", "unit.json", "diag.log"]:
        (lib / output).write_text("original")
    (lib / "cc.rsp").write_text(
        '-c -Os "one file.c" -o unit.o -MMD -MFunit.d -MJunit.json -serialize-diagnostics diag.log'
    )
    first = command(lib, "one file.c") | {"arguments": ["ccache", CLANG, "@cc.rsp"]}
    second = {
        "directory": str(lib),
        "file": "c++ unit.cpp",
        "command": shlex.join([CLANG, "-std=c++17", "-c", "c++ unit.cpp", "-oother.o"]),
    }
    database(lib, first, second, first, command(lib, "assembly.S"))
    out = tmp_path / "results"
    result = scan(lib, out, "--compdb", ".", "--levels", "O1", "O2")
    assert result["units"] == 6
    assert {row["variant"] for row in read(out, "inventory.json")["coverage"]} == {"O1", "O2", "build"}
    assert all(
        (lib / path).read_text() == "original" for path in ["unit.o", "unit.d", "unit.json", "diag.log"]
    )
    assert not (lib / "other.o").exists()


@needs_clang
def test_partial_results_never_pass_or_become_a_baseline(tmp_path):
    (tmp_path / "first.c").write_text(snippet(EXAMPLE).read_text())
    database(tmp_path, command(tmp_path, "first.c"), command(tmp_path, "missing.c"))
    args = ("--compdb", ".", "--fail-on", "never")
    out = tmp_path / "partial"
    data = scan(tmp_path, out, *args, status=2)
    assert data["status"] == "incomplete" and len(data["new"]) == 1
    assert data["incomplete"][0]["unit"] == "missing.c"
    database(tmp_path, command(tmp_path, "first.c"))
    result = scan(tmp_path, tmp_path / "bad", "--baseline", out, *args, status=2)
    assert "complete scan" in result["build_failures"][0]


@needs_clang
def test_missing_unit_and_lto_are_visible(tmp_path):
    a = command(tmp_path, "a.c")
    b = command(tmp_path, "b.c")
    for name in ("a.c", "b.c"):
        (tmp_path / name).write_text(SIMPLE)
    database(tmp_path, a, b)
    scan(tmp_path, tmp_path / "base", "--compdb", ".")
    database(tmp_path, a)
    result = scan(tmp_path, tmp_path / "head", "--compdb", ".", "--baseline", tmp_path / "base", status=2)
    assert [row["unit"] for row in result["incomplete"]] == ["b.c"]
    (tmp_path / "b.c").unlink()
    result = scan(tmp_path, tmp_path / "deleted", "--compdb", ".", "--baseline", tmp_path / "base")
    assert result["status"] == "pass"
    data = scan(tmp_path, tmp_path / "lto", "--cc", CLANG, "--file", "a.c", "--", "-flto=thin", status=2)
    assert "LTO" in data["incomplete"][0]["error"]


@needs_clang
def test_manifest_and_replay_use_only_the_latest_scan(tmp_path):
    src = tmp_path / "poly.c"
    src.write_text(snippet(EXAMPLE).read_text())
    out = tmp_path / "result"
    args = ("--cc", CLANG, "--file", src.name)
    first = scan(tmp_path, out, *args, "--", "-Os")
    record = out / first["new"][0]["record"]
    assert "cjump" in ctgrep("explain", record, "--function", "poly_frommsg").stdout
    trace = tmp_path / "trace.json"
    ok = ctgrep("trace", out, "--at", "poly.c:16:26", "--json", trace)
    assert ok.returncode == 0 and json.loads(trace.read_text())[0]["introduced_by"]
    assert ctgrep("trace", out, "--at", "poly.c:99").returncode == 2
    src.write_text(SIMPLE)
    assert "changed since the scan" in ctgrep("trace", out).stderr
    scan(tmp_path, out, *args, "--", "-O1")
    assert len(read(out, "manifest.json")) == 1
    replay = ctgrep("trace", out)
    assert replay.returncode == 0 and not replay.stdout


@pytest.mark.parametrize(
    "entry",
    [
        None,
        {"directory": 1, "file": "f.c"},
        {"file": "f.c", "directory": "/", "command": None},
        {"directory": "/", "file": "f.c", "arguments": [1]},
    ],
)
def test_bad_input_produces_an_error_report(tmp_path, entry):
    database(tmp_path, entry)
    result = scan(tmp_path, tmp_path / "out", "--compdb", ".", status=2)
    assert result["status"] == "error" and result["build_failures"]


def test_bad_baseline_and_empty_capture_are_errors(tmp_path):
    baseline = tmp_path / "fake.json"
    baseline.write_text('{"schema":"ctgrep.inventory/1","coverage":[1]}')
    result = scan(
        tmp_path, tmp_path / "out", "--baseline", baseline, "--cc", "true", "--build", "true", status=2
    )
    assert "baseline" in result["build_failures"][0]
    assert "No C/C++" in result["build_failures"][1]


def test_ci_rejects_stale_database_and_preserves_checkout(tmp_path):
    repo = new_repo(tmp_path / "repo", {"file.c": SIMPLE})
    database(repo, command(repo, "file.c") | {"arguments": ["true", "-c", "file.c"]})
    commit(repo, {"file.c": "// changed\n" + SIMPLE}, "head")
    (repo / "file.c").write_text("keep my uncommitted changes")
    (repo / "untracked").write_text("mine")
    out = tmp_path / "result"
    for base, reason in (("bad-ref", "Cannot resolve"), ("head", "outside the temporary checkout")):
        result = ctgrep("ci", "-C", repo, "--base", base, "--compdb", ".", "-o", out)
        assert result.returncode == 2 and reason in read(out)["build_failures"][0]
        assert (repo / "file.c").read_text() == "keep my uncommitted changes"
        assert (repo / "untracked").read_text() == "mine"


@needs_clang
@pytest.mark.skipif(not shutil.which("cmake"), reason="CMake is unavailable")
def test_cmake_configures_isolated_commits(tmp_path):
    repo = new_repo(
        tmp_path / "library",
        {
            "CMakeLists.txt": "cmake_minimum_required(VERSION 3.16)\nproject(library LANGUAGES C)\nadd_library(lib STATIC poly.c)\n",
            "poly.c": SIMPLE,
        },
    )
    commit(repo, {"poly.c": snippet(EXAMPLE).read_text()}, "candidate")
    out = tmp_path / "result"
    result = ctgrep(
        "ci",
        "-C",
        repo,
        "--cc",
        CLANG,
        "--base",
        "base",
        "-o",
        out,
        "--configure",
        "cmake -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DCMAKE_BUILD_TYPE=Release",
        "--compdb",
        "build",
    )
    assert result.returncode == 1, (result.stderr, result.stdout)
    (finding,) = read(out)["new"]
    assert finding["file"] == "poly.c" and (out / finding["record"]).is_file()
    assert not (repo / "build").exists()


@needs_clang
def test_scan_cannot_overwrite_its_own_baseline(tmp_path):
    source = tmp_path / "fixture.c"
    source.write_text(SIMPLE)
    args = ("scan", "--cc", CLANG, "--file", source.name)
    flags = ("--", "-Os")
    assert ctgrep(*args, *flags, cwd=tmp_path).returncode == 0
    output = tmp_path / "ctgrep-scan"
    alias = tmp_path / "alias"
    alias.symlink_to(output, target_is_directory=True)
    old = {file: file.read_bytes() for file in output.rglob("*") if file.is_file()}
    source.write_text(snippet(EXAMPLE).read_text())
    for baseline in (output / "inventory.json", output, alias, alias / "inventory.json"):
        proc = ctgrep(*args, "--baseline", baseline, *flags, cwd=tmp_path)
        assert proc.returncode == 1 and read(tmp_path / "ctgrep-diff")["status"] == "regression"
        proc = ctgrep(*args, "--baseline", baseline, "-o", output, *flags, cwd=tmp_path)
        assert proc.returncode == 2 and "-o pr-review" in proc.stderr
        assert old == {file: file.read_bytes() for file in output.rglob("*") if file.is_file()}
    for _ in range(2):
        proc = ctgrep(*args, "--baseline", alias, "-o", "pr-review", *flags, cwd=tmp_path)
        assert proc.returncode == 1 and read(tmp_path / "pr-review")["status"] == "regression"


@needs_clang
def test_ci_from_a_hook_uses_the_project_checkout(tmp_path, monkeypatch):
    elsewhere = new_repo(tmp_path / "elsewhere", {"keep.txt": "leave me alone"})
    repo = new_repo(tmp_path / "repo", {"root.txt": "ok"})
    lib = repo / "some lib"
    lib.mkdir()
    commit(repo, {"some lib/a.c": SIMPLE}, "previous")
    commit(repo, {"some lib/a.c": snippet(EXAMPLE).read_text()}, "candidate")
    monkeypatch.setenv("GIT_DIR", str(elsewhere / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(elsewhere))
    out = tmp_path / "result"
    result = ctgrep(
        "ci",
        "-C",
        lib,
        "--cc",
        CLANG,
        "--base",
        "previous",
        "-o",
        out,
        "--build",
        'test -f "$(git rev-parse --show-toplevel)/root.txt" && $CC -Os -c a.c',
    )
    assert result.returncode == 1, (result.stderr, result.stdout)
    assert read(out)["new"][0]["file"] == "some lib/a.c"
    assert (elsewhere / "keep.txt").read_text() == "leave me alone"


@needs_clang
def test_static_and_shared_builds_share_a_review_site(tmp_path):
    project = tmp_path / "my library"
    project.mkdir()
    (project / "poly.c").write_text(snippet(EXAMPLE).read_text())
    out = tmp_path / "review"
    driver = Path(CLANG).name
    data = scan(
        project,
        out,
        "--cc",
        driver,
        "--configure",
        'echo "$CC" > saved-cc',
        "--build",
        "$CC -Os -c poly.c -o poly.o && $CC -Os -fPIC -DPIC -c poly.c -o shared.o",
    )
    # A subsequent plain Make invocation should resolve the selected compiler.
    assert (project / "saved-cc").read_text().strip() == driver
    assert data["units"] == 2 and len(data["new"]) == 1
    finding = data["new"][0]
    assert len(finding["other_records"]) == 1
    assert all((out / path).exists() for path in [finding["record"], *finding["other_records"]])
    assert len(read(out, "report.sarif")["runs"][0]["results"]) == 1
    assert len(read(out, "inventory.json")["findings"]) == 2
    assert "(2 compilations)" in (out / "summary.md").read_text()
    trace = tmp_path / "trace.json"
    assert ctgrep("trace", out, "--json", trace).returncode == 0
    assert len(json.loads(trace.read_text())) == 1
    assert ctgrep("explain", out).stdout.count("poly_frommsg [") == 1
    rerun = scan(
        project,
        tmp_path / "rerun",
        "--cc",
        driver,
        "--baseline",
        out,
        "--build",
        "$CC -Os -c poly.c && $CC -Os -fPIC -DPIC -c poly.c",
    )
    assert rerun["known"] == 1 and rerun["new"] == []
    assert ctgrep("trace", tmp_path / "rerun", "--json", trace).returncode == 0
    assert json.loads(trace.read_text()) == []


@needs_clang
def test_disposable_ci_records_explain_how_to_replay(tmp_path):
    repo = new_repo(tmp_path / "repo", {"file.c": SIMPLE})
    commit(repo, {"file.c": snippet(EXAMPLE).read_text()}, "candidate")
    out = tmp_path / "review"
    result = ctgrep(
        "ci", "-C", repo, "--base", "base", "--cc", CLANG, "-o", out, "--file", "file.c", "--", "-Os"
    )
    assert result.returncode == 1
    record = out / read(out)["new"][0]["record"]
    assert "ctgrep scan" in ctgrep("explain", record).stderr
    assert "ctgrep scan" in ctgrep("trace", out).stderr


def test_snapshot_before_a_pass_is_not_attributed_to_that_pass():
    from ctgrep.passes import introduced_by

    steps = [
        {"pass": "incoming", "now": ["conditional branch"], "before": True},
        {"pass": "lower", "now": ["branch JCC_1"]},
    ]
    assert introduced_by(steps, "cjump") is None
    steps.extend([{"pass": "combine", "now": []}, {"pass": "expand", "now": ["conditional branch"]}])
    assert introduced_by(steps, "cjump") == "expand"


@needs_clang
def test_reproducible_build_keeps_local_locations_and_file_macro(tmp_path):
    build = tmp_path / "out of tree"
    source = tmp_path / "src/poly.c"
    build.mkdir()
    source.parent.mkdir()
    source.write_text(
        snippet(EXAMPLE).read_text()
        + '\n_Static_assert(__builtin_strcmp(__FILE__, "/virtual/src/poly.c") == 0, "mapped macro");\n'
    )
    entry = command(
        build,
        str(source),
        "-Os",
        f"-ffile-prefix-map={tmp_path}=/virtual",
        f"-fdebug-prefix-map={source.parent}=/debug",
        "-fdebug-compilation-dir=/debug/build",
    )
    database(build, entry)
    out = tmp_path / "result"
    result = scan(tmp_path, out, "--compdb", build)
    (row,) = result["new"]
    assert row["file"] == row["unit"] == "src/poly.c"
    assert row["line"] == 16
    replay = ctgrep("trace", out, "--at", "src/poly.c:16:26")
    assert replay.returncode == 0 and "X86 cmov Conversion" in replay.stdout
    # Earlier records stored the build directory but omitted the source root.
    record_path = out / row["record"]
    record = json.loads(record_path.read_text())
    del record["project_root"]
    record_path.write_text(json.dumps(record))
    legacy = ctgrep("trace", out)
    assert legacy.returncode == 0 and legacy.stdout == replay.stdout
    assert "/virtual" not in (out / "report.sarif").read_text()


@needs_clang
def test_same_location_explains_only_the_new_predicate(tmp_path):
    path = tmp_path / "merged.c"
    path.write_text(snippet("select-merged-into-public-if.c").read_text())
    out = tmp_path / "analysis"
    report = scan(
        tmp_path,
        out,
        "--trace",
        "--cc",
        CLANG,
        "--file",
        path.name,
        "--",
        "-O2",
        "-target",
        "x86_64-linux-gnu",
        "-mllvm",
        "--x86-cmov-converter-force-all",
    )
    (row,) = report["new"]
    assert row["predicate"] == {"source_parameter": 4, "machine_parameter": 3}
    assert row["introduced_by"].startswith("X86 cmov Conversion")
    assert "parameter 4 → 3" in (out / "summary.md").read_text()
    listing = ctgrep("explain", out / row["record"])
    assert listing.returncode == 0
    assert listing.stdout.count("cjump") == 1
    assert listing.stdout.count("JCC_1") >= 2


@needs_clang
def test_explain_and_trace_reject_a_changed_include(tmp_path):
    header = tmp_path / "implementation.h"
    header.write_text(snippet(EXAMPLE).read_text())
    src = tmp_path / "wrapper.c"
    src.write_text('#include "implementation.h"\n')
    out = tmp_path / "review"
    result = scan(tmp_path, out, "--cc", CLANG, "--file", src.name, "--", "-Os")
    record = out / result["new"][0]["record"]
    header.write_text(SIMPLE)
    for command in ["explain", "trace"]:
        response = ctgrep(command, record)
        assert response.returncode == 2 and "did not reproduce" in response.stderr


@needs_clang
def test_report_distinguishes_build_options_without_publishing_flags(tmp_path):
    (tmp_path / "source.c").write_text(snippet(EXAMPLE).read_text())
    database(
        tmp_path,
        command(tmp_path, "source.c", "-DSAMPLE_PRIVATE_MACRO=7", "-Os"),
        command(tmp_path, "source.c", "-DSAMPLE_PRIVATE_MACRO=8", "-O3"),
    )
    out = tmp_path / "review"
    result = scan(tmp_path, out, "--compdb", ".")
    assert result["units"] == 2
    assert {row["optimization"] for row in result["new"]} == {"-Os", "-O3"}
    assert "build -Os" in (out / "summary.md").read_text()
    assert "build -O3" in (out / "report.sarif").read_text()
    for name in ["report.json", "inventory.json", "report.sarif", "summary.md"]:
        assert "SAMPLE_PRIVATE_MACRO" not in (out / name).read_text()
