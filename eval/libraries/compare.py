#!/usr/bin/env python3
"""Compare `ctgrep scan` results on the paper's libraries with the original CTgrep's records.

expected/<lib>_levels_<TARGET>_unique.csv  rows the patched-LLVM CTgrep recorded per optimization level
expected/<lib>_flag1_<TARGET>_unique.csv   rows it recorded only with an additional flag
expected/paper_findings.csv                the paper's final list (Tables 2 and 3): the rows that survived
                                           its filters, with the manual `leaks_secret` verdict
(all copied unchanged from reproduce/data at tag artifact-sp27-v1.1; clang 18).

A row is a kind (cjump or mmem), a source position (line, column, text of the line) and the
levels it was recorded at. For every scan in OUT, named <lib>-<TARGET>-<levels|cmov>, the table
says how many of those (row, level) pairs CTgrep reports with the same kind, position and level:

  cjump, mmem  all rows of the original for that configuration
  in paper     the cjump rows that are in the paper's final list
  same line    the same, counting a row as found when CTgrep reports a cjump at that level on a
               line with the same text (the recorded line numbers of a few files are off by some
               lines against the paper's commit, and one statement can hold several columns)
  secret       the rows of `in paper` that the paper judged secret-dependent
  only here    positions CTgrep reports that the original never recorded for that library and target

usage: compare.py OUT       (also writes OUT/compare.json with every missed and additional position)
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent / 'expected'
LEVELS = ['O0', 'O1', 'O2', 'O3', 'Ofast', 'Os', 'Oz']
FLAG = {'levels': '', 'cmov': '--x86-cmov-converter-force-all'}
csv.field_size_limit(10 ** 9)


def recorded(lib: str, target: str, mode: str) -> dict:
    """(kind, line, col, text) -> levels, for the rows of one configuration."""
    rows = defaultdict(set)
    path = HERE / f'{lib}_{"levels" if mode == "levels" else "flag1"}_{target}_unique.csv'
    if path.exists():
        with path.open(newline='') as fh:
            for r in csv.DictReader(fh, delimiter='\t'):
                if r['type'] in ('cjump', 'mmem'):
                    levels = {t[:-len(FLAG[mode])] if FLAG[mode] else t for t in r['optimization'].split('|')
                              if t.endswith(FLAG[mode])} & set(LEVELS)
                    if levels:
                        rows[(r['type'], int(r['line']), int(r['col']), r['source'].strip())] |= levels
    return rows


def paper(lib: str) -> dict:
    with (HERE / 'paper_findings.csv').open(newline='') as fh:
        return {(int(r['line']), int(r['col']), r['source'].strip()): r['leaks_secret'] == 'YES'
                for r in csv.DictReader(fh) if r['lib'] == lib and 'clang18' in r['clangversion'].split('|')}


def reported(scan: Path) -> tuple[dict, dict]:
    """(kind, line, col, text) -> levels, and -> one finding, for a scan output directory."""
    inventory = json.loads((scan / 'inventory.json').read_text())
    root = scan.parent / 'src' / scan.name
    texts: dict[str, list[str]] = {}
    rows, example = defaultdict(set), {}
    for f in inventory['findings']:
        if f['variant'] not in LEVELS:
            continue
        path = root / f['file']
        if f['file'] not in texts:
            texts[f['file']] = path.read_text(errors='replace').splitlines() if path.is_file() else []
        lines = texts[f['file']]
        key = (f['kind'], f['line'], f['column'], lines[f['line'] - 1].strip() if f['line'] <= len(lines) else '')
        rows[key].add(f['variant'])
        example.setdefault(key, f)
    return rows, example


def main():
    out = Path(sys.argv[1])
    detail = {}
    total = defaultdict(lambda: [0, 0])
    print(f'{"scan":26} {"cjump":>11} {"mmem":>11} {"in paper":>11} {"same line":>11} {"secret":>11} {"only here":>9}')
    for scan in sorted(p for p in out.iterdir() if (p / 'inventory.json').exists()):
        lib, target, mode = scan.name.split('-')
        expected, final = recorded(lib, target, mode), paper(lib)
        got, example = reported(scan)
        ever = set(recorded(lib, target, 'levels')) | set(recorded(lib, target, 'cmov'))

        def count(keys, column=None):
            pairs = [(k, lv) for k in keys for lv in expected[k]]
            found = sum(lv in got.get(k, ()) for k, lv in pairs)
            if column:
                total[column][0] += found
                total[column][1] += len(pairs)
            return f'{found:>5}/{len(pairs):<5}'

        cjump = [k for k in expected if k[0] == 'cjump']
        by_text = defaultdict(set)
        for k, levels in got.items():
            by_text[(k[0], k[3])] |= levels
        in_paper = [(k, lv) for k in cjump if k[1:] in final for lv in expected[k]]
        same = sum(lv in by_text[(k[0], k[3])] for k, lv in in_paper)
        total['same line'][0] += same
        total['same line'][1] += len(in_paper)
        same_line = f'{same:>5}/{len(in_paper):<5}'
        missed = sorted((k, sorted(expected[k] - got.get(k, set()))) for k in expected if expected[k] - got.get(k, set()))
        extra = sorted(k for k in got if k not in ever)
        print(f'{scan.name:26} {count(cjump, "cjump")} {count([k for k in expected if k[0] == "mmem"], "mmem")} '
              f'{count([k for k in cjump if k[1:] in final], "in paper")} {same_line} '
              f'{count([k for k in cjump if final.get(k[1:])], "secret")} {len(extra):>9}')
        detail[scan.name] = {
            'missed': [{'kind': k[0], 'line': k[1], 'column': k[2], 'source': k[3], 'levels': lv, 'in_paper': k[1:] in final}
                       for k, lv in missed],
            'only_here': [{'file': example[k]['file'], 'kind': k[0], 'line': k[1], 'column': k[2], 'source': k[3],
                           'function': example[k]['function'], 'instruction': example[k]['instruction'],
                           'levels': sorted(got[k])} for k in extra]}
    print(f'{"TOTAL":26} ' + ' '.join(f'{total[c][0]:>5}/{total[c][1]:<5}' for c in
                                      ('cjump', 'mmem', 'in paper', 'same line', 'secret')))
    (out / 'compare.json').write_text(json.dumps(detail, indent=1))


if __name__ == '__main__':
    main()
