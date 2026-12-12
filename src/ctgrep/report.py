"""One policy decision shared by the process exit code and all report formats."""

from __future__ import annotations

import html
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import quote

from . import __version__
from .match import Comparison, build_label, site_key, source_line

RULES = {
    "cjump": "Conditional branch without a matching condition in the early IR",
    "mmem": "Memory address derived from a conditional move",
}


def verdict(
    result: Comparison, failures: list[str], fail_on: str, *, compared: bool = True
) -> tuple[str, int]:
    if failures:
        return "error", 2
    if result.incomplete:
        return "incomplete", 2
    if result.new:
        return ("regression" if compared else "review"), 1 if fail_on == "new" else 0
    return "pass", 0


def group_sites(findings: list[dict]) -> list[dict]:
    """Group identical evidence for review, retaining every private record."""
    sites: dict[tuple, dict] = {}
    for row in findings:
        key = (
            site_key(row),
            row["instruction"],
            build_label(row),
            tuple(row["select"] or ()),
            tuple(sorted((row.get("predicate") or {}).items())),
            row.get("introduced_by"),
            row.get("trace_error"),
        )
        if key in sites:
            sites[key].setdefault("other_records", []).append(row["record"])
        else:
            sites[key] = dict(row)
    return list(sites.values())


def repeats(row: dict) -> str:
    if records := row.get("other_records"):
        return f" ({len(records) + 1} compilations)"
    return ""


def _cell(value) -> str:
    text = " ".join(str(value).split())[:240]
    return "<code>" + html.escape(text).replace("|", "&#124;").replace("`", "&#96;") + "</code>"


def _position(f: dict) -> str:
    return f"{f['file']}:{f['line']}:{f['column']}"


def _message(f: dict) -> str:
    detail = f"{RULES[f['kind']]} in {f['function']} ({f['instruction']}, {build_label(f)}, {f['target']})."
    if cond := f.get("predicate"):
        detail += (
            f" This jump tests parameter {cond['machine_parameter']}. "
            f"The early branch tested parameter {cond['source_parameter']}."
        )
    if origin := f.get("select"):
        detail += f" Address selected by {origin[3]} at {origin[0]}:{origin[1]}:{origin[2]}."
    if f.get("introduced_by"):
        detail += f" First observed after {f['introduced_by']}."
    if repeats(f):
        detail += f" Same evidence from {len(f['other_records']) + 1} compilations."
    return detail + " Check whether the condition can depend on a secret."


def _note(note: dict) -> str:
    count = note["after"] - note["before"]
    return (
        f"{note['unit']} ({note['variant']}), {note['function']} gained {count} conditional "
        "branch(es) without a comparable source location."
    )


def markdown(report: dict, root: str, limit: int) -> str:
    issues = report["new"]
    noun = "site" if len(issues) == 1 else "sites"
    titles = {
        "error": "CTgrep could not complete the build or analysis",
        "incomplete": "CTgrep coverage is incomplete",
        "pass": "CTgrep found no new compiler decisions",
        "review": f"CTgrep found {len(issues)} {noun} to review",
        "regression": f"CTgrep found {len(issues)} new {noun} to review",
    }
    out = ["## " + titles[report["status"]], ""]
    if report["base"] and report["head"]:
        out.extend([f"Compared `{report['base'][:12]}` → `{report['head'][:12]}`.", ""])
    for side, source in report.get("inputs", {}).items():
        label = f"{side.capitalize()} build" if report["head"] else "Build"
        detail = f"{label} from {_cell(source['method'])}."
        if source["temporary"]:
            detail += (
                f" Excluded {source['temporary']} temporary compilations whose sources and objects "
                "were removed. See the local build log."
            )
        out.extend([detail, ""])
    counts = report["totals"]
    unit = "compilation" if report["units"] == 1 else "compilations"
    out.append(
        f"{report['units']} successful {unit}, {counts.get('branches', 0)} conditional branches, "
        f"{counts.get('unlocated', 0)} without comparable locations."
    )
    if report["compared"] and report["exit_code"] != 2:
        out.append(f"{report['known']} known, {len(issues)} new, {report['resolved']} no longer observed.")
    if report["configs"]:
        out.extend(["", "  \n".join(_cell(c) for c in report["configs"][:6])])
    if report["build_failures"] or report["incomplete"]:
        out.extend(["", "### Coverage gaps", ""])
        out.extend("- " + _cell(s) for s in report["build_failures"][:20])
        for item in report["incomplete"][:20]:
            out.append(
                f"- {item['side']} {_cell(item['unit'])} ({_cell(item['variant'])}) — {_cell(item['error'])}"
            )
    if issues:
        out.extend(
            [
                "",
                "Check whether these decisions depend on secrets. CTgrep does not infer secrecy.",
                "",
                "| Rule | Location | Function | Source | Build | Instruction | First observed after |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for f in issues[:limit]:
            code = source_line(root, f).decode("utf-8", "replace")
            pass_name = f.get("introduced_by") or f.get("trace_error") or "—"
            instruction = f["instruction"]
            if cond := f.get("predicate"):
                instruction += f" (parameter {cond['source_parameter']} → {cond['machine_parameter']})"
            if origin := f.get("select"):
                instruction = f"{origin[3]} at {origin[0]}:{origin[1]}:{origin[2]} → {instruction}"
            config = f"{f['compiler']} {build_label(f)} {f['target']}{repeats(f)}"
            cells = (f["kind"], _position(f), f["function"], code, config, instruction, pass_name)
            out.append("| " + " | ".join(map(_cell, cells)) + " |")
        if len(issues) > limit:
            out.extend(["", f"{len(issues) - limit} further sites are listed in `report.json`."])
    if report["notes"]:
        out.extend(["", "### Changes without a source match", ""])
        out.extend("- " + _cell(_note(n)) for n in report["notes"][:20])
    return "\n".join(out) + "\n"


def _physical(path: str, line: int, column: int) -> dict:
    region = {"startLine": line}
    if column:
        region["startColumn"] = column
    return {"artifactLocation": {"uri": quote(path, safe="/")}, "region": region}


def sarif(report: dict) -> dict:
    results = []
    for f in report["new"]:
        row = {
            "ruleId": f["kind"],
            "level": "warning",
            "message": {"text": _message(f)},
            "locations": [{"physicalLocation": _physical(f["file"], f["line"], f["column"])}],
            "partialFingerprints": {"ctgrep/v1": f["fingerprint"]},
        }
        if origin := f.get("select"):
            row["relatedLocations"] = [
                {
                    "id": 1,
                    "message": {"text": f"Address selected by {origin[3]}"},
                    "physicalLocation": _physical(*origin[:3]),
                }
            ]
        results.append(row)
    driver = {
        "name": "CTgrep",
        "version": __version__,
        "rules": [{"id": key, "shortDescription": {"text": desc}} for key, desc in RULES.items()],
    }
    invocation = {"executionSuccessful": report["exit_code"] != 2}
    if not invocation["executionSuccessful"]:
        messages = report["build_failures"] + [f"{e['unit']}: {e['error']}" for e in report["incomplete"]]
        invocation["toolExecutionNotifications"] = [
            {"level": "error", "message": {"text": msg}} for msg in messages
        ]
    return {
        "version": "2.1.0",
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [{"tool": {"driver": driver}, "results": results, "invocations": [invocation]}],
    }


def save(path: Path, content):
    text = content if isinstance(content, str) else json.dumps(content, indent=2) + "\n"
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as file:
        file.write(text)
    os.replace(file.name, path)


def write(
    out: Path,
    root: str,
    inventory: dict,
    result: Comparison,
    failures: list[str],
    *,
    fail_on: str,
    limit: int,
    base=None,
    base_input=None,
    compared=False,
) -> dict:
    status, code = verdict(result, failures, fail_on, compared=compared)
    data = {
        "schema": "ctgrep.report/1",
        "version": __version__,
        "status": status,
        "exit_code": code,
        "base": base,
        "head": inventory["revision"],
        "compared": compared,
        "inputs": {
            side: info for side, info in (("base", base_input), ("head", inventory.get("input"))) if info
        },
        "units": inventory["units"],
        "configs": inventory["configs"],
        "totals": inventory["totals"],
        "new": group_sites(result.new),
        "known": result.known,
        "resolved": result.resolved,
        "notes": result.warnings,
        "incomplete": result.incomplete,
        "build_failures": failures,
    }
    save(out / "inventory.json", {**inventory, "build_failures": failures, "complete": code != 2})
    save(out / "report.json", data)
    save(out / "report.sarif", sarif(data))
    save(out / "summary.md", markdown(data, root, limit))
    return data


def _escape(text: str, *, prop=False) -> str:
    text = text.replace("%", "%25").replace("\n", "%0A").replace("\r", "%0D")
    return text.replace(":", "%3A").replace(",", "%2C") if prop else text


def github_annotations(data: dict, limit: int):
    for message in data["build_failures"][:limit]:
        yield f"::error title=CTgrep::{_escape(message)}"
    for item in data["incomplete"][:limit]:
        yield f"::error title=CTgrep::{_escape(item['unit'])} {_escape(item['error'])}"
    severity = "error" if data["exit_code"] == 1 else "warning"
    for f in data["new"][:limit]:
        file = _escape(f["file"], prop=True)
        col = f",col={f['column']}" if f["column"] else ""
        yield (
            f"::{severity} file={file},line={f['line']}{col},title=CTgrep {f['kind']}::"
            + _escape(_message(f))
        )
