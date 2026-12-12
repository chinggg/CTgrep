"""One-to-one matching of findings across checkouts or saved inventories."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import vcs
from .toolchain import AnalysisError

BUILD = ("unit", "variant", "target", "compiler")
SITE = (*BUILD, "kind", "file", "function")


def build_label(row: dict) -> str:
    if row["variant"] == "build" and row.get("optimization"):
        return f"build {row['optimization']}"
    return row["variant"]


def relative(file: str, root: str) -> str:
    return os.path.relpath(file, root) if os.path.isabs(file) else file


def project_file(root: str, name: str) -> Path | None:
    path = (Path(root) / name).resolve()
    if path.is_relative_to(Path(root).resolve()) and path.is_file():
        return path
    return None


@lru_cache(maxsize=32)
def _lines(path: Path) -> list[bytes]:
    return path.read_bytes().splitlines()


def source_line(root: str, row: dict) -> bytes:
    path = project_file(root, row["file"])
    if path and row["line"] > 0:
        try:
            return _lines(path)[row["line"] - 1]
        except (IndexError, OSError):
            pass
    return b""


def identity(row: dict) -> tuple:
    return tuple(row[k] for k in SITE)


def _positions(row: dict) -> tuple:
    primary = (row["file"], row["line"], row["column"])
    if selection := row.get("select"):
        return primary, tuple(selection[:3])
    return (primary,)


def site_key(row: dict) -> tuple:
    """One review location can have multiple builds, such as static and shared objects."""
    return row["fingerprint"], _positions(row)


def fingerprint(row: dict, root: str) -> str:
    """Anchor a memory finding at both the access and the selection feeding it."""
    anchors = []
    for path, number, column in _positions(row):
        line = source_line(root, {"file": path, "line": number})
        if line:
            anchors.append((path, line.strip().hex(), len(line[: max(column - 1, 0)].lstrip())))
        else:
            anchors.append((path, number, column))
    return hashlib.sha256(json.dumps((identity(row), anchors)).encode()).hexdigest()


@dataclass
class Revision:
    records: list[dict]
    root: str
    sha: str | None = None

    def inventory(self) -> dict:
        _lines.cache_clear()  # a checkout path may have been reused for both revisions
        rows, errors, coverage = [], [], []
        unlocated: Counter[tuple] = Counter()
        totals: Counter[str] = Counter()
        configs = set()
        for rec in self.records:
            unit = relative(rec["source"], self.root)
            context = {
                "unit": unit,
                "variant": rec["variant"],
                "optimization": rec.get("optimization"),
                "target": rec.get("target", ""),
                "compiler": f"{rec.get('family', 'unknown')}-{rec.get('major', '?')}",
            }
            if "error" in rec:
                errors.append({**context, "error": rec["error"]["message"]})
                continue
            coverage.append(context)
            configs.add(f"{rec['compiler_version']} [{build_label(context)}, {rec['target']}]")
            totals.update(rec.get("totals", {}))
            for stat in rec["functions"]:
                if stat.get("unlocated"):
                    key = (*(context[k] for k in BUILD), stat["function"])
                    unlocated[key] += stat["unlocated"]
            for finding in rec["findings"]:
                row = {
                    **finding,
                    **context,
                    "file": relative(finding["file"], self.root),
                    "record": f"records/{Path(rec['_path']).name}",
                }
                if origin := row.get("select"):
                    row["select"] = [relative(origin[0], self.root), *origin[1:]]
                row["fingerprint"] = fingerprint(row, self.root)
                rows.append(row)
        rows.sort(key=lambda r: (r["file"], r["line"], r["column"], identity(r)))
        return {
            "schema": "ctgrep.inventory/1",
            "revision": self.sha,
            "units": len(coverage),
            "coverage": coverage,
            "configs": sorted(configs),
            "totals": dict(totals),
            "unlocated": [
                dict(zip((*BUILD, "function"), key, strict=True), count=count)
                for key, count in sorted(unlocated.items())
            ],
            "findings": rows,
            "errors": errors,
        }


def _valid_origin(row: dict) -> bool:
    origin = row.get("select")
    if row["kind"] == "cjump":
        return origin is None
    return (
        row["kind"] == "mmem"
        and isinstance(origin, list)
        and len(origin) == 4
        and isinstance(origin[0], str)
        and isinstance(origin[3], str)
        and isinstance(origin[1], int)
        and isinstance(origin[2], int)
    )


def load_inventory(path: Path) -> dict:
    if path.is_dir():
        path /= "inventory.json"
    inv = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(inv, dict) or inv.get("schema") != "ctgrep.inventory/1":
        raise AnalysisError(f"{path} is not a CTgrep inventory")
    if (
        inv.get("errors")
        or inv.get("build_failures")
        or not inv.get("coverage")
        or inv.get("complete") is False
    ):
        raise AnalysisError("the baseline must be a complete scan with at least one translation unit")
    for key, fields in (
        ("coverage", BUILD),
        ("findings", (*SITE, "fingerprint")),
        ("unlocated", (*BUILD, "function")),
    ):
        rows = inv.get(key)
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) and all(isinstance(row.get(k), str) for k in fields) for row in rows
        ):
            raise AnalysisError(f"invalid {key} in {path}")
    if (
        inv.get("units") != len(inv["coverage"])
        or inv.get("errors") != []
        or any(not isinstance(row.get("count"), int) for row in inv["unlocated"])
        or any(
            not isinstance(row.get(field), int) for row in inv["findings"] for field in ("line", "column")
        )
        or not all(_valid_origin(row) for row in inv["findings"])
        or not isinstance(inv.get("revision"), (str, type(None)))
    ):
        raise AnalysisError(f"inconsistent inventory in {path}")
    return inv


class LineMap:
    """Pair surviving source columns through the Git revisions' line and byte edits."""

    def __init__(self, repo: str, base: str, head: str):
        self.repo, self.base, self.head = repo, base, head
        self._table = lru_cache(maxsize=8)(self._load_table)

    def _load_table(self, path: str) -> dict[int, tuple[int, bytes, bytes]]:
        before, after = vcs.lines(self.repo, self.base, path), vcs.lines(self.repo, self.head, path)
        pairs = {}
        for tag, i, end_i, j, end_j in difflib.SequenceMatcher(None, before, after).get_opcodes():
            if tag == "equal" or (tag == "replace" and end_i - i == end_j - j):
                for offset in range(end_j - j):
                    pairs[j + offset + 1] = (i + offset + 1, before[i + offset], after[j + offset])
        return pairs

    def positions(self, row: dict) -> tuple[tuple, bool]:
        coordinates = []
        changed = False
        for path, number, column in _positions(row):
            old_line, old_column, edited = self._position(path, number, column)
            coordinates.append((path, old_line, old_column))
            changed |= edited
        return tuple(coordinates), changed

    def _position(self, path: str, number: int, column: int) -> tuple[int | None, int | None, bool]:
        pair = self._table(path).get(number)
        if not pair:
            return None, None, True
        line, before, after = pair
        if before == after:
            return line, column, False
        # A change in the same hunk is not enough. The operator under the
        # debug column must survive the edit (e.g. a variable was renamed).
        col = column - 1
        for left, right, size in difflib.SequenceMatcher(
            None, before, after, autojunk=False
        ).get_matching_blocks():
            if right <= col < right + size:
                return line, left + col - right + 1, True
        return None, None, True


@dataclass
class Comparison:
    new: list[dict] = field(default_factory=list)
    known: int = 0
    resolved: int = 0
    warnings: list[dict] = field(default_factory=list)
    incomplete: list[dict] = field(default_factory=list)


def _coverage_gaps(previous: dict, head: dict, root: str):
    """Keep distinct compilations of the same source visible in the comparison."""

    def key(item):
        return tuple(item[k] for k in BUILD)

    failed = {(e["unit"], e["variant"]) for e in head["errors"]}
    current = Counter(key(item) for item in head["coverage"])
    for item in previous.get("coverage", []):
        if current[key(item)]:
            current[key(item)] -= 1
        elif (item["unit"], item["variant"]) not in failed and project_file(root, item["unit"]):
            yield dict(item, side="head", error="previously compiled configuration missing from this build")


def compare_inventories(base: dict | None, head: dict, root: str, repo: str | None = None) -> Comparison:
    result = Comparison()
    for side, inv in (("base", base), ("head", head)):
        if inv:
            result.incomplete.extend(dict(e, side=side) for e in inv["errors"])
    previous = base or {}
    before = previous.get("findings", [])
    by_hash, by_location = defaultdict(list), defaultdict(list)
    for i, row in enumerate(before):
        by_hash[row["fingerprint"]].append(i)
        by_location[identity(row), _positions(row)].append(i)
    lines = None
    if repo and previous.get("revision") and head["revision"]:
        lines = LineMap(repo, previous["revision"], head["revision"])

    # Reserve surviving Git locations before pairing moved text. Otherwise
    # an earlier copy of a statement can steal the match for the original.
    used: set[int] = set()
    unmatched = []
    for row in head["findings"]:
        changed = None
        if lines:
            positions, changed = lines.positions(row)
            candidates = by_location[identity(row), positions]
            if candidates:
                used.add(candidates.pop())
                continue
        unmatched.append((row, changed))
    for row, changed in unmatched:
        candidates = by_hash[row["fingerprint"]]
        while candidates and candidates[-1] in used:
            candidates.pop()
        if candidates:
            used.add(candidates.pop())
        else:
            result.new.append(dict(row, changed_line=changed))
    known_sites = {site_key(before[i]) for i in used}
    result.known = len(known_sites)
    result.resolved = len({site_key(row) for row in before} - known_sites)

    def function(row):
        return tuple(row[k] for k in (*BUILD, "function"))

    known = {function(row): row["count"] for row in previous.get("unlocated", [])}
    for row in head["unlocated"]:
        prior = known.get(function(row), 0)
        if row["count"] > prior:
            note = dict(row, kind="unlocated", before=prior)
            note["after"] = note.pop("count")
            result.warnings.append(note)
    result.incomplete.extend(_coverage_gaps(previous, head, root))
    return result


def compare(base: Revision, head: Revision, repo: str | None) -> Comparison:
    return compare_inventories(base.inventory(), head.inventory(), head.root, repo)
