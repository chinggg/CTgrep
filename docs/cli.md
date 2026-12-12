# CTgrep command reference

Run `ctgrep` for an overview or `ctgrep help COMMAND` for one command.
`-h` and `--help` work at either level. `ctgrep --version` prints the
installed version.

[scan](#scan) · [ci](#ci) · [Build options](#build-options) ·
[trace](#trace) · [explain](#explain) · [doctor](#doctor)

## scan

Use `ctgrep scan` for the working tree, including uncommitted changes.
It reads a compilation database, asks Ninja for commands or builds the
project. See [how CTgrep chooses a build](ci.md#what-ctgrep-infers).

```sh
ctgrep scan
ctgrep scan -- make -j4 library
ctgrep scan --compdb build/release
ctgrep scan --file src/field.c -- -O2 -Iinclude
```

Each line is an alternative. With `--file`, arguments after `--` go to
the compiler. Otherwise they form the program and arguments to run.

A first scan writes `ctgrep-scan/`. Use `--baseline DIR` or
`--baseline FILE` with a previous scan directory or its `inventory.json`
to check only new sites. A comparison writes `ctgrep-diff/`.

## ci

Use `ctgrep ci` to build and compare two committed revisions in fresh
local clones. It writes `ctgrep-out/`. Fetch both commits first. Set
`--base REF` to override the [CI event base](ci.md#command-line) or
the head's first parent. Set `--head REF` to override `HEAD`.

```sh
ctgrep ci
ctgrep ci --base origin/main
ctgrep ci --base v1.0 --head v1.1 -- ./ci/build.sh
```

## Build options

These options work with both `scan` and `ci`. Keep the project's normal
compiler and flags unless you want to test a different configuration.

| Option | Effect |
| --- | --- |
| `-C DIR`, `--directory DIR`, `--repo DIR` | Project root. Defaults to the current directory. |
| `-o DIR`, `--output DIR` | Report directory. Output and baseline paths are relative to the calling directory. |
| `--file PATH` | Check a single source file relative to the project root. Mutually exclusive with `--compdb`, `--configure` and `--build`. |
| `--compdb PATH` | Select a compilation database or a directory containing it or `build.ninja`. In `ci`, generate it in each checkout. |
| `--cc DRIVER` | Override the C driver and infer the corresponding C++ driver. |
| `--cxx DRIVER` | Override the C++ driver. |
| `--configure CMD` | Run a Bash command before capture, for example `--configure './configure --disable-shared'`. |
| `--build CMD` | Run a Bash build command. Use `-- COMMAND [ARG ...]` to pass a program and its arguments directly. |

### Analysis and reports

| Option | Effect |
| --- | --- |
| `--trace`, `--no-trace` | Include pass changes for new findings in `report.json`. Off by default for `scan` and on for `ci`. |
| `--levels LEVEL ...` | Add optimization variants alongside the captured build. Choose from `O0 O1 O2 O3 Og Os Oz Ofast`. |
| `--fail-on new`, `--fail-on never` | Fail on findings or keep them advisory. The default is `new` for comparisons and `never` for first scans. |
| `--limit N` | Display up to 25 sites by default. JSON and SARIF always contain all new sites. |
| `-j N`, `--jobs N` | Concurrent analysis jobs. Defaults to the available CPU count capped at 8. |
| `--timeout SEC` | Time per configure or build command, default 900 seconds. |
| `--unit-timeout SEC` | Time per compiler invocation, default 120 seconds. |

A check that fails to build or has incomplete coverage exits 2 regardless of
the finding policy. See [exit codes and report files](reports.md#exit-codes).

## trace

`ctgrep trace` replays the findings in the local report's `new` array.
It reads `ctgrep-scan/` or `ctgrep-diff/` in the current directory. If both
exist, specify which to use. You can pass one or more scan directories or
individual record files. After `ctgrep scan -o DIR`, use `ctgrep trace DIR`.

```sh
ctgrep trace
ctgrep trace --json trace.json
ctgrep trace --at mask.c:6
```

| Option | Effect |
| --- | --- |
| `--at LOCATION` | Restrict output to `file:line` or `file:line:column`. |
| `--json FILE` | Write a [JSON array of traces](examples/mask/trace.json) and keep the terminal output. |
| `--bisect` | For Clang, also check whether an optional LLVM pass changes the result when enabled. |
| `-j N`, `--jobs N` | Concurrent replays, with the same default as `scan`. |

## explain

`ctgrep explain` lists machine instructions for the functions with reported
findings. It uses the same default directory as `trace`. Supply a directory
or a single record file to choose a different input. With an individual
record, the listing includes every function unless filtered.

```sh
ctgrep explain
ctgrep explain --at mask.c:6:30
ctgrep explain --function unpack
```

`--at LOCATION` selects functions by a finding's source location.
`--function SYMBOL` selects a machine function by name. See
[local replay](reports.md#trace-the-decision-locally) for how to reproduce
a CI finding.

## doctor

`ctgrep doctor` builds the plugin and checks the C compiler selected by
`CC` or `cc`. Use `--cc DRIVER` to select another compiler and
`--cxx DRIVER` to check C++ as well.

```sh
ctgrep doctor --cc clang-18 --cxx clang++-18
ctgrep doctor --cc gcc-13 --cxx g++-13
```
