"""The oracles consume typed observations, never a disassembly listing."""

from ctgrep.rules import Location, SourceView, analyze


def test_inlined_locations_and_mixed_statements():
    events = [
        {
            "function": "helper",
            "source": [
                ["inc/ops.h", 4, 3, "control"],
                ["inc/ops.h", 4, 8, "other"],
                ["inc/ops.h", 4, 22, "select"],
                ["inc/ops.h", 4, 3, "other"],
            ],
        },
        {
            "function": "caller",
            "code": [
                {"at": ["inc/ops.h", 4, 3], "instruction": "branch"},
                {"at": ["inc/ops.h", 4, 8], "instruction": "branch"},
                {"at": ["inc/ops.h", 4, 8], "instruction": "branch"},
                {"at": ["inc/ops.h", 4, 22], "instruction": "branch"},
                {"at": ["inc/ops.h", 4, 0], "instruction": "branch"},
                {"at": ["", 0, 0], "instruction": "branch"},
                {"at": ["", 0, 0], "instruction": "branch", "guard": True},
            ],
        },
    ]
    findings, (stats,) = analyze(events, "/project")
    assert stats.branches == 7
    assert (stats.source, stats.guards, stats.unlocated) == (2, 1, 1)
    assert [(f.column, f.basis) for f in findings] == [(8, "arithmetic"), (22, "select")]
    assert all(f.function == "caller" and f.file == "/project/inc/ops.h" for f in findings)


def test_same_basename_in_distinct_directories():
    events = [{"source": [["lib/a.h", 1, 5, "other"], ["test/a.h", 1, 5, "control"]]}]
    view = SourceView(events, "/project")
    assert view.classify(Location("/project/lib/a.h", 1, 5)) == "other"
    assert view.classify(Location("/project/test/a.h", 1, 5)) == "control"
    assert view.classify(Location("/project/a.h", 1, 5)) is None


def test_memory_oracle_checks_the_selection_origin():
    events = [
        {
            "function": "f",
            "source": [
                ["a.c", 2, 8, "select"],
                ["a.c", 2, 11, "other"],
                ["a.c", 3, 5, "other"],
            ],
        },
        {
            "function": "f",
            "code": [
                {"at": ["a.c", 3, 5], "instruction": "load", "select": ["a.c", 2, 8, "mov"]},
                {"at": ["a.c", 3, 5], "instruction": "load", "select": ["a.c", 2, 11, "mov"]},
                {"at": ["a.c", 3, 5], "instruction": "load", "select": ["", 0, 0, "mov"]},
            ],
        },
    ]
    (issue,), (counts,) = analyze(events, "/project")
    assert counts.findings == 1 and counts.branches == 0
    assert issue.kind == "mmem" and issue.line == 3
    assert issue.select == ["/project/a.c", 2, 11, "mov"]


def test_parameter_evidence_is_local_to_a_function_and_exact_column():
    events = [
        {"function": "f", "source": [["p.c", 2, 8, "control", 4]]},
        {"function": "g", "code": [{"at": ["p.c", 2, 8], "instruction": "jump", "parameter": 2}]},
        {
            "function": "f",
            "code": [
                {"at": ["p.c", 2, 8], "instruction": "jump", "parameter": 4},
                {"at": ["p.c", 2, 9], "instruction": "jump", "parameter": 2},
                {"at": ["p.c", 2, 8], "instruction": "jump"},
            ],
        },
    ]
    findings, stats = analyze(events, "/project")
    assert not findings and [s.source for s in stats] == [1, 3]
