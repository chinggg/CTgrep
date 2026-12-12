"""One-command workflows, using the project's own toolchain and build configuration."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from helpers import CLANG, GCC, commit, ctgrep, needs_clang, needs_gcc, new_repo, snippet

from ctgrep import vcs
from ctgrep.toolchain import AnalysisError

SIMPLE = "int add(int a, int b) { return a + b; }\n"
REGRESSION = snippet("kyber-poly_frommsg-clangover.c").read_text()
CMAKE = """cmake_minimum_required(VERSION 3.16)
project(example LANGUAGES C)
add_library(example STATIC code.c)
"""
needs_cmake = pytest.mark.skipif(not shutil.which("cmake"), reason="CMake is unavailable")
needs_ninja = pytest.mark.skipif(not shutil.which("ninja"), reason="Ninja is unavailable")


@pytest.fixture(autouse=True)
def project_environment(monkeypatch):
    for name in (
        "CC",
        "CXX",
        "CFLAGS",
        "CXXFLAGS",
        "CMAKE_GENERATOR",
        "CMAKE_EXPORT_COMPILE_COMMANDS",
        "GITHUB_ACTIONS",
        "GITHUB_EVENT_PATH",
        "GITHUB_BASE_REF",
        "CI_COMMIT_BEFORE_SHA",
        "CI_MERGE_REQUEST_DIFF_BASE_SHA",
    ):
        monkeypatch.delenv(name, raising=False)


def check(project, *args, status=0, mode="scan"):
    proc = ctgrep(mode, *args, cwd=project)
    output = project / ("ctgrep-scan" if mode == "scan" else "ctgrep-out")
    assert proc.returncode == status, (proc.stdout, proc.stderr)
    report = json.loads((output / "report.json").read_text())
    assert report["exit_code"] == status
    return report


def database(directory, project, driver, level="-Os"):
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / "compile_commands.json"
    file.write_text(
        json.dumps(
            [{"directory": str(project), "file": "code.c", "arguments": [driver, level, "-c", "code.c"]}]
        )
    )
    return file


@needs_clang
def test_existing_profile_beats_make_and_environment(tmp_path, monkeypatch):
    (tmp_path / "Makefile").write_text("all:\n\t@touch should-not-build\n")
    (tmp_path / "code.c").write_text(REGRESSION)
    nested = tmp_path / "out" / "build" / "my release"
    database(nested, tmp_path, CLANG)
    monkeypatch.setenv("CC", "nonexistent-do-not-use")
    report = check(tmp_path)
    assert report["inputs"]["head"]["method"] == "out/build/my release/compile_commands.json"
    assert report["new"][0]["optimization"] == "-Os"
    assert not (tmp_path / "should-not-build").exists()


@needs_clang
def test_multiple_profiles_require_selection_or_top_level_symlink(tmp_path):
    (tmp_path / "code.c").write_text(REGRESSION)
    release = database(tmp_path / "build/release", tmp_path, CLANG)
    database(tmp_path / "build/debug", tmp_path, CLANG, "-O0")
    result = check(tmp_path, status=2)
    assert all(v in result["build_failures"][0] for v in ("build/debug", "build/release", "--compdb"))
    assert check(tmp_path, "--compdb", "build/debug")["new"] == []
    (tmp_path / "compile_commands.json").symlink_to(release)
    assert check(tmp_path)["new"][0]["optimization"] == "-Os"


@needs_clang
@needs_gcc
def test_project_makefile_can_choose_multiple_compilers(tmp_path):
    (tmp_path / "one.c").write_text(REGRESSION)
    (tmp_path / "two.cpp").write_text(SIMPLE)
    cpp = Path(GCC).name.replace("gcc", "g++")
    if not shutil.which(cpp):
        pytest.skip("missing matching g++")
    (tmp_path / "Makefile").write_text(
        f"CC := {Path(CLANG).name}\nCXX := {cpp}\nall:\n\t$(CC) -Os -c one.c\n\t$(CXX) -O2 -c two.cpp\n"
    )
    report = check(tmp_path)
    assert report["units"] == 2 and report["new"][0]["compiler"] == "clang-18"
    manifest = json.loads((tmp_path / "ctgrep-scan/inventory.json").read_text())
    assert {row["compiler"].split("-")[0] for row in manifest["coverage"]} == {"gcc", "clang"}


@needs_clang
def test_prefix_preserves_argv_output_and_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("CC", Path(CLANG).name)
    monkeypatch.setenv("CFLAGS", "-Os")
    (tmp_path / "code.c").write_text(REGRESSION)
    script = tmp_path / "build library"
    script.write_text(
        '#!/bin/sh\nset -eu\nprintf "%s\\n" "$1"\ntest -z "${CXX+x}"\n"$CC" $CFLAGS -c code.c -o "$2"\n'
    )
    script.chmod(0o755)
    literal = "my target $(touch unexpected) ; $CC"
    result = ctgrep("scan", "--", "./build library", literal, "code file.o", cwd=tmp_path)
    assert result.returncode == 0 and literal in result.stdout, (result.stderr, result.stdout)
    assert not (tmp_path / "unexpected").exists()
    assert (tmp_path / "code file.o").is_file()
    report = json.loads((tmp_path / "ctgrep-scan/report.json").read_text())
    assert report["new"][0]["optimization"] == "-Os"
    assert literal not in json.dumps(report)


@needs_clang
def test_passed_target_ignores_stale_database_and_preserves_flags(tmp_path, monkeypatch):
    database(tmp_path, tmp_path, "stale")
    (tmp_path / "code.c").write_text(REGRESSION)
    (tmp_path / "Makefile").write_text("all:\n\tfalse\nlib:\n\t$(CC) $(CFLAGS) -c code.c\n")
    monkeypatch.setenv("CC", CLANG)
    report = check(tmp_path, "--", "make", "-j2", "lib", "CFLAGS=-Os")
    assert report["new"][0]["optimization"] == "-Os"
    assert check(tmp_path, "--", "make", "all", status=2)["status"] == "error"


@needs_clang
def test_configure_probes_excluded_and_missing_project_files_fail(tmp_path, monkeypatch):
    monkeypatch.setenv("CC", CLANG)
    project = new_repo(tmp_path / "lib", {"kept.c": SIMPLE, "lost.c": SIMPLE})
    commands = (
        'mkdir trial && cp kept.c trial/input.c && (cd trial && "$CC" -c input.c) && '
        'rm trial/input.o trial/input.c && rmdir trial && "$CC" -c kept.c'
    )
    data = check(project, "--", "sh", "-ec", commands)
    assert data["units"] == 1 and data["inputs"]["head"]["temporary"] == 1
    assert "trial/input.c" in (project / "ctgrep-scan/build.log").read_text()
    assert "temporary" in (project / "ctgrep-scan/summary.md").read_text()
    missing = 'cp kept.c generated.c && "$CC" -c lost.c generated.c && rm lost.c lost.o generated.c'
    incomplete = check(project, "--", "sh", "-ec", missing, status=2)
    assert {row["unit"] for row in incomplete["incomplete"]} == {"lost.c", "generated.c"}
    assert incomplete["inputs"]["head"]["temporary"] == 0


@needs_clang
@needs_cmake
@needs_ninja
def test_existing_cmake_ninja_without_export_or_incremental_work(tmp_path, monkeypatch):
    (tmp_path / "CMakeLists.txt").write_text(CMAKE)
    (tmp_path / "code.c").write_text(REGRESSION)
    monkeypatch.setenv("CC", CLANG)
    directory = "my existing build"
    subprocess.run(
        ["cmake", "-B", directory, "-G", "Ninja", "-DCMAKE_C_FLAGS=-Os"], cwd=tmp_path, check=True
    )
    build = ("cmake", "--build", directory)
    subprocess.run(build, cwd=tmp_path, check=True)
    cache = tmp_path / directory / "CMakeCache.txt"
    original = cache.read_bytes()
    for args in ((), ("--compdb", directory), ("--", *build)):
        report = check(tmp_path, *args)
        assert report["new"][0]["optimization"] == "-Os"
    assert cache.read_bytes() == original
    assert not (tmp_path / directory / "compile_commands.json").exists()


@needs_clang
@needs_cmake
def test_makefiles_cache_is_not_silently_reconfigured(tmp_path, monkeypatch):
    (tmp_path / "CMakeLists.txt").write_text(CMAKE)
    (tmp_path / "code.c").write_text(REGRESSION)
    monkeypatch.setenv("CC", CLANG)
    subprocess.run(["cmake", "-B", "build", "-G", "Unix Makefiles"], cwd=tmp_path, check=True)
    cache = tmp_path / "build/CMakeCache.txt"
    before = cache.read_bytes()
    result = check(tmp_path, status=2)
    assert "cmake -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON" in result["build_failures"][0]
    assert before == cache.read_bytes()


@needs_clang
@needs_cmake
@pytest.mark.parametrize("command", [(), ("--", "cmake", "--build", "my build", "--parallel", "2")])
def test_ci_configures_two_new_cmake_builds(tmp_path, monkeypatch, command):
    monkeypatch.setenv("CC", CLANG)
    monkeypatch.setenv("CFLAGS", "-Os")
    repo = new_repo(tmp_path / "library", {"CMakeLists.txt": CMAKE, "code.c": SIMPLE})
    commit(repo, {"code.c": REGRESSION}, "head")
    (repo / "code.c").write_text("keep local modifications")
    report = check(repo, *command, mode="ci", status=1)
    assert (
        report["base"]
        == subprocess.check_output(["git", "rev-parse", "HEAD^"], cwd=repo, text=True).strip()
    )
    assert report["inputs"]["base"]["method"] == report["inputs"]["head"]["method"] == "CMake"
    assert report["new"][0]["optimization"] == "-Os"
    assert (repo / "code.c").read_text() == "keep local modifications"
    assert not (repo / ".ctgrep-build").exists()
    assert not (repo / "my build").exists()


@pytest.mark.parametrize(
    "event",
    [
        {"pull_request": {"base": {"sha": "a" * 40}}, "before": "b" * 40},
        {"merge_group": {"base_sha": "a" * 40}},
        {"before": "a" * 40},
    ],
)
def test_github_base(tmp_path, monkeypatch, event):
    path = tmp_path / "event.json"
    path.write_text(json.dumps(event))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(path))
    assert vcs.default_base("HEAD") == "a" * 40


def test_gitlab_base_and_missing_event(tmp_path, monkeypatch):
    assert vcs.default_base("release") == "release^1"
    monkeypatch.setenv("CI_COMMIT_BEFORE_SHA", "0" * 40)
    with pytest.raises(AnalysisError, match="--base"):
        vcs.default_base("HEAD")
    monkeypatch.setenv("CI_COMMIT_BEFORE_SHA", "b" * 40)
    assert vcs.default_base("HEAD") == "b" * 40
    monkeypatch.setenv("CI_MERGE_REQUEST_DIFF_BASE_SHA", "a" * 40)
    assert vcs.default_base("HEAD") == "a" * 40
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "missing"))
    with pytest.raises(AnalysisError, match="GitHub"):
        vcs.default_base("HEAD")


@needs_clang
@needs_cmake
def test_custom_cmake_script_does_not_cache_ctgrep_drivers(tmp_path, monkeypatch):
    (tmp_path / "CMakeLists.txt").write_text(CMAKE)
    (tmp_path / "code.c").write_text(REGRESSION)
    (tmp_path / "existing-ci.sh").write_text(
        "set -eu\ncmake -S . -B .my-build -DCMAKE_C_FLAGS=-Os\ncmake --build .my-build\n"
    )
    monkeypatch.setenv("CC", Path(CLANG).name)
    report = check(tmp_path, "--", "sh", "existing-ci.sh")
    assert report["new"][0]["optimization"] == "-Os"
    cache = (tmp_path / ".my-build/CMakeCache.txt").read_text()
    assert "ctgrep-scan/drivers" not in cache
    (tmp_path / "ctgrep-scan").rename(tmp_path / "moved")
    (tmp_path / "code.c").write_text(SIMPLE)
    subprocess.run(["cmake", "--build", ".my-build"], cwd=tmp_path, check=True)
    assert check(tmp_path)["new"] == []


@needs_clang
@pytest.mark.skipif(not shutil.which("meson") or not shutil.which("ninja"), reason="Meson requires Ninja")
def test_meson_defaults_and_existing_build(tmp_path, monkeypatch):
    (tmp_path / "meson.build").write_text("project('example', 'c')\nstatic_library('example','code.c')\n")
    (tmp_path / "code.c").write_text(REGRESSION)
    monkeypatch.setenv("CC", CLANG)
    monkeypatch.setenv("CFLAGS", "-Os")
    assert check(tmp_path)["units"] == 1
    subprocess.run(["meson", "setup", "my-profile"], cwd=tmp_path, check=True)
    report = check(tmp_path, "--", "meson", "compile", "-C", "my-profile")
    assert report["units"] == 1 and report["new"][0]["optimization"] == "-Os"
    assert check(tmp_path)["inputs"]["head"]["method"] == "my-profile/compile_commands.json"


@needs_clang
@pytest.mark.skipif(
    not shutil.which("autoreconf") or not shutil.which("aclocal"),
    reason="Autoconf and Automake are required",
)
def test_autotools_from_fresh_tree(tmp_path, monkeypatch):
    (tmp_path / "configure.ac").write_text(
        "AC_INIT([fixture], [1])\nAC_PROG_CC\nAC_CONFIG_FILES([Makefile])\nAC_OUTPUT\n"
    )
    (tmp_path / "Makefile.in").write_text("CC = @CC@\nall:\n\t$(CC) @CFLAGS@ -c code.c\n")
    (tmp_path / "code.c").write_text(REGRESSION)
    monkeypatch.setenv("CC", Path(CLANG).name)
    monkeypatch.setenv("CFLAGS", "-Os")
    assert check(tmp_path)["inputs"]["head"] == {"method": "Autotools", "temporary": 0}
    assert f"CC = {Path(CLANG).name}" in (tmp_path / "Makefile").read_text()
    assert check(tmp_path)["inputs"]["head"]["method"] == "Make"


@needs_clang
def test_ci_uses_whole_event_and_explicit_base_wins(tmp_path, monkeypatch):
    repo = new_repo(tmp_path / "lib", {"code.c": SIMPLE, "Makefile": "all:\n\t$(CC) -Os -c code.c\n"})
    commit(repo, {"code.c": REGRESSION}, "change")
    commit(repo, {"note": "unrelated last commit"}, "head")
    monkeypatch.setenv("CC", CLANG)
    assert check(repo, mode="ci")["known"] == 1
    sha = subprocess.check_output(["git", "rev-parse", "base"], cwd=repo, text=True).strip()
    monkeypatch.setenv("CI_MERGE_REQUEST_DIFF_BASE_SHA", sha)
    assert check(repo, mode="ci", status=1)["base"] == sha
    monkeypatch.setenv("CI_MERGE_REQUEST_DIFF_BASE_SHA", "0" * 40)
    assert check(repo, "--base", "change", mode="ci")["known"] == 1
    assert check(repo, mode="ci", status=2)["status"] == "error"


def test_invalid_or_empty_input_never_falls_back_to_unrelated_build(tmp_path):
    result = check(tmp_path, status=2)
    assert "--compdb" in result["build_failures"][0]
    assert ctgrep("scan", "--build", "true", "--", "false", cwd=tmp_path).returncode == 2
    assert ctgrep("scan", "--", cwd=tmp_path).returncode == 2
    (tmp_path / "Makefile").write_text("all:\n\t@touch should-not-build\n")
    (tmp_path / "compile_commands.json").write_text("not JSON")
    assert check(tmp_path, status=2)["status"] == "error"
    assert not (tmp_path / "should-not-build").exists()


@needs_clang
def test_ci_build_paths_follow_the_checkout_and_subproject(tmp_path, monkeypatch):
    makefile = (
        "all:\n"
        '\t@test "$(CURDIR)" = "$(PWD)"\n'
        '\t@test "$(CURDIR)" = "$(GITHUB_WORKSPACE)/lib"\n'
        '\t@test "$(CURDIR)" = "$(CI_PROJECT_DIR)/lib"\n'
        '\t$(CC) -Os -c "$(GITHUB_WORKSPACE)/lib/code.c" -o sample.o\n'
    )
    repo = new_repo(tmp_path / "repo", {"top": "top"})
    (repo / "lib").mkdir()
    commit(repo, {"lib/Makefile": makefile, "lib/code.c": SIMPLE}, "previous")
    commit(repo, {"lib/code.c": REGRESSION}, "head")
    monkeypatch.setenv("CC", CLANG)
    monkeypatch.setenv("GITHUB_WORKSPACE", str(repo))
    monkeypatch.setenv("CI_PROJECT_DIR", str(repo))
    data = check(repo, "-C", "lib", mode="ci", status=1)
    assert data["new"][0]["file"] == "lib/code.c"
    assert not (repo / "lib/sample.o").exists()


@needs_clang
@pytest.mark.skipif(
    not shutil.which("autoreconf") or not shutil.which("aclocal"),
    reason="Autoconf and Automake are required",
)
def test_ci_bootstraps_make_before_running_the_requested_target(tmp_path, monkeypatch):
    repo = new_repo(
        tmp_path / "lib",
        {
            "configure.ac": "AC_INIT([fixture], [1])\nAC_PROG_CC\nAC_CONFIG_FILES([Makefile])\nAC_OUTPUT\n",
            "Makefile.in": "all:\n\tfalse\nlibonly:\n\t@CC@ -Os -c code.c\n",
            "code.c": SIMPLE,
        },
    )
    commit(repo, {"code.c": REGRESSION}, "head")
    monkeypatch.setenv("CC", Path(CLANG).name)
    report = check(repo, "--", "make", "-j2", "libonly", mode="ci", status=1)
    assert report["inputs"]["head"]["method"] == "Autotools"
    assert not (repo / "configure").exists()


@needs_clang
@pytest.mark.skipif(not shutil.which("meson") or not shutil.which("ninja"), reason="Meson requires Ninja")
def test_ci_creates_requested_meson_directory(tmp_path, monkeypatch):
    repo = new_repo(
        tmp_path / "lib",
        {
            "meson.build": "project('lib', 'c')\nstatic_library('example','code.c')\n",
            "code.c": SIMPLE,
        },
    )
    commit(repo, {"code.c": REGRESSION}, "head")
    monkeypatch.setenv("CC", CLANG)
    monkeypatch.setenv("CFLAGS", "-Os")
    report = check(repo, "--", "meson", "compile", "-C", "output", mode="ci", status=1)
    assert report["inputs"]["head"]["method"] == "Meson"
    assert not (repo / "output").exists()
