"""Run a real driver and capture successful object compilations during a build."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile


def main() -> int:
    compiler, *args = sys.argv[1:]
    output = os.environ.get("CTGREP_CAPTURE")
    if not output:
        os.execv(compiler, [compiler, *args])
    # A compiler launcher may look up the real driver on PATH itself.
    # Keep it from resolving to our own shim a second time.
    env = os.environ.copy()
    env.pop("CTGREP_CAPTURE", None)
    if directory := env.pop("CTGREP_DRIVER_DIR", None):
        env["PATH"] = os.pathsep.join(p for p in os.get_exec_path(env) if p != directory)
    status = subprocess.call([compiler, *args], env=env)
    if status:
        return status if status > 0 else 128 - status
    if "-c" not in args and not any(arg.startswith("@") for arg in args):
        return 0
    # Ninja may delete its response file as soon as the compiler returns.
    from ctgrep.command import expand_response_files

    cwd = os.getcwd()
    args = expand_response_files(args, cwd)
    if "-c" in args:
        with tempfile.NamedTemporaryFile(dir=output, suffix=".json", mode="w", delete=False) as file:
            json.dump({"directory": cwd, "arguments": [compiler, *args]}, file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
