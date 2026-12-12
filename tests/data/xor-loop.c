/* An ordinary loop over a public length; clang -O2 vectorizes it. */
#include <stddef.h>
#include <stdint.h>
void xor_into(uint8_t *d, const uint8_t *s, size_t len) {
	while (len -- > 0) {
		*d ++ ^= *s ++;
	}
}
