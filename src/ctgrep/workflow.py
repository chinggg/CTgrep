"""Scan the working tree or build two Git commits in an isolated checkout."""

from __future__ import annotations

import tempfile
from pathlib import Path

from . import build, inspect, match, report, vcs
from .toolchain import AnalysisError


def _finish(options, plan, root, out, records, base, head, failures, repo=None):
    compared = bool(repo or options.baseline)
    result = match.compare_inventories(base, head, str(root), str(repo) if repo else None)
    if options.trace and result.new and not failures:
        inspect.attribute(records, result.new, str(root), plan.jobs, plan.unit_timeout)
    if repo:
        for row in head["findings"] + result.new:
            row["record"] = "head/" + row["record"]
    return report.write(
        out,
        str(root),
        head,
        result,
        failures,
        compared=compared,
        fail_on=options.fail_on or ("new" if compared else "never"),
        limit=options.limit,
        base=base.get("revision") if base else None,
        base_input=base.get("input") if repo and base else None,
    )


def scan(options, plan: build.Plan) -> dict:
    root = options.directory.resolve()
    out = options.output.resolve()
    if options.baseline:
        baseline = options.baseline.resolve()
        if baseline == out or baseline == (out / "inventory.json").resolve():
            raise AnalysisError(
                "The output would overwrite the baseline. Choose a separate directory with -o pr-review."
            )
    out.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    base = None
    if options.baseline:
        try:
            base = match.load_inventory(options.baseline)
        except (OSError, AnalysisError, ValueError) as error:
            failures.append(f"baseline unavailable. {error}")
    records, errors, info = build.analyze(plan, root, out)
    head = match.Revision(records, str(root)).inventory()
    head["input"] = info
    return _finish(options, plan, root, out, records, base, head, failures + errors)


def ci(options, plan: build.Plan) -> dict:
    repo = options.directory.resolve()
    out = options.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    records: list[dict] = []
    base = None
    with tempfile.TemporaryDirectory(prefix="ctgrep-ci-") as directory:
        root = Path(directory).resolve() / "src"
        head = match.Revision([], str(root)).inventory()
        try:
            project = repo
            repo = Path(vcs.git(project, "rev-parse", "--show-toplevel")).resolve()
            subdir = project.relative_to(repo)
            for name in (plan.compdb, plan.file):
                if name and (Path(name).is_absolute() or ".." in Path(name).parts):
                    raise AnalysisError("CI input paths must be relative to the Git checkout")
            ref = options.base if options.base is not None else vcs.default_base(options.head)
            before, after = vcs.commit(repo, ref), vcs.commit(repo, options.head)
            print(f"CTgrep comparing {before[:12]} to {after[:12]}", flush=True)
            revisions = (("base", before), ("head", after))
            for side, sha in revisions:
                # A fresh clone per side prevents configure caches, Git hooks
                # or generated files in the base build affecting the candidate.
                vcs.checkout(repo, root, sha)
                records, errors, info = build.analyze(plan, root / subdir, out / side, checkout=root)
                failures.extend(f"{side} build. {err}" for err in errors)
                inventory = match.Revision(records, str(root), sha).inventory()
                inventory["input"] = info
                if side == "base":
                    base = inventory
                    root.rename(root.with_name("base"))
                else:
                    head = inventory
                report.save(out / side / "inventory.json", {**inventory, "build_failures": errors})
        except (AnalysisError, OSError) as error:
            failures.append(str(error))
        return _finish(options, plan, root, out, records, base, head, failures, repo)
