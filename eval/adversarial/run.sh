#!/bin/bash
# Small generated repositories with known answers for `ctgrep ci`, compiled natively with clang-18
# on an x86-64 host. mask, known and moved build with -mllvm --x86-cmov-converter-force-all, which
# makes clang turn every cmov into a branch, so that a mask select reliably becomes a branch.
#
#   mask   base combines table entries; H1 replaces that with a mask select on the secret `bit`
#          (the cmov converter turns it into a branch) -> 1; H2 edits the table -> 0;
#          H3 renames a variable -> 0
#   known  the base already has that mask branch; TAB, REN, CODE, R1, R2, R3 edit around it
#          without adding compiler-introduced code -> 0, and the finding is still matched (known = 1)
#   moved  the base has the H1 finding; MOVE shifts it down, REN renames on its line, FMT
#          reformats it -> 0, and the finding is still matched (known = 1)
#   kyber  clangover: Kyber poly_frommsg without its value barrier (VULN) -> 1; with the
#          barrier restored (FIX, base = VULN) -> 0
#
# usage: eval/adversarial/run.sh OUT     (writes OUT/results.tsv; a MISMATCH line is a failure)
set -euo pipefail
out=$(realpath -m "$1")
ctgrep=${CTGREP_BIN:-ctgrep}
cc=${CC:-${CTGREP_TOOLCHAIN_BIN:+$CTGREP_TOOLCHAIN_BIN/}clang-18}
if [[ -e "$out" ]]; then
  echo "Use a fresh output directory. $out already exists." >&2
  exit 2
fi
mkdir -p "$out"
failed=0

new_repo() {  # dir: a repository whose first commit (tag base) holds the files written by the caller
  git -C "$1" init -q; git -C "$1" config user.email t@t; git -C "$1" config user.name t
  git -C "$1" add -A; git -C "$1" commit -qm base; git -C "$1" tag base
}
variant() {  # dir tag sed-expression: a commit on top of base that applies the edit to s.c
  git -C "$1" checkout -q base; sed -i "$3" "$1/s.c"
  git -C "$1" commit -qam "$2"; git -C "$1" tag "$2"
}
check() {  # repo base head expected-exit [expected number of known findings]
  repo=$1 base=$2 head=$3 want=$4 want_known=${5:-}
  rc=0
  CC=$cc "$ctgrep" ci --repo "$out/$repo" --base "$base" --head "$head" --output "$out/$repo-$head" \
    --build 'make CC="$CC" CFLAGS="-O2 -mllvm --x86-cmov-converter-force-all"' > "$out/$repo-$head.log" 2>&1 || rc=$?
  known=$(jq .known "$out/$repo-$head/report.json")
  ok=ok
  [ "$rc" = "$want" ] || ok=MISMATCH
  [ -z "$want_known" ] || [ "$known" = "$want_known" ] || ok=MISMATCH
  if [[ "$ok" == MISMATCH ]]; then failed=1; fi
  printf '%s\t%s\texpected=%s\tgot=%s\tknown=%s\t%s\n' "$repo" "$head" "$want" "$rc" "$known" "$ok" \
    | tee -a "$out/results.tsv"
}

makefile='CC ?= clang
CFLAGS ?= -O2
all: s.o
%.o: %.c
	$(CC) $(CFLAGS) -c $< -o $@'
prelude='#include <stdint.h>
#include <stdbool.h>
static const uint32_t T[8] = {3,1,4,1,5,9,2,6};
static int nz(uint32_t x) { return (x|-x)>>31; }
static uint32_t mk(uint32_t bit) { return -(uint32_t) nz(bit); }
uint32_t sel(uint32_t x, uint32_t y, bool bit, int pub) {
  uint32_t m = mk(bit); uint32_t r = 0;'

mkdir "$out/mask"; echo "$makefile" > "$out/mask/Makefile"
printf '%s\n%s\n%s\n%s\n}\n' "$prelude" '  r = (x&T[pub&7]) | (y&~T[pub&3]);' '  if (pub > 0) r += m;' '  return r;' > "$out/mask/s.c"
new_repo "$out/mask"
variant "$out/mask" H1 's/r = (x&T\[pub&7\]) | (y&~T\[pub&3\]);/r = (x\&m) | (y\&~m) ^ T[pub\&7];/'
variant "$out/mask" H2 's/{3,1,4,1,5,9,2,6}/{3,1,4,1,5,9,2,7}/'
variant "$out/mask" H3 's/uint32_t r = 0;/uint32_t res = 0;/; s/ r = (x/ res = (x/; s/ r += m/ res += m/; s/return r;/return (res);/'

mkdir "$out/known"; echo "$makefile" > "$out/known/Makefile"
printf '%s\n%s\n%s\n%s\n}\n' "$prelude" '  r = (x&m) | (y&~m);' '  if (pub > 0) r += 1;' '  return r + T[pub & 7];' > "$out/known/s.c"
new_repo "$out/known"
variant "$out/known" TAB 's/{3,1,4,1,5,9,2,6}/{3,1,4,1,5,9,2,7}/'
variant "$out/known" REN 's/uint32_t r = 0;/uint32_t res = 0;/; s/ r = (x/ res = (x/; s/ r += 1/ res += 1/; s/return r +/return res +/'
variant "$out/known" CODE 's/return r + T/return r - T/'
variant "$out/known" R1 's/if (pub > 0)/if (0 < pub)/'
variant "$out/known" R2 's/return r + T\[pub & 7\];/return T[pub \& 7] + r;/'
variant "$out/known" R3 's/uint32_t r = 0;/uint32_t r = (uint32_t)0;/'

mkdir "$out/moved"; echo "$makefile" > "$out/moved/Makefile"
git -C "$out/mask" show H1:s.c > "$out/moved/s.c"
new_repo "$out/moved"
git -C "$out/moved" checkout -q base
{ echo '/* moved down by a comment */'; echo; git -C "$out/moved" show base:s.c; } > "$out/moved/s.c"
git -C "$out/moved" commit -qam move; git -C "$out/moved" tag MOVE
sed -i 's/uint32_t r = 0;/uint32_t acc = 0;/; s/ r = (x/ acc = (x/; s/ r += m/ acc += m/; s/return r;/return acc;/' "$out/moved/s.c"
git -C "$out/moved" commit -qam rename; git -C "$out/moved" tag REN
sed -i 's/(x\&m) | (y\&~m)/( x \& m ) | ( y \& ~m )/' "$out/moved/s.c"
git -C "$out/moved" commit -qam fmt; git -C "$out/moved" tag FMT

mkdir "$out/kyber"
printf 'all: poly.o\n%%.o: %%.c\n\t$(CC) -Os -c $< -o $@\n' > "$out/kyber/Makefile"
cat > "$out/kyber/s.c" <<'C'
#include <stdint.h>
#define KYBER_N 256
#define KYBER_Q 3329
typedef struct { int16_t coeffs[KYBER_N]; } poly;

static void cmov_int16(int16_t *r, int16_t v, uint16_t b)
{
  __asm__("" : "+r"(b));
  b = -b;
  *r ^= b & ((*r) ^ v);
}

void poly_frommsg(poly *r, const uint8_t msg[32])
{
  unsigned int i,j;

  for(i=0;i<KYBER_N/8;i++) {
    for(j=0;j<8;j++) {
      r->coeffs[8*i+j] = 0;
      cmov_int16(r->coeffs+8*i+j, ((KYBER_Q+1)/2), (msg[i] >> j)&1);
    }
  }
}
C
mv "$out/kyber/s.c" "$out/kyber/poly.c"
new_repo "$out/kyber"
sed -i 's|  __asm__("" : "+r"(b));|  /* barrier removed */|' "$out/kyber/poly.c"
git -C "$out/kyber" commit -qam vuln; git -C "$out/kyber" tag VULN
git -C "$out/kyber" revert --no-edit HEAD > /dev/null; git -C "$out/kyber" tag FIX

check mask base H1 1; check mask base H2 0; check mask base H3 0
for t in TAB REN CODE R1 R2 R3; do check known base $t 0 1; done
for t in MOVE REN FMT; do check moved base $t 0 1; done
check kyber base VULN 1; check kyber VULN FIX 0

exit "$failed"
