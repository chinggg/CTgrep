# Working on CTgrep

The Python driver uses the standard library. The C++ observers build on
first use. Install [uv](https://docs.astral.sh/uv/getting-started/installation/)
and the [development files for Clang and GCC](docs/ci.md#command-line).
The [evaluation image](eval/Dockerfile) lists the full set of Ubuntu packages.
Run the following from the repository root.

```sh
uv sync --locked
uv run ctgrep doctor --cc clang-18 --cxx clang++-18
uv run ctgrep doctor --cc gcc-13 --cxx g++-13
uv run pytest -q -rs
uv run python eval/toolchains.py clang-18 gcc-13 --trace
uv run ruff check src tests eval/groundtruth eval/toolchains.py
uv run ruff format --check src tests eval/groundtruth eval/toolchains.py
```

The pass and code-generation regression cases pin Clang 18.
Cross-target cases skip if their C headers are missing. Use
`CTGREP_TOOLCHAIN_BIN` and `CTGREP_SYSROOT` for a custom test toolchain
and `CTGREP_TEST_GCC` to select GCC.
The project integration tests also exercise CMake, Ninja, Meson, Autoconf
and Automake. Install these build tools to run the full suite.

Read [the architecture](docs/architecture.md) for the observation format
and the boundaries between compiler-specific code and shared policy.

- A new compiler version should pass `doctor` for C and C++. Check the first
  and final events on empty units and compare at least one real decision
  with the compiler's own output.
- A detection change should include a small positive case, a nearby negative
  case and the [reference replay](eval/README.md). Preserve the archived
  reference files. Record changes in additional sites separately.
- A build or CI change should exercise a clean project and a failing one.
  Check the process exit code, `report.json`, SARIF and the Markdown summary.
- For C++ formatting use `clang-format-18 -i --sort-includes=false
  src/ctgrep/native/*`. GCC plugin headers depend on include order.

Run `uv build` to build both distributions. The wheel includes the native
observer sources. The source archive also includes the tests, documentation,
[paper](docs/SP27-ctgrep.pdf) and archived examples so you can run the
[evaluation](eval/README.md) after extraction.

The tests create disposable repositories locally. Do not commit project
sources, compiler binaries, private build arguments or scan directories.
