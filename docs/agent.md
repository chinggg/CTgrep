# Set up CTgrep with a coding agent

Open your library in your coding agent and give it this task.

```text
Add CTgrep to this repository's CI so pull requests report new findings
in our release build. Follow the integration instructions at
https://github.com/chinggg/CTgrep/blob/dev/docs/agent.md
Test the smallest change that works. Show me the diff, the build you
checked, what will fail the job and where I can read the results.
```

## Integration instructions

1. **Find the release build.** Read the CI job, its scripts and any presets.
   Identify the working directory, compiler, target, optimization flags and
   required generated files. Keep those settings. CTgrep runs on Linux and
   needs a host C++17 compiler and matching [development files](ci.md#command-line).
   If production uses LTO, identify the gap and label any pre-link check
   separately.
2. **Choose the smallest change that checks the right build.** Use the
   [GitHub action](ci.md#github-actions) or [CLI](ci.md#command-line).
   Pin the CTgrep revision used for the test. Keep credentials and secrets
   out of the build. Follow the repository's existing permissions and
   artifact policies.

| Project situation | Integration |
| --- | --- |
| A clean checkout builds with the project defaults | Use `ctgrep ci` or the action with no inputs. Fetch both revisions. |
| A committed script selects the release configuration | Use `ctgrep ci -- ./ci/build.sh` or set the action's `build` to the actual script. It must work at both revisions. |
| A job already has a release compilation database or Ninja directory | Run `ctgrep scan` after compilation in the same workspace. Select `--compdb DIR` only if needed. |
| A clean Make job already configures the library | Keep configure in place and prefix its normal Make command with `ctgrep scan --`. |

A plain `scan` reviews one build. To report only new findings, use `ci`
or compare with a [trusted saved inventory](ci.md#compare-with-a-saved-scan).
Keep separate inventories for each compiler, target and build profile.
A PR must never supply its own trusted baseline.

## Verify the check

Run the check in a disposable checkout. If runner-only dependencies prevent
local validation, name the missing dependency and state what remains untested.

- For `ci`, confirm `base` and `head` in `report.json`. Locally the default
  compares `HEAD` with its first parent. Use `--base origin/main` for a branch
  based on `origin/main`. Uncommitted edits require `scan`.
- Inspect `inputs`, `configs` and `units`. Verify that the expected files and
  optimization levels were covered. An empty build or a debug-only profile
  cannot validate a release build.
- Preserve the [exit policy](reports.md#exit-codes). By default a comparison
  exits 1 for new findings. Errors and incomplete coverage exit 2 even in
  advisory mode. Keep reports available on failure. Only publish the
  [review reports](reports.md#report-files) allowed by project policy.

Return the patch, the exact local command and exit code, build settings,
compilation count, number of new sites (`new` is an array) and summary
location. Explain any gaps in coverage. Leave the question of which inputs
are secret for the maintainer to review.
