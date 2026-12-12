/* A branch-free selection on a secret merged into a public `if`.
 * With the barrier the selection stays a mask; without it clang -O2 speculates it into the `if`,
 * and the cmov converter turns it into a branch on `bit` that carries the `if`'s location. */
#include <stdint.h>
#include <stdbool.h>
static int nz(uint32_t x) { return (x|-x)>>31; }
static uint32_t mk(uint32_t bit) { return -(uint32_t) nz(bit); }
uint32_t sel(uint32_t x, uint32_t y, bool bit, int pub) {
  uint32_t m = mk(bit); uint32_t r = 0;
#ifdef BARRIER
  __asm__("" : "+r"(m));
#endif
  if (pub > 0) r = (x&m) | (y&~m);
  return r;
}
