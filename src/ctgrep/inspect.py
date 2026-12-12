"""Reproduce the evidence behind a finding from a local scan record."""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import passes, rules
from .toolchain import AnalysisError, prepare
from .unit import Job


def _job(record: dict) -> Job:
    if "error" in record:
        raise AnalysisError(record["error"]["message"])
    path = Path(record["source"])
    if not path.is_file():
        raise AnalysisError(
            f"{path} is unavailable. CI checkouts are temporary. "
            "Run ctgrep scan in a local checkout before replaying a record."
        )
    if hashlib.sha256(path.read_bytes()).hexdigest() != record["digest"]:
        raise AnalysisError(f"{path} changed since the scan. Run the scan again.")
    job = Job.from_record(record)
    if prepare(job.compiler).version != record["compiler_version"]:
        raise AnalysisError("the compiler has changed since the scan. Run ctgrep scan again.")
    return job


def at_site(row: dict, selector: str | None, root: str = "") -> bool:
    if selector is None:
        return True
    file, sep, pos = selector.rpartition(":")
    if not sep or not pos.isdecimal():
        raise AnalysisError("--at expects file:line or file:line:column")
    prefix, _, line = file.rpartition(":")
    if line.isdecimal():
        if row["column"] != int(pos):
            return False
        file, pos = prefix, line
    path = os.path.normpath(os.path.join(root, row["file"]))
    file = os.path.normpath(file)
    return row["line"] == int(pos) and (file == path or path.endswith("/" + file))


def trace_rows(record: dict, rows: list[dict], root: str, *, bisect=False, timeout=120):
    job = _job(record)
    targets = []
    for finding in rows:
        path, line, col = (finding["select"] or [finding["file"], finding["line"], finding["column"]])[:3]
        targets.append((finding["function"], os.path.normpath(os.path.join(root, path)), line, col))
    args = (job.compiler, list(job.flags), (job.source, job.language), job.cwd)
    traces = passes.trace(*args, targets, timeout=timeout, expected=record["findings"])
    for row, steps in zip(rows, traces, strict=True):
        row.update(passes=steps, introduced_by=passes.introduced_by(steps, row["kind"]))
        if bisect:
            row["needs"] = passes.bisect(
                *args,
                row["kind"],
                os.path.normpath(os.path.join(root, row["file"])),
                row["line"],
                row["column"],
                function=row["function"],
            )


def attribute(records: list[dict], rows: list[dict], root: str, jobs: int, timeout: int):
    groups = defaultdict(list)
    for row in rows:
        groups[Path(row["record"]).name].append(row)

    def annotate(record):
        selected = groups.get(Path(record["_path"]).name)
        if not selected:
            return
        try:
            trace_rows(record, selected, root, timeout=timeout)
        except (AnalysisError, OSError, ValueError) as error:
            for row in selected:
                row["trace_error"] = str(error)

    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(annotate, records))


def _record(path: Path) -> dict:
    record = json.loads(path.read_text())
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("findings"), list)
        or "compiler" not in record
    ):
        raise AnalysisError(f"{path} is not a compilation record. Pass the local scan directory instead.")
    if "error" in record:
        raise AnalysisError(record["error"]["message"])
    return record


def _project_root(record: dict, unit: str) -> str:
    source = Path(record["source"])
    if "project_root" in record:
        root = record["project_root"]
        if os.path.normpath(os.path.join(root, unit)) == str(source):
            return root
    else:
        # Older records only saved the compiler's working directory. In an
        # out-of-tree build the report's unit path starts at a different root.
        for parent in source.parents:
            if parent / unit == source:
                return str(parent)
    raise AnalysisError("cannot match the reported source to its compilation. Run ctgrep scan again.")


def local_findings(path: Path, selector: str | None) -> Iterator[tuple[dict, list[dict]]]:
    """Replay the sites shown to the user, once per compilation that produced them."""
    if not path.is_dir():
        record = _record(path)
        rows = [
            dict(
                f, unit=record["source"], variant=record["variant"], optimization=record.get("optimization")
            )
            for f in record["findings"]
            if at_site(f, selector)
        ]
        if rows:
            yield record, rows
        return

    manifest = path / "manifest.json"
    if not manifest.is_file() or not (path / "report.json").is_file():
        raise AnalysisError(
            f"{path} has no local scan records. Run ctgrep scan in the candidate checkout first."
        )
    report = json.loads((path / "report.json").read_text())
    if (
        not isinstance(report, dict)
        or report.get("schema") != "ctgrep.report/1"
        or not isinstance(report.get("new"), list)
        or report.get("exit_code") not in (0, 1, 2)
    ):
        raise AnalysisError(f"{path / 'report.json'} is not a CTgrep report. Run ctgrep scan again.")
    if report["exit_code"] == 2:
        raise AnalysisError(
            f"the scan did not complete. Check {path / 'summary.md'} and rerun ctgrep scan."
        )
    names = json.loads(manifest.read_text())
    if not isinstance(names, list) or not all(isinstance(n, str) and Path(n).name == n for n in names):
        raise AnalysisError(f"{manifest} is invalid. Run ctgrep scan again.")
    available = {f"records/{name}" for name in names}
    groups = defaultdict(list)
    for row in report["new"]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("record"), str)
            or row["record"] not in available
        ):
            raise AnalysisError(f"{path} has inconsistent scan records. Run ctgrep scan again.")
        groups[row["record"]].append(row)
    for name, rows in groups.items():
        record = _record(path / name)
        root = _project_root(record, rows[0]["unit"])
        record["project_root"] = root
        selected = [row for row in rows if at_site(row, selector, root)]
        if selected:
            yield record, selected


def trace_record(record: dict, rows: list[dict], *, bisect: bool):
    trace_rows(record, rows, record.get("project_root", ""), bisect=bisect)
    for row in rows:
        row.pop("trace_error", None)
    return rows


def explain(path: Path, function: str | None, selector: str | None = None):
    if path.is_file() and not selector:
        _listing(_record(path), {function} if function else None)
        return
    matched = False
    for record, rows in local_findings(path, selector):
        names = {row["function"] for row in rows if not function or row["function"] == function}
        if names:
            _listing(record, names)
            matched = True
    if not matched:
        if selector or function:
            raise AnalysisError(f"no findings matching {selector or function}")
        print("No findings to explain.")


def _listing(record: dict, functions: set[str] | None):
    job = _job(record)
    result = job.observe(explain=True)
    findings, _ = rules.analyze(result.events, job.cwd)
    if [f.to_json() for f in findings] != record["findings"]:
        raise AnalysisError("the listing did not reproduce the scan findings. Check the build and rescan.")
    view = rules.SourceView(result.events, job.cwd)
    found = {(f.function, f.file, f.line, f.column, f.instruction): f for f in findings}
    matched = False
    for event in result.events:
        if "code" not in event or (functions and event["function"] not in functions):
            continue
        matched = True
        print(f"\n{event['function']} [{record['variant']}, {result.target}]")
        for insn in event["listing"]:
            loc = rules.Location.read(insn["at"], job.cwd)
            where = f"{Path(loc.file).name}:{loc.line}:{loc.column}" if loc.line else "-"
            issue = found.get((event["function"], *loc, insn["opcode"]))
            label = ""
            if issue and (
                not issue.predicate or insn.get("parameter") == issue.predicate["machine_parameter"]
            ):
                label = issue.kind
            role = view.classify(loc) or "-"
            print(f"  bb.{insn['block']} {where:28} {role:8} {label:5} {insn['text']}")
    if not matched:
        raise AnalysisError(
            f"no machine function matching {', '.join(sorted(functions or [])) or 'this record'}"
        )
