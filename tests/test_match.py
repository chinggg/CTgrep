"""Matching base and head findings through the revisions' line diff (match)."""

from helpers import commit, new_repo

from ctgrep import match


def test_moved_and_renamed_lines_keep_their_identity(tmp_path):
    repo = new_repo(tmp_path / "r", {"a.c": "int x;\nint f(int m) {\n  return a & m;\n}\n"})
    commit(
        repo,
        {"a.c": "// moved\nint x;\nint f(int m) {\n  return b & m;\n}\nint g(int m) { return m & 1; }\n"},
        "head",
    )

    def rec(findings):
        return {
            "source": str(repo / "a.c"),
            "variant": "build",
            "target": "x86_64-linux-gnu",
            "findings": findings,
            "functions": [],
            "compiler_version": "clang",
            "_path": "r.json",
        }

    def finding(fn, line, col):
        return {
            "kind": "cjump",
            "function": fn,
            "file": str(repo / "a.c"),
            "line": line,
            "column": col,
            "basis": "arithmetic",
            "instruction": "JCC_1",
        }

    base = match.Revision([rec([finding("f", 3, 12)])], str(repo), "base")
    head = match.Revision([rec([finding("f", 4, 12), finding("g", 6, 23)])], str(repo), "head")
    result = match.compare(base, head, str(repo))
    assert result.known == 1
    assert [(f["function"], f["line"]) for f in result.new] == [("g", 6)]
    assert result.new[0]["changed_line"]


def _inventory(revision, *rows):
    return dict(revision=revision, findings=list(rows), coverage=[], errors=[], unlocated=[])


def _row(line, selection=None):
    return dict(
        file="a.c",
        line=line,
        column=3,
        function="f",
        unit="a.c",
        compiler="clang-18",
        target="x86_64",
        variant="build",
        kind="mmem" if selection else "cjump",
        select=selection,
        fingerprint="same-statement",
    )


def test_new_duplicate_before_existing_occurrence_points_to_the_copy(tmp_path):
    original = "void f() {\n  a();\n  b();\n  f1();\n}\n"
    repo = new_repo(tmp_path / "duplicate", {"a.c": original})
    commit(repo, {"a.c": original.replace("  a();", "  f1();\n  a();")}, "head")
    base = _inventory("base", _row(4))
    head = _inventory("head", _row(2), _row(5))
    result = match.compare_inventories(base, head, str(repo), str(repo))
    assert [(r["line"], r["changed_line"]) for r in result.new] == [(2, True)]
    assert result.known == 1 and not result.resolved


def test_same_load_with_changed_address_selection_is_a_new_site(tmp_path):
    before = "void f() {\n  i = pick(x,y);\n  j = choose(a,b);\n  load();\n}\n"
    repo = new_repo(tmp_path / "memory", {"a.c": before})
    commit(repo, {"a.c": "// header\n" + before}, "head")
    first = _row(4, ["a.c", 2, 7, "select"])
    second = _row(5, ["a.c", 4, 7, "select"])
    (tmp_path / "a.c").write_text(before)
    first["fingerprint"] = match.fingerprint(first, str(tmp_path))
    second["fingerprint"] = match.fingerprint(second, str(repo))
    same = _row(5, ["a.c", 3, 7, "select"])
    assert first["fingerprint"] == match.fingerprint(same, str(repo))
    assert first["fingerprint"] != second["fingerprint"]
    base = _inventory("base", first)
    head = _inventory("head", second)
    result = match.compare_inventories(base, head, str(repo), str(repo))
    assert len(result.new) == result.resolved == 1
    assert not result.known


def test_one_missing_duplicate_does_not_resolve_a_surviving_site(tmp_path):
    result = match.compare_inventories(
        _inventory("base", _row(2), _row(2)),
        _inventory("head", _row(2)),
        str(tmp_path),
    )
    assert result.known == 1 and not result.new and not result.resolved
