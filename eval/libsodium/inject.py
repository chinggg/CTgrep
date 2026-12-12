#!/usr/bin/env python3
"""Make a libsodium commit that a constant-time reviewer would want flagged.

Rewrites ge25519_cmov8 (the secret-indexed table lookup of ed25519 scalar
multiplication) from eight explicit cmovs into a loop over a mask computed from
the secret digit. Clang turns the masked select into a branch on that digit.

usage: inject.py REPO   (commits on top of the checked-out HEAD, prints the new SHA)
"""
import subprocess
import sys
from pathlib import Path

repo = Path(sys.argv[1])
path = repo / 'src/libsodium/crypto_core/ed25519/ref10/ed25519_ref10.c'
s = path.read_text()
start = s.index('ge25519_cmov8(ge25519_precomp *t, const ge25519_precomp precomp[8], const signed char b)\n{')
end = s.index('\n}\n', start) + 3
s = s[:start] + '''ge25519_cmov8(ge25519_precomp *t, const ge25519_precomp precomp[8], const signed char b)
{
    ge25519_precomp     minust;
    const unsigned char bnegative = negative(b);
    const unsigned char babs      = b - (((-bnegative) & b) * ((signed char) 1 << 1));
    uint64_t           *tw = (uint64_t *) (void *) t;
    size_t              u, v;

    ge25519_precomp_0(t);
    for (u = 0; u < 8; u++) {
        const uint32_t q    = (uint32_t) babs ^ (uint32_t) (u + 1);
        const uint64_t mask = -(uint64_t) (((q | -q) >> 31) ^ 1);
        const uint64_t *pw  = (const uint64_t *) (const void *) &precomp[u];

        for (v = 0; v < sizeof *t / sizeof *tw; v++) {
            tw[v] = (tw[v] & ~mask) | (pw[v] & mask);
        }
    }
    fe25519_copy(minust.yplusx, t->yminusx);
    fe25519_copy(minust.yminusx, t->yplusx);
    fe25519_neg(minust.xy2d, t->xy2d);
    ge25519_cmov(t, &minust, bnegative);
}
''' + s[end:]
path.write_text(s)
git = ['git', '-C', str(repo), '-c', 'user.email=eval@ctgrep', '-c', 'user.name=eval']
subprocess.run(git + ['commit', '-qam', 'ed25519: select precomputed points in a loop'], check=True)
print(subprocess.run(git + ['rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip())
