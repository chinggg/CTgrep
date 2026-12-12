# Read a CTgrep report

Start with the GitHub job summary or open `summary.md`. A first `scan`
writes `ctgrep-scan/`. A scan with a baseline writes `ctgrep-diff/` and a
two-commit `ci` check writes `ctgrep-out/`.

**Check coverage first.** Look for the expected compiler, target, optimization
level and number of successful compilations. A passing debug build says
nothing about the release build. CTgrep checks each translation unit before
linking. See the [limitations](architecture.md) for what it can miss.

## Review a site

| Rule | What the compiler emitted | Question for the reviewer |
| --- | --- | --- |
| `cjump` | A conditional jump with no matching condition in the early compiler IR | Can a secret affect which branch is taken? |
| `mmem` | A conditional move that contributes to a load or store address | Can a secret affect which address is accessed? |

In the [walkthrough](../README.md#see-a-mask-become-a-branch), the mask
depends on one bit of `in[i]`. Check what callers pass as `in`. For `mmem`,
inspect both the memory operation and the related selection. A finding
can appear on an unchanged line after a change elsewhere affects inlining.

### Trace the decision locally

For a CI finding, check out the candidate and reproduce the release build.
The temporary clones used by `ci` are gone after the comparison. If you have
already run `ctgrep scan` locally, start at the second command.

```sh
ctgrep scan
ctgrep trace
ctgrep explain
```

`trace` shows the pass history. `explain` displays the machine instructions.
Both start from the sites in `report.json` under `new`. For a comparison this
skips known sites. If several compilations produced the same evidence, both
commands use the first. To inspect another compilation, pass its private
record file directly. See the [replay options](cli.md#trace) for filters.

In the [example instruction listing](examples/mask/explain.txt), the three
`JCC_1` instructions have different roles. The jumps at `mask.c:3:5` and
`mask.c:4:9` are marked `control` because those source locations already
had branches. The jump at `mask.c:6:30` is marked `other` and `cjump`.
The source location was an arithmetic expression and the compiler
introduced a conditional jump there.

Keep the sources, dependencies, flags and compiler unchanged. Both commands
check the main source digest and compiler version and reject a replay if the
findings differ. Use only local records from a build you trust.

### Save the pass history

- `ctgrep scan --trace` displays the pass history during the scan and writes
  it to `report.json`. `ci` includes this data by default.
- `ctgrep trace --json trace.json` replays a completed scan and saves the
  findings with their pass histories in a separate JSON array. The original
  scan report stays unchanged.

In the [sample trace](examples/mask/trace.json), `passes` records changes
in order. Each entry names a compiler `pass`, its `level` and the observed
operations in `now`. The final change is from `select CMOV32rr` to
`branch JCC_1`. If a branch disappears and later returns, `introduced_by`
names the pass where the surviving branch appeared. It can be null when
attribution is uncertain.

## Exit codes

| Default exit | `status` | Meaning |
| --- | --- | --- |
| 0 | `pass` | No new findings in the observed compilations |
| 0 | `review` | A first scan has findings |
| 1 | `regression` | New findings relative to the base |
| 2 | `incomplete` or `error` | Missing coverage, failed compilation, invalid input or build error |

`--fail-on never` makes findings advisory. `--fail-on new` also gates a first
scan. Neither suppresses exit 2. CLI usage errors can occur before a report
is created. If coverage failed, investigate the errors before interpreting
any resolution counts.

## Report files

The links below open the actual files from the
[mask example](../examples/mask/mask.c) on Ubuntu 24.04 with Clang 18.1.3.
The [separate pass history](examples/mask/trace.json) comes from
`ctgrep trace --json trace.json`.

| File | Purpose |
| --- | --- |
| [`summary.md`](examples/mask/summary.md) | Human review with source excerpts and any coverage gaps |
| [`report.json`](examples/mask/report.json) | [Versioned schema](report.schema.json) with all new findings, counts, notes and errors |
| [`report.sarif`](examples/mask/report.sarif) | SARIF 2.1.0 results for new sites, with a related location for the address selection |
| [`inventory.json`](examples/mask/inventory.json) | All sites and coverage for a [future baseline](ci.md#compare-with-a-saved-scan) |

The [GitHub action](../action.yml) exposes the four paths as `summary`,
`report`, `sarif` and `inventory`. Its `status` output is the verdict and
`new` is a count. Use `if: always()` on later steps that need the reports
after a regression. Set `artifact-name` to a unique name per matrix job or
to `''` to disable uploads.

Review reports before sharing them. Source excerpts and diagnostics can
contain sensitive text. Keep `records/`, `manifest.json`, `build.log`,
`drivers/`, `build/` and the `base/` and `head/` directories private. They
can contain compiler arguments, paths and secrets. The action uploads only
the four report files.

## Reading report.json

- **Build.** `inputs` identifies the build method for each checkout.
  `temporary` counts captured compilations whose untracked source and
  object both disappeared before analysis, often configure probes. Check
  `build.log` if the project deletes generated files. Missing tracked inputs
  and lost coverage of files still in the tree are errors.
- **Counts.** `new` is an array. `known` and `resolved` are counts. Identical
  evidence from static and shared builds appears once. `record` points to
  the first compilation and `other_records` lists the rest. The inventory
  keeps every occurrence for one-to-one matching.
- **Build settings.** Each site includes the target and optimization variant.
  `optimization` records the last standard driver switch such as `-Os` or
  `null` if none was present. Per-function attributes can change optimization.
- **Evidence.** For `mmem`, `select` is `[file, line, column, instruction]`.
  For a jump testing a different parameter at an existing control site,
  `basis` is `predicate`. The fields `predicate.source_parameter` and
  `predicate.machine_parameter` give one-based parameter numbers.
- **Attribution.** `changed_line` is available for Git comparisons. `notes`
  records increases in branches without comparable source locations. When
  GCC records a decision before a pass across a gap in observations, the
  trace marks `before: true` and leaves attribution open.
