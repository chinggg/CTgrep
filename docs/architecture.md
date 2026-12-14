# How CTgrep works

CTgrep asks two questions about the same translation unit. Where was there
already a decision when the compiler first built its IR? Which conditional
jumps and conditional addresses remain just before assembly emission?
The compiler supplies both sets of facts. Python compares them and handles
builds, review policy and reports.

```text
compiler invocation
    │
    └── private analysis compilation with source locations
            ├── Clang    early LLVM IR   →   final MachineInstr
            └── GCC      early GIMPLE    →   final RTL
                          │                  │
                          └──── JSONL ───────┘
                                 │
                       per-unit findings
                                 │
                   inventory → comparison → reports
```

## Replaying a build

[project.py](../src/ctgrep/project.py) resolves the input separately in
each checkout. A scan can read an existing compilation database or query
Ninja's `compdb` tool. A Git comparison starts with fresh builds, since a
database saved in Git can point to the wrong working tree. CMake and Meson
use their own compilation databases so their caches keep the real compiler
paths. See the [CI guide](ci.md#what-ctgrep-infers) for selection order.

For Make and Autotools, [build.py](../src/ctgrep/build.py) exposes wrappers
for installed driver names on the build's `PATH`. Each wrapper runs the
selected driver with the original arguments. It records successful
`-c` calls before the build tool can delete response files. Commands given
after `--` retain their argument boundaries and terminal output. Only
`--build` and `--configure` accept user-supplied shell syntax.

In a combined script, a configuration probe can disappear before replay.
CTgrep excludes a captured command only when both the source and object
have disappeared and Git does not track the source. It records the count
in the report and the paths in the private build log. A generated input
that disappears together with its object can meet the same criterion.
Use a separate configure step or a database to avoid this ambiguity.

[command.py](../src/ctgrep/command.py) and [build.py](../src/ctgrep/build.py)
normalize a file, compilation database or captured command into one
[Job](../src/ctgrep/unit.py) per source and flag set. This preserves the
working directory, language, target and ordered driver arguments. Response
files are expanded while still available. Object, dependency and common
diagnostic outputs are removed from the replay command.

[compile.py](../src/ctgrep/compile.py) uses a private temporary directory,
adds debug locations and runs the corresponding observer. For Clang,
[flags.py](../src/ctgrep/flags.py) retains the macro and coverage effects
of `-ffile-prefix-map` but keeps local paths in debug locations. This lets
reports and traces locate sources in reproducible, out-of-tree builds.
The project's own compilation keeps all its original mappings.

A compiler failure, missing observation stream or incomplete final event
fails the analysis. An empty C translation unit can succeed with zero
functions. A build that captures no C or C++ compilations fails.

[toolchain.py](../src/ctgrep/toolchain.py) queries compiler macros and the
target, discovers matching headers and builds the C++ observers once per
toolchain. The cache key includes the observer sources, build command and
toolchain identities. A lock serializes concurrent writers and a completed
binary is moved into place atomically.

| Environment variable | Purpose |
| --- | --- |
| `CC`, `CXX` | Inherited by project builds. File mode defaults to `cc` and its C++ counterpart. With `--cc`, CTgrep infers the matching C++ driver unless you also set `--cxx`. |
| `CTGREP_LLVM_CONFIG` | An explicit matching `llvm-config`. Otherwise CTgrep tries the compiler directory and versioned names on `PATH`. |
| `CTGREP_HOST_CXX` | Native C++17 compiler used to build the observers. Defaults to `c++`, including for cross compilation. |
| `XDG_CACHE_HOME` | Parent of the `ctgrep` cache. Defaults to `~/.cache`. |

## Compiler boundaries

The observers run on Linux. We tested the C and C++ probe in `ctgrep doctor`
with Clang 10–22 and GCC 9–16. This checks both endpoints on a small
program. The [full reference matrix](../eval/README.md) covers Clang 14, 18
and 20. Install matching development packages from the compiler distribution.
LLVM and GCC plugin interfaces depend on the build and version.

### Clang

[clang.cpp](../src/ctgrep/native/clang.cpp) uses `-fpass-plugin` with the
[LLVM new pass manager](https://llvm.org/docs/WritingAnLLVMNewPMPass.html).
On Clang 12 and newer a required pass runs at pipeline start. Clang
10 and 11 skip that extension point at `-O0`, so the observer runs
immediately before the first module pass. It walks typed instructions, condition
operands and loop information. A loop step can be part of an existing
condition when it reads and writes the same local slot with only constant
additional operands. The walk stops at memory accesses and calls.

[codegen.cpp](../src/ctgrep/native/codegen.cpp) uses the target's instruction
selection and machine passes, then observes the final `MachineFunction`
in place of emitting assembly for this private invocation.
It leaves out the MachineOutliner, which runs by default at `-Oz` on
AArch64 and RISC-V. That pass copies repeated instruction sequences
unchanged into new functions but drops their source locations, so the
observer reads each sequence where the compiler produced it.

| Compiler | How the back end is reached |
| --- | --- |
| Clang 22 | The plugin's `PreCodeGenCallback` receives Clang's configured `TargetMachine`. |
| Clang 13–21 | Clang emits optimized bitcode. A helper linked to matching libLLVM constructs a target machine and runs code generation. |
| Clang 10–12 | Same bitcode path. The original build must explicitly enable `-fexperimental-new-pass-manager`. |

The bitcode path uses the module triple, data layout, target attributes,
ABI, code model, PIC mode and optimization level. Explicit `-mllvm` options
are passed to LLVM. Some driver-only backend settings do not travel with
bitcode. Check unusual configurations against the shipping binary. The
observers do not parse printed LLVM IR, MIR or disassembly.

### GCC

[gcc.cpp](../src/ctgrep/native/gcc.cpp) registers two
[GCC plugin passes](https://gcc.gnu.org/onlinedocs/gccint/Plugins-pass.html)
with `-fplugin`. The first reads GIMPLE after CFG construction. The second
reads RTL just before `final`. The same driver runs both passes. The
RTL iterator descends into instruction sequences, including MIPS delay
slots. A version check rejects incompatible plugin headers. GCC
conditional expressions can already have control flow at the first
observation, so identical source expressions may yield different evidence
across compilers.

## From compiler facts to review sites

Both adapters emit per-function JSON lines to a private file. Early sites
carry `[path, line, column, role]`. The role is `control`, `select` or
`other`. A direct condition may append its parameter number. Late
decisions carry the source position and instruction name.
A selected address also carries the defining selection's position and
instruction name. Human-readable instruction listings are opt-in.

[rules.py](../src/ctgrep/rules.py) collects the early sites across the
translation unit so that inlined callees keep their origins. It checks full
paths and exact positions first, falling back to the strongest role on the
same line when the column lacks a match. Control takes precedence at a
shared position.

- **`cjump`** uses LLVM's `isConditionalBranch` or GCC's `any_condjump_p`.
  A conditional branch at a selection or another computation is a
  review site. Existing control sites are excluded unless the compiler
  supplies evidence of a different predicate. The observers count
  stack-check failure edges separately, using the callee on a successor
  path. Missing or unmatched locations contribute to coverage notes.
- **`mmem`** follows a conditional selection through register copies and
  arithmetic in a basic block. The selection must originate at a comparable
  `other` site. A load or store must use the derived register in its address.
  Calls, inline assembly and register overwrites end tracking.

Clang can fold a selection into an existing `if` and give two different
conditions one source location. In the [regression fixture](../tests/data/select-merged-into-public-if.c)
the source branch tests parameter 4 and a new jump tests parameter 3.
The early observer records a one-based parameter number when the
condition uses a single integer parameter directly or through a promotable
local slot with one dominating store. At the machine boundary, the target
must recognize the comparison feeding the branch. Its input must be an
unmodified entry register with a matching parameter debug record. An
optimized IR selection at that location must also test this parameter.
Only a disagreement in the same function at the exact position overrides
the existing control classification.

GCC reads `IF_THEN_ELSE` and the address expression of `MEM` directly.
LLVM uses `isSelect` and the target's predication information for ARM
moves. On x86, AArch64, MIPS and RISC-V the observer also checks specific
TableGen opcode families with a single definition. In the archived matrix
`isSelect` alone misses all 299 selected-address pairs. Address operands come
from TableGen memory descriptors and `TargetInstrInfo`. For a pure load
without that metadata, explicit input registers are candidates. Stores
require evidence that the selected register participates in addressing.
This fallback and merged source positions can yield imprecise results.

Branch totals count instructions. Findings count distinct sites within a
function and compilation. CI retains standalone `mmem` findings so a single
build can report them. The paper's aggregate study applied additional
cross-configuration and manual filters. The raw reference replay compares
the two kinds before those study-specific filters.

## Comparing revisions

[match.py](../src/ctgrep/match.py) pairs findings one-to-one. The identity
includes translation unit, compiler family and major, target, variant,
rule, source file and function. A fingerprint anchors a site to its
trimmed source line and indentation-adjusted byte column. A selected
address uses both the memory operation and the selection feeding it.
Git mode first pairs surviving positions through line and byte edits,
then pairs remaining fingerprints. This keeps a copied statement from
hiding its original location. Saved baselines only need the fingerprints.

A file removed from the project can lose its old findings. A file still
present but missing a previously compiled configuration creates a coverage
gap. Counts of unmatched branches without source locations are compared by
function. These notes cannot establish whether a new source-level decision
appeared. Store inventories separately for different build profiles.

## Attribution and limits

[passes.py](../src/ctgrep/passes.py) follows IR and machine decisions
at a reported position. Clang pass instrumentation supplies the IR states.
Read-only observers after legacy function passes supply the machine states.
For GCC, [pass execution callbacks](https://gcc.gnu.org/onlinedocs/gccint/Plugin-API.html)
record the GIMPLE and RTL states before enabled passes. CTgrep attributes
a change to the preceding pass only across consecutive observations of
the same function. A snapshot with `before: true` has no such predecessor.

The final uninterrupted appearance of the branch or selection determines
the displayed pass. Replay must reproduce the scan's findings. Inlining,
coarse locations and passes without callbacks can still make attribution
ambiguous. For Clang, optional `--bisect` uses LLVM's optimization bisector
diagnostics to identify an adjacent off/on transition. Neither feature is
needed for detection.

- Analysis ends before assembly and linking. LTO, assembly-only inputs,
  linker transformations and hardware timing are outside its scope.
- Debug information can disappear, conflate expressions or point to a macro
  expansion. The parameter check above only handles direct predicates
  in an entry block. Merged locations can still hide a new decision.
- Address tracking is local to a block and does not model spills or general
  aliasing. Some targets expose incomplete address or select information.
- Extra findings need source review. No annotation or inference of secret
  inputs is implicit in a pass or a regression.
