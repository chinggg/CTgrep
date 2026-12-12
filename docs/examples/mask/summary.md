## CTgrep found 1 site to review

Build from <code>Make</code>.

1 successful compilation, 3 conditional branches, 0 without comparable locations.

<code>Ubuntu clang version 18.1.3 (1ubuntu1) [build -Os, x86_64-pc-linux-gnu]</code>

Check whether these decisions depend on secrets. CTgrep does not infer secrecy.

| Rule | Location | Function | Source | Build | Instruction | First observed after |
| --- | --- | --- | --- | --- | --- | --- |
| <code>cjump</code> | <code>mask.c:6:30</code> | <code>unpack</code> | <code>out[8 * i + j] = mask &amp; 1665u;</code> | <code>clang-18 build -Os x86_64-pc-linux-gnu</code> | <code>JCC_1</code> | <code>—</code> |
