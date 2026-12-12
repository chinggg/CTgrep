"""The public walkthrough and help screens are part of the CLI contract."""

import json
import platform
import re
import shutil
from pathlib import Path

import jsonschema
import pytest
from helpers import CLANG, ctgrep, needs_clang, snippet

from ctgrep import cli, passes

ROOT = Path(__file__).parents[1]
SAMPLES = ROOT / "docs/examples/mask"
EXAMPLE = ROOT / "examples/mask"


def walkthrough_output(command):
    """Each step in the README starts with a comment and a shell prompt."""
    readme = (ROOT / "README.md").read_text()
    session = readme.split("```console\n", 1)[1].split("\n```", 1)[0]
    before, prompt, output = session.partition(f"\n$ {command}\n")
    assert prompt and before.splitlines()[-1].startswith("# "), command
    return output.split("\n\n# ", 1)[0]


def test_overview_and_help_command():
    overview = ctgrep("--help")
    assert overview.returncode == 0
    assert ctgrep().stdout == ctgrep("help").stdout == overview.stdout
    assert "ctgrep help scan" in overview.stdout
    assert ctgrep("help", "missing").returncode == 2


@pytest.mark.parametrize("command", ["scan", "ci", "trace", "explain", "doctor", "help"])
def test_help_alias_and_documented_options(command):
    page = ctgrep("help", command)
    assert page.returncode == 0
    assert page.stdout == ctgrep(command, "--help").stdout
    assert f"ctgrep {command} " in page.stdout
    reference = (ROOT / "docs/cli.md").read_text()
    for flag in re.findall(r"--[a-z][a-z-]+", page.stdout):
        assert flag in reference


def test_published_example_data():
    report = json.loads((SAMPLES / "report.json").read_text())
    jsonschema.validate(report, json.loads((ROOT / "docs/report.schema.json").read_text()))
    (finding,) = report["new"]
    (traced,) = json.loads((SAMPLES / "trace.json").read_text())
    assert all(traced[key] == value for key, value in finding.items())
    source = (EXAMPLE / finding["file"]).read_text().splitlines()[finding["line"] - 1]
    assert source[finding["column"] - 1 :].startswith("mask")
    assert traced["passes"][-1]["pass"] == traced["introduced_by"]
    assert traced["passes"][-1]["now"] == ["branch " + finding["instruction"]]


def test_walkthrough_file_previews():
    assert walkthrough_output("cat mask.c") == (EXAMPLE / "mask.c").read_text().rstrip()
    for name in ("summary.md", "report.json"):
        preview = walkthrough_output(f"cat ctgrep-scan/{name}")
        # Only a line containing "..." stands for omitted text.
        parts = re.split(r"^ *\.\.\.$", preview, flags=re.M)
        pattern = ".*".join(re.escape(part) for part in parts)
        assert re.fullmatch(pattern, (SAMPLES / name).read_text().rstrip(), re.S), name


def test_trace_marks_only_the_transition_that_survives(capsys):
    steps = [
        {"pass": "expand", "level": "RTL", "now": ["conditional branch"]},
        {"pass": "fold", "level": "RTL", "now": []},
        {"pass": "expand", "level": "RTL", "now": ["conditional branch"]},
    ]
    assert passes.introducing_step(steps, "cjump") is steps[-1]
    cli._show_passes({"passes": steps, "kind": "cjump"})
    text = capsys.readouterr().out
    assert text.count("introduced here") == 1
    assert text.index("introduced here") > text.index("fold")


@pytest.mark.skipif(
    platform.machine() != "x86_64" or not shutil.which("clang-18") or not shutil.which("make"),
    reason="the walkthrough uses stock Clang 18 and Make on x86-64",
)
def test_walkthrough_matches_terminal_and_saved_trace(tmp_path):
    for name in ("Makefile", "mask.c"):
        shutil.copy(EXAMPLE / name, tmp_path)
    scan = ctgrep("scan", cwd=tmp_path)
    assert scan.returncode == 0, scan
    assert scan.stdout.rstrip() == walkthrough_output("ctgrep scan")
    trace = ctgrep("trace", cwd=tmp_path)
    assert trace.returncode == 0, trace
    assert trace.stdout.rstrip() == walkthrough_output("ctgrep trace")
    assert "mask.c:6:30" in trace.stdout and "introduced here" in trace.stdout
    saved = ctgrep("trace", "--json", "trace.json", cwd=tmp_path)
    assert saved.returncode == 0 and saved.stdout == trace.stdout
    (row,) = json.loads((tmp_path / "trace.json").read_text())
    assert row["passes"] == json.loads((SAMPLES / "trace.json").read_text())[0]["passes"]
    assert row["file"] == row["unit"] == "mask.c"
    listing = ctgrep("explain", cwd=tmp_path)
    assert listing.returncode == 0 and "cjump JCC_1" in listing.stdout
    combined = ctgrep("scan", "--trace", cwd=tmp_path)
    assert combined.returncode == 0 and "introduced here" in combined.stdout
    report = json.loads((tmp_path / "ctgrep-scan/report.json").read_text())
    assert report["new"] == [row]
    control = ctgrep("scan", "--", "make", "CFLAGS=-O0", cwd=tmp_path)
    assert control.returncode == 0 and "0 sites to review" in control.stdout
    empty = ctgrep("trace", "--json", "trace.json", cwd=tmp_path)
    assert empty.returncode == 0 and json.loads((tmp_path / "trace.json").read_text()) == []
    assert "No findings" in ctgrep("explain", cwd=tmp_path).stdout


@pytest.mark.parametrize("command", ["trace", "explain"])
def test_replay_needs_one_local_scan(tmp_path, command):
    missing = ctgrep(command, cwd=tmp_path)
    assert missing.returncode == 2 and "ctgrep scan" in missing.stderr
    (tmp_path / "ctgrep-scan").mkdir()
    (tmp_path / "ctgrep-diff").mkdir()
    ambiguous = ctgrep(command, cwd=tmp_path)
    assert ambiguous.returncode == 2
    assert f"ctgrep {command} ctgrep-diff" in ambiguous.stderr
    assert f"ctgrep {command} ctgrep-scan" in ambiguous.stderr


@needs_clang
def test_replay_filters_and_custom_directory(tmp_path):
    (tmp_path / "poly.c").write_text(snippet("kyber-poly_frommsg-clangover.c").read_text())
    output = "my scan"
    run = ctgrep("scan", "--cc", CLANG, "-o", output, "--file", "poly.c", "--", "-Os", cwd=tmp_path)
    assert run.returncode == 0 and "ctgrep trace 'my scan'" in run.stdout
    for cmd in ("trace", "explain"):
        assert ctgrep(cmd, output, "--at", "poly.c:16", cwd=tmp_path).returncode == 0
        assert ctgrep(cmd, output, "--at", "poly.c:17", cwd=tmp_path).returncode == 2
    assert ctgrep("explain", output, "--function", "poly_frommsg", cwd=tmp_path).returncode == 0
    assert ctgrep("explain", output, "--function", "other", cwd=tmp_path).returncode == 2
    assert ctgrep("trace", f"{output}/report.json", cwd=tmp_path).returncode == 2
    (tmp_path / output / "manifest.json").write_text("[]")
    failed = ctgrep("trace", output, cwd=tmp_path)
    assert failed.returncode == 2 and "inconsistent" in failed.stderr
    (tmp_path / output / "report.json").write_text("[]")
    malformed = ctgrep("explain", output, cwd=tmp_path)
    assert malformed.returncode == 2 and "Run ctgrep scan again" in malformed.stderr
