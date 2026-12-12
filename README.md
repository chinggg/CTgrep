# CTgrep

CTgrep checks constant-time C and C++ code for compiler-induced branches
and conditionally selected memory addresses. This rewrite of the tool from
our [IEEE S&P ’27 paper](docs/SP27-ctgrep.pdf) runs with stock Clang and GCC
on Linux.

[Quick start](#quick-start) · [Commands](#commands) · [All options](docs/cli.md) ·
[CI](docs/ci.md) · [Agent setup](docs/agent.md) · [Paper results](eval/README.md)

## Quick start

On **Ubuntu 24.04 x86-64**, [install uv](https://docs.astral.sh/uv/getting-started/installation/)
and run the following.

```sh
# Refresh the package list.
sudo apt-get update

# Install the build tools and Clang 18 development files.
sudo apt-get install -y git make clang-18 llvm-18-dev g++

# Download CTgrep and the example.
git clone --branch dev https://github.com/chinggg/CTgrep.git

# Enter the repository.
cd CTgrep

# Install the ctgrep command.
uv tool install .
```

For a one-off run, skip `uv tool install .` and use `uv run ctgrep` in this
checkout. See [compiler requirements](docs/ci.md#command-line) for other toolchains.

### See a mask become a branch

Run `ctgrep scan` and `ctgrep trace` in `examples/mask`. The optional `cat`
commands show the [source](examples/mask/mask.c#L5-L6) and reports.

```console
# Enter the example project.
$ cd examples/mask

# Look at how the two loops use a mask to choose between 0 and 1665.
$ cat mask.c
void unpack(unsigned short out[256], const unsigned char in[32])
{
    for (unsigned i = 0; i < 32; ++i) {
        for (unsigned j = 0; j < 8; ++j) {
            unsigned mask = -((in[i] >> j) & 1u);
            out[8 * i + j] = mask & 1665u;
        }
    }
}

# Scan the project using the compiler and flags in its Makefile.
$ ctgrep scan
CTgrep using Make
CTgrep review  1 compilation, 1 site to review, 0 known, 0 incomplete
mask.c:6:30  cjump  unpack [build -Os]  JCC_1
Reports in ctgrep-scan/
Run 'ctgrep trace' to see the compiler passes.

# Find the compiler pass that introduced the jump on line 6.
$ ctgrep trace
mask.c:6:30  cjump  unpack [build -Os]
  InstCombinePass
    IR  select
  X86 DAG->DAG Instruction Selection (x86-isel)
    machine code  select CMOV32rr
  X86 cmov Conversion (x86-cmov-conversion)  <== introduced here
    machine code  branch JCC_1

# Read the scan summary (excerpt).
$ cat ctgrep-scan/summary.md
## CTgrep found 1 site to review
...
1 successful compilation, 3 conditional branches, 0 without comparable locations.
...

# See the same finding in the JSON report (excerpt).
$ cat ctgrep-scan/report.json
{
  ...
  "new": [
    {
      "kind": "cjump",
      "function": "unpack",
      "file": "mask.c",
      "line": 6,
      "column": 30,
      "basis": "arithmetic",
      "instruction": "JCC_1",
      ...
    }
  ],
  ...
}
```

[Clang 18 at `-Os`](examples/mask/Makefile) emitted two loop branches and a
third jump for the mask on line 6. Check whether the input bit can be secret.

[Summary](docs/examples/mask/summary.md) · [Full JSON](docs/examples/mask/report.json) ·
[SARIF](docs/examples/mask/report.sarif) · [Baseline](docs/examples/mask/inventory.json) ·
[Report guide](docs/reports.md)

## Commands

```console
# List the commands and common examples.
$ ctgrep --help
usage: ctgrep COMMAND [OPTIONS]

Review compiler changes to constant-time C and C++ code.

options:
  -h, --help  show this help message and exit
  --version   show program's version number and exit

commands:
  COMMAND     use 'ctgrep COMMAND --help' for all options
    scan      check the current project or one file
    ci        compare two Git commits for new findings
    trace     follow findings through compiler passes
    explain   show annotated machine instructions
    doctor    test the compiler and development headers
    help      show help for a command

Examples
  ctgrep scan
  ctgrep trace
  ctgrep scan -- make -j4
  ctgrep ci
  ctgrep help scan
```

| Task | Example |
| --- | --- |
| [List all options for a command](docs/cli.md) | `ctgrep help scan` or `ctgrep scan --help` |
| [Scan your own library](docs/cli.md#scan) | `ctgrep scan` in the project root |
| [Check a single file](docs/cli.md#scan) | `ctgrep scan --file src/field.c -- -O2` |
| [Compare a branch](docs/cli.md#ci) | `ctgrep ci --base origin/main` |
| [Scan and trace in one run](docs/cli.md#scan) | `ctgrep scan --trace` |
| [Save the pass history](docs/examples/mask/trace.json) | `ctgrep trace --json trace.json` |
| [Trace just one line](docs/cli.md#trace) | `ctgrep trace --at mask.c:6` |
| [Inspect machine instructions](docs/examples/mask/explain.txt) | `ctgrep explain --function unpack` |
| [Repeat the example without optimizations](docs/cli.md#scan) | `ctgrep scan -- make CFLAGS=-O0` |
| [Check the toolchain](docs/cli.md#doctor) | `ctgrep doctor --cc clang-18` |

## Check a pull request

On GitHub Actions, add `- uses: chinggg/CTgrep@dev` to a job with full
Git history and matching compiler headers. The [complete workflow](docs/ci.md#github-actions)
builds both revisions, annotates new sites and saves the reports.
On other runners, run [`ctgrep ci`](docs/ci.md#command-line) from your
project root.

By default, comparisons exit **1** for new findings. A first scan is
advisory. Incomplete checks and build failures exit **2**.

[Read a report](docs/reports.md) · [Compiler support and limitations](docs/architecture.md#compiler-boundaries) ·
[Contribute](CONTRIBUTING.md) · [Original artifact](https://github.com/chinggg/CTgrep/tree/artifact-sp27-v1.1)

## Citation

```bibtex
@inproceedings{SP27-ctgrep,
  author    = {Liu, Jing and Gavier, Luc{\'i}a Martinez and Zhang, Zhiyuan and B{\"o}hme, Marcel and Barthe, Gilles},
  title     = {Analyzing Compiler-induced Constant-time Violations with Compiler at Scale},
  year      = {2027},
  booktitle = {IEEE Symposium on Security and Privacy},
  series    = {IEEE S\&P'27},
}
```

The [paper](docs/SP27-ctgrep.pdf) is also available on the
[author’s website](https://liuj.ing/papers/SP27-ctgrep.pdf).
The CTgrep code is licensed under the [MIT License](LICENSE).
