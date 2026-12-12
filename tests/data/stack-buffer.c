/* A local buffer: with -fstack-protector-all the function ends in a canary check. */
#include <string.h>
int fill(char *out, int c) {
	char buf[64];
	memset(buf, c, sizeof buf);
	memcpy(out, buf, sizeof buf);
	return buf[5];
}
