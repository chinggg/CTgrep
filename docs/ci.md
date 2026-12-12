# Check pull requests with CTgrep

CTgrep builds the base and candidate commits, then flags new sites for
review. Your first pull request check needs no saved baseline.

[GitHub Actions](#github-actions) · [Command line](#command-line) ·
[Check a single build](#check-a-single-build) · [Build options](cli.md#build-options) ·
[Read the report](reports.md)

## GitHub Actions

Save this as `.github/workflows/ctgrep.yml`. It uses Ubuntu 24.04's default
GCC. Include your library's usual build dependencies in the install step.

```yaml
name: Constant-time review
on: pull_request
permissions:
  contents: read

jobs:
  ctgrep:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
          persist-credentials: false
      - run: |
          sudo apt-get update
          sudo apt-get install -y g++ gcc-13-plugin-dev python3-venv
      - uses: chinggg/CTgrep@dev
```

The [action](../action.yml) installs CTgrep, builds both revisions and
annotates the affected lines. Open the **job summary** to verify the
compiler, optimization level and compilation count. Each new site includes
a source excerpt and, when available, the compiler pass where it appeared.
The action saves [four reports](reports.md#report-files) in the `ctgrep`
artifact before failing the job for new sites or an incomplete check.

**Match the build you ship.** Keep the job's compiler, flags and environment.
For a job that uses Clang 18, install `clang-18 llvm-18-dev` in place of
`gcc-13-plugin-dev`. If a script sets your release flags, use it for the
last step so both checkouts run the same command.

```yaml
- uses: chinggg/CTgrep@dev
  with:
    build: ./ci/build.sh
```

Use a reviewed commit SHA in place of `@dev` when pinning the action.
Build scripts, compiler flags and compilation databases can execute code.
Run untrusted changes on disposable runners without secrets or write
access. Keep the `pull_request` trigger for these builds.

## Command line

On Linux, install [uv](https://docs.astral.sh/uv/getting-started/installation/),
Git and the project's build dependencies. CTgrep uses Python 3.10 or later,
a host C++17 compiler and development files matching the compiler being
checked. On Ubuntu 24.04, install `g++ gcc-13-plugin-dev` for GCC 13 or
`g++ clang-18 llvm-18-dev` for Clang 18.

Run this from **your library's root**.

```sh
uvx --from git+https://github.com/chinggg/CTgrep.git@dev ctgrep ci
```

Open `ctgrep-out/summary.md`. By default, exit **0** means no new findings,
**1** means new findings and **2** means the check failed or coverage
was incomplete. [Read the report](reports.md) for details.

For repeated use, run `uv tool install .` **in the CTgrep checkout**.
With [uv's tool directory](https://docs.astral.sh/uv/guides/tools/) on
your `PATH`, return to the library. For example, to compare your entire
branch with `origin/main` using the project's build script, run

```sh
ctgrep ci --base origin/main -- ./ci/build.sh
```

Omit `-- ./ci/build.sh` for the [default build](#what-ctgrep-infers).
CTgrep creates two temporary clones from local Git history. It excludes
uncommitted edits. Both builds inherit the job environment.
`GITHUB_WORKSPACE` and `CI_PROJECT_DIR` follow each clone when set.

| Where you run `ctgrep ci` | Base compared with `HEAD` |
| --- | --- |
| [GitHub Actions](https://docs.github.com/en/actions/reference/workflows-and-actions/variables) | PR base SHA, merge queue base SHA or the push event's `before` |
| [GitLab CI](https://docs.gitlab.com/ci/variables/predefined_variables/) | `CI_MERGE_REQUEST_DIFF_BASE_SHA` or `CI_COMMIT_BEFORE_SHA` |
| Local Git | First parent (`HEAD^1`) |

Fetch both commits before the check. Use `--base REF` or `--head REF` to
select other commits. A missing or all-zero event base requires an explicit
base or a first scan.

## Check a single build

Use `ctgrep scan` for uncommitted changes or when the job already built
exactly the configuration you need. Without build metadata, a scan can
[build the project](#what-ctgrep-infers) itself. A first scan writes
`ctgrep-scan/summary.md` and exits **0** even if it finds sites to review.
Build and coverage failures still exit **2**.

**CMake, Meson or Ninja.** Append a step after compilation in the same
workspace, with the same generated files, toolchain and sysroot.

```sh
ctgrep scan
```

CTgrep reads `compile_commands.json` or queries [Ninja](https://ninja-build.org/manual.html#_extra_tools).
This works even if no objects needed rebuilding. With CMake's Unix
Makefiles generator, enable [compilation database export](https://cmake.org/cmake/help/latest/variable/CMAKE_EXPORT_COMPILE_COMMANDS.html)
once. Set `CMAKE_EXPORT_COMPILE_COMMANDS=ON` before the first configure or
run `cmake -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON` for an existing cache.

**Make or a build script.** In a clean job, prefix the compilation step.
For example, if the build uses Autotools, leave the configure step in place.

```sh
./configure --disable-shared
ctgrep scan -- make -j4
```

If a script handles both steps, use `ctgrep scan -- ./ci/build.sh`.
Arguments after `--` go directly to the program. Use `--build` for a
Bash command with pipes or multiple steps. An explicit `--configure`
runs before capture and keeps configure probes out of the scan.

### Compare with a saved scan

Save `ctgrep-scan/inventory.json` from a successful, reviewed build.
Restore it in the candidate job and compare using the same compiler,
target and flags. Keep one reviewed inventory per configuration.

```sh
ctgrep scan --baseline previous/inventory.json
```

For Make, append `-- make -j4` just as on the first scan. Comparisons write
`ctgrep-diff/` and fail on new sites by default. Only replace the trusted
inventory after reviewing the new build.

On GitHub Actions, use `mode: scan` for the first scan. Once the job restores
a trusted inventory, the `baseline` input selects `scan` automatically.

```yaml
- uses: chinggg/CTgrep@dev
  with:
    baseline: previous/inventory.json
```

## What CTgrep infers

1. **Explicit inputs win.** Supply a command, `--file` or `--compdb` to
   select a specific build. For a subproject, `-C path/to/library` changes
   the root for `--file` and `--compdb`. Output and baseline paths stay
   relative to the calling directory.
2. **A scan looks for build metadata.** CTgrep checks the root, its immediate
   children and up to two more levels under `build` and `out`. A top-level
   `compile_commands.json` symlink selects a profile. Use `--compdb DIR` to
   choose among several builds. The database supplies each file's compiler
   and flags. CTgrep accepts `arguments` and POSIX-quoted `command` entries
   without expanding shell variables.
3. **Fresh checkouts use project defaults.** CTgrep tries Make, an existing
   `./configure` plus Make, CMake, Meson, then `autoreconf -fi` followed by
   configure and Make. Install Autoconf and Automake for projects that need
   them. In `ci`, the command `-- make -j4 library` still gets Autotools
   setup when needed. For `-- cmake --build build` and `-- meson compile -C build`
   CTgrep configures the requested directory if missing.

Keep your normal `CC`, `CXX` and flags. Use `--cc` only to override the
compiler. It also selects its C++ counterpart unless you supply `--cxx`.
Make capture records successful `-c` calls through compiler names on `PATH`.
Compiler caches, absolute paths and up-to-date objects can bypass capture.
CTgrep never runs `make clean` on its own. Verify the compilation count and
optimization settings in the [report](reports.md).

## Common adjustments

| Symptom or goal | Action |
| --- | --- |
| Missing compiler development files | Run `ctgrep doctor --cc clang-18` or `ctgrep doctor --cc gcc-13` in the same environment as the build |
| No objects captured | Check `build.log`, prefix a clean build with `ctgrep scan --` or select a database with `--compdb` |
| Missing base revision | Fetch both commits. A shallow checkout often lacks the base. |
| External source path in `ci` | Regenerate the compilation database in `--configure`. Use `scan` for a build spanning multiple repositories. |
| Several release profiles | Pass `--levels O1 O3 Os` to add replays. The captured flags remain the `build` variant. |
| Large build | Set `-j 4` for analysis, `--timeout 1800` per build command or `--unit-timeout 240` per compiler invocation |
| Slow attribution | Pass `--no-trace` in `ci` or `trace: 'false'` in the Action. Attribution is optional. |
| Link-time optimization | Configure a separate non-LTO build. The linked binary requires separate verification. |
