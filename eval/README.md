# Reproduce the CTgrep checks

The first two checks compile examples from the [S&P ’27 paper](../docs/SP27-ctgrep.pdf)
with this rewrite. The third regenerates the published statistics from
archived measurements.

| Check | Input | Local result |
| --- | --- | --- |
| [Reference matrix](groundtruth/replay.py) | 19 snippets, 24 archived tables, 7 optimization levels | All 1,436 recorded position and level pairs recovered |
| [Appendix A](groundtruth/original.py) | 19 saved Compiler Explorer configurations | 19/19 examples matched at the requested compiler releases |
| [Published aggregates](reproduce.sh) | Recorded data from seven libraries | All values checked by the artifact verifier matched |

## Run the default checks

From the repository root, use [uv](https://docs.astral.sh/uv/getting-started/installation/)
and a fresh output directory.

```sh
uv run --locked eval/run_all.sh results/check
```

This runs the reference matrix and 14 local Git comparisons. It uses no
network after installation. The compiler packages, cross headers and build
tools are listed in the [Dockerfile](Dockerfile).

```sh
docker build -f eval/Dockerfile -t ctgrep-eval .
docker run --rm -v "$PWD/results:/out" ctgrep-eval
docker run --rm ctgrep-eval pytest -q -rs
```

Set `JOBS` for analysis parallelism, `CTGREP_TOOLCHAIN_BIN` for a directory
of versioned Clang drivers and `CTGREP_SYSROOT` for a multi-target sysroot.
The host used here was x86-64 Linux. Each Clang installation needs a
matching `llvm-config` and development files. The CI fixtures also use Git,
Make, jq and the `ctgrep` executable on `PATH`.

## Reference matrix

```sh
uv run --locked eval/groundtruth/replay.py --out results/full -j 8
uv run --locked eval/groundtruth/replay.py --versions 18 --out results/clang18
```

The sources and tab-separated tables in `groundtruth/snippets` and
`groundtruth/expected` are byte-for-byte copies from
[artifact-sp27-v1.1](https://github.com/chinggg/CTgrep/tree/artifact-sp27-v1.1/groundtruth).
The replay commands check all 44 files, including compiler configurations,
against [SHA256SUMS](groundtruth/SHA256SUMS) before compiling.
The comparison key is compiler major, target cell, file, line, column,
rule and optimization level. The two rules are `cjump` and `mmem`.
The auxiliary division inventory (`mdiv`) falls outside these two checks.

| Rule | Positions recovered | Position and level pairs recovered | Additional positions | Additional pairs |
| --- | ---: | ---: | ---: | ---: |
| `cjump` | 204 / 204 | 1,137 / 1,137 | 7 | 36 |
| `mmem` | 68 / 68 | 299 / 299 | 15 | 79 |

The run used Clang 14.0.6, 18.1.8 and 20.1.8. The same counts were
verified on Ubuntu 24.04 with Clang 14.0.6, 18.1.3 and 20.1.2. Each
compiler covers x86-64,
i386, AArch64, ARM, RISC-V, MIPS64, MIPS32 and little-endian MIPS32 at
`O0 O1 O2 O3 Ofast Os Oz`. The artifact overrides every BINSEC target
cell to x86-64 with forced cmov conversion. Those repeated cells count
separately.

Of 3,192 requested compilations, 2,828 completed. The runner recognizes
two specific unsupported cases by configuration and compiler diagnostic.
Clang 14 rejects the forced cmov option in 280 cells. Four 32-bit targets
reject `__int128` in 84 cells. All other failures are errors.
`summary.json` records compiler versions, counts, missed pairs, extra
positions and extra pairs. Extra pairs include levels absent from a
previously recorded position. The 22 extra positions across compiler,
target and rule combinations correspond to three distinct source
coordinates. `additional_sites` groups these by file, line and column.
Exit 1 means missing pairs and exit 2 means the run failed.
Additional positions require review. The tables establish recall against
the artifact, without establishing precision.

## Appendix A

[compiler_configs.json](groundtruth/compiler_configs.json) preserves the
source links, languages, compiler versions and options recorded in the
artifact. Some `.c` examples were compiled as C++. Local toolchain paths
replace Compiler Explorer's installation-specific defaults.

```sh
# Use clang and clang++ with suffixes -13, -14, -15 and -18 on PATH
uv run --locked eval/groundtruth/original.py --out results/appendix

# Require a matching compiler in each DIR/X.Y.Z/bin
uv run --locked eval/groundtruth/original.py --releases /opt/llvm --out results/exact
```

The strict run used stock Clang 13.0.0, 13.0.1, 14.0.0, 15.0.0 and 18.1.0.
These additional releases are outside the default evaluation image. If
the runner reports a version mismatch, check `bin/clang --version` and
`bin/llvm-config --version` inside the requested release directory. On
Linux a conflicting `LD_LIBRARY_PATH` can load another patch release's
shared libraries even when the path to the executable is correct.

The runner requires at least one source position of the expected kind per
example, 18 branch cases and one selected address. It uses the union of
the archived positions plus two explicit Clang 15 locations absent from
the matrix, in `precompute` and `point_mul`. `original.json` exposes every
observed and matched location, along with the actual versions and targets.

## Aggregate verification

From a Git checkout with the artifact tag and [uv](https://docs.astral.sh/uv/)
installed, run

```sh
git fetch origin tag artifact-sp27-v1.1
eval/reproduce.sh results/published
```

The script extracts only `reproduce/` from the pinned artifact commit.
It runs the original figure and table generator in isolation and checks
its output against `expected_results.json`. The first run may download
the plotting dependencies. Output includes Tables 2 and 3, the figure
PDFs and `reproduced_results.json`. These numbers come from archived
measurements and manual annotations. The large seven-library compiler
and flag campaign has not been rerun with the new implementation.

## Compiler compatibility

```sh
uv run --locked eval/toolchains.py clang-18 gcc-13 --trace --out results/compilers.json
```

The [probe runner](toolchains.py) takes C driver paths and infers their
C++ counterparts. It compiles small programs with no system headers to
check existing control flow, empty units and stack protection. On x86-64
it also checks known compiler-generated branches, selected addresses
and a merged predicate. Clang lowers an integer mask to a branch on i386
across the tested versions. The x86-64 division probe expects a fast path
starting with Clang 11.
Pass the actual cross-compiler driver for GCC and install its matching
plugin headers. No target runtime is required. With `--trace`, the runner
also repeats each compilation with pass tracing and instruction listings
enabled, requiring identical final findings, branch counts and targets.

On x86-64, Clang 10–22 and GCC 9–16 passed 578 C and C++ checks. Clang 10–12
used `-fexperimental-new-pass-manager`. GCC 12 passed another 154 checks
using i686, AArch64, armhf, RISC-V 64, MIPS, MIPSel and MIPS64 cross
compilers. These small probes check integration. Only the reference matrix
above measures recall against the archived tables.

## Other checks

`eval/adversarial/run.sh OUT` creates small local repositories to test
source moves, renames, formatting, regressions and fixes. All 14 comparisons
matched the expected CI behavior with Clang 18.1.8.

The older `libraries/`, `libsodium/` and `pqclean/` experiments are retained
for their historical inputs and comparison scripts. They require external
source checkouts and are excluded from the default checks and results above.
