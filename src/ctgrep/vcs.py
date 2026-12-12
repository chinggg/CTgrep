"""Git operations scoped to an explicit project or to a fresh local clone."""

from __future__ import annotations

import json
import os
import re
import subprocess
from functools import cache
from pathlib import Path

from .toolchain import AnalysisError


@cache
def _local_names() -> set[str]:
    # Hooks can export absolute GIT_DIR, GIT_WORK_TREE and GIT_INDEX_FILE.
    # A child Git process would follow them even in a different directory.
    names = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True)
    return set(names.splitlines())


def environment(checkout: Path | None = None) -> dict[str, str]:
    local = _local_names()
    env = {key: value for key, value in os.environ.items() if key not in local}
    if checkout:
        # A build script can use an absolute workspace path instead of cwd.
        # Each revision must see the root of its own disposable clone.
        for key in ("GITHUB_WORKSPACE", "CI_PROJECT_DIR"):
            if key in env:
                env[key] = str(checkout)
    return env


def git(repo: Path | str, *args: str) -> str:
    process = subprocess.run(
        ["git", "-C", repo, *args], env=environment(), capture_output=True, text=True, errors="replace"
    )
    if process.returncode:
        reason = process.stderr.strip() or "missing revision. Fetch the base and head commits first."
        raise AnalysisError(f"git {args[0]} failed. {reason}")
    return process.stdout.strip()


def commit(repo: Path, ref: str) -> str:
    if not ref:
        raise AnalysisError("a nonempty Git revision is required")
    try:
        return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    except AnalysisError as error:
        raise AnalysisError(
            f"Cannot resolve {ref!r}. Fetch both commits (actions/checkout fetch-depth 0), "
            "set --base or use scan for an initial review."
        ) from error


def default_base(head: str) -> str:
    """Prefer the whole CI change. Only local comparisons default to a single commit."""
    env = os.environ
    event_path = env.get("GITHUB_EVENT_PATH")
    if env.get("GITHUB_ACTIONS") == "true" and event_path:
        try:
            event = json.loads(Path(event_path).read_bytes())
            if "pull_request" in event:
                sha = event["pull_request"]["base"]["sha"]
            elif "merge_group" in event:
                sha = event["merge_group"]["base_sha"]
            else:
                sha = event.get("before")
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as error:
            raise AnalysisError("Cannot read the GitHub event base. Set --base explicitly.") from error
    elif env.get("GITHUB_BASE_REF") and env.get("GITHUB_ACTIONS") == "true":
        return "refs/remotes/origin/" + env["GITHUB_BASE_REF"]
    elif "CI_MERGE_REQUEST_DIFF_BASE_SHA" in env or "CI_COMMIT_BEFORE_SHA" in env:
        sha = env.get("CI_MERGE_REQUEST_DIFF_BASE_SHA") or env.get("CI_COMMIT_BEFORE_SHA")
    else:
        return f"{head}^1"
    if (
        not isinstance(sha, str)
        or not re.fullmatch(r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", sha)
        or not int(sha, 16)
    ):
        raise AnalysisError(
            "The CI event has no valid base commit. Set --base or use scan for an initial review."
        )
    return sha


def checkout(repo: Path, dest: Path, sha: str):
    git(repo, "clone", "-q", "--shared", "--no-checkout", "--", str(repo), str(dest))
    git(dest, "checkout", "-q", "--detach", sha)


def tracked(root: Path, path: Path) -> bool:
    """Keep a deleted project input visible even when the object was also removed."""
    try:
        git(root, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", str(path))
    except (AnalysisError, FileNotFoundError):
        return False
    return True


def lines(repo: str, ref: str, path: str) -> list[bytes]:
    if path.startswith("../") or os.path.isabs(path):
        return []
    result = subprocess.run(
        ["git", "-C", repo, "show", f"{ref}:{path}"], env=environment(), capture_output=True
    )
    return result.stdout.splitlines() if not result.returncode else []
