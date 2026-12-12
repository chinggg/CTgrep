"""Contract checks shared by CI, local review and GitHub code scanning."""

import json
import subprocess
from pathlib import Path

import jsonschema
import pytest
import yaml

from ctgrep import report
from ctgrep.match import Comparison, Revision, compare_inventories

ROOT = Path(__file__).parents[1]
SCHEMA = json.loads((ROOT / "docs" / "report.schema.json").read_text())


def record(root):
    source = root / "table #1%,:.c"
    source.write_text("return array[i] | x; /* <b> */\n")
    finding = dict(
        kind="mmem",
        function="func",
        file=str(source),
        line=1,
        column=8,
        basis="arithmetic",
        instruction="load",
        select=[str(source), 1, 14, "cmov"],
    )
    return dict(
        source=str(source),
        variant="build",
        target="target",
        family="clang",
        major=18,
        functions=[dict(function="func", unlocated=1)],
        compiler_version="Clang 18",
        _path="unit.json",
        findings=[finding],
        totals={"unlocated": 1},
    )


def test_formats_share_one_result(tmp_path):
    inventory = Revision([record(tmp_path)], str(tmp_path)).inventory()
    comparison = compare_inventories(None, inventory, str(tmp_path))
    result = report.write(tmp_path, str(tmp_path), inventory, comparison, [], fail_on="new", limit=1)
    jsonschema.validate(result, SCHEMA)
    assert result["exit_code"] == 1
    summary = (tmp_path / "summary.md").read_text()
    assert "&#124;" in summary and "&lt;b&gt;" in summary
    assert "cmov at table" in summary and "load" in summary
    (run,) = json.loads((tmp_path / "report.sarif").read_text())["runs"]
    assert run["invocations"][0]["executionSuccessful"] is True
    (row,) = run["results"]
    assert row["ruleId"] == "mmem"
    assert row["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "table%20%231%25%2C%3A.c"
    assert row["relatedLocations"][0]["physicalLocation"]["region"]["startColumn"] == 14
    assert row["partialFingerprints"]["ctgrep/v1"] == result["new"][0]["fingerprint"]
    (annotation,) = report.github_annotations(result, 1)
    assert annotation.startswith("::error file=table #1%25%2C%3A.c,line=1,col=8,title=CTgrep mmem::")


def test_failures_have_priority_and_are_escaped(tmp_path):
    error = "build failed\n::warning::different command\r%"
    inventory = Revision([], str(tmp_path)).inventory()
    result = report.write(
        tmp_path, str(tmp_path), inventory, Comparison(), [error], fail_on="never", limit=1
    )
    jsonschema.validate(result, SCHEMA)
    assert result["status"] == "error" and result["exit_code"] == 2
    assert list(report.github_annotations(result, 1)) == [
        "::error title=CTgrep::build failed%0A::warning::different command%0D%25"
    ]


@pytest.mark.parametrize("fail_on", ["new", "never"])
def test_missing_coverage_has_priority_over_a_finding(tmp_path, fail_on):
    good = record(tmp_path)
    bad = dict(good, source="other.c", error={"message": "missing header"})
    inventory = Revision([good, bad], str(tmp_path)).inventory()
    comparison = compare_inventories(None, inventory, str(tmp_path))
    result = report.write(tmp_path, str(tmp_path), inventory, comparison, [], fail_on=fail_on, limit=1)
    jsonschema.validate(result, SCHEMA)
    assert result["status"] == "incomplete" and result["exit_code"] == 2
    assert len(result["new"]) == len(result["incomplete"]) == 1


def test_action_keeps_private_build_files_local():
    action = yaml.safe_load((ROOT / "action.yml").read_text())
    for step in action["runs"]["steps"]:
        if script := step.get("run"):
            subprocess.run(["bash", "-n"], input=script, text=True, check=True)
        if "actions/upload-artifact" in step.get("uses", ""):
            filenames = {Path(p).name for p in step["with"]["path"].splitlines()}
            assert filenames == {"report.json", "inventory.json", "report.sarif", "summary.md"}
