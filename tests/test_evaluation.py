"""Integrity and accounting checks for the paper replay, without a compiler."""

from pathlib import Path

import pytest


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "eval/groundtruth"))
    import replay

    return replay


def test_archived_reference_denominators(replay):
    replay.verify_inputs()
    totals = {}
    for version in replay.VERSIONS:
        cells = [replay.expected(version, target) for target in replay.ARCHS]
        for kind in replay.KINDS:
            sites = [levels for cell in cells for site, levels in cell.items() if site[-1] == kind]
            totals[version, kind] = len(sites), sum(map(len, sites))
    assert totals == {
        ("14", "cjump"): (50, 283),
        ("14", "mmem"): (27, 117),
        ("18", "cjump"): (84, 457),
        ("18", "mmem"): (7, 30),
        ("20", "cjump"): (70, 397),
        ("20", "mmem"): (34, 152),
    }


def test_changed_reference_is_rejected(replay, monkeypatch, tmp_path):
    (tmp_path / "SHA256SUMS").write_bytes((replay.HERE / "SHA256SUMS").read_bytes())
    (tmp_path / "compiler_configs.json").write_text("[]")
    monkeypatch.setattr(replay, "HERE", tmp_path)
    with pytest.raises(ValueError, match="differs from artifact"):
        replay.verify_inputs()


def test_extra_levels_and_extra_positions_are_separate(replay):
    site = ("test.c", 10, 4, "cjump")
    other = ("test.c", 16, 3, "cjump")
    result = replay.compare(
        "18", "X8664", "cjump", {site: {"O1", "O2"}}, {site: {"O2", "O3"}, other: {"O1"}}
    )
    assert result["found"] == result["pairs_found"] == 1
    assert result["missed"] == ["test.c:10:4 -O1"]
    assert result["added"] == ["test.c:16:3 [O1]"]
    assert result["added_pairs"] == ["test.c:10:4 -O3", "test.c:16:3 -O1"]


def test_additions_count_the_same_source_coordinate_once(replay):
    branch = ("test.c", 10, 4, "cjump")
    address = (*branch[:3], "mmem")
    reference = {("14", "ARM"): {branch: {"O1"}}, ("18", "ARM"): {}}
    observed = {
        ("14", "ARM"): {branch: {"O1", "O3"}, address: {"O3"}},
        ("18", "ARM"): {branch: {"O2"}},
    }
    (site,) = replay.additional_sites(reference, observed)
    assert (site["file"], site["line"], site["column"]) == branch[:3]
    assert [r["kind"] for r in site["occurrences"]] == ["mmem", "cjump"]
