// A masked choice between two fields becomes a selected address. Repeated
// bodies let the MachineOutliner move the load away from the selection at
// -Oz, where it runs by default on AArch64 and RISC-V.
struct pair {
    unsigned a, b;
};

unsigned pick0(const struct pair *p, unsigned secret)
{
    unsigned m = -(secret & 1u);
    return (p->a & ~m) | (p->b & m);
}

unsigned pick1(const struct pair *p, unsigned secret)
{
    unsigned m = -(secret & 1u);
    return (p->a & ~m) | (p->b & m);
}

unsigned pick2(const struct pair *p, unsigned secret)
{
    unsigned m = -(secret & 1u);
    return (p->a & ~m) | (p->b & m);
}

unsigned pick3(const struct pair *p, unsigned secret)
{
    unsigned m = -(secret & 1u);
    return (p->a & ~m) | (p->b & m);
}

static const unsigned char table[4] = {1, 2, 3, 4};

unsigned index0(unsigned secret, unsigned i, unsigned j)
{
    unsigned m = -(secret & 1u);
    return table[((i & ~m) | (j & m)) & 3];
}

unsigned index1(unsigned secret, unsigned i, unsigned j)
{
    unsigned m = -(secret & 1u);
    return table[((i & ~m) | (j & m)) & 3];
}

unsigned index2(unsigned secret, unsigned i, unsigned j)
{
    unsigned m = -(secret & 1u);
    return table[((i & ~m) | (j & m)) & 3];
}

// The selected value is data. The loads use a public address.
unsigned value0(const unsigned *q, unsigned a, unsigned b, unsigned secret)
{
    unsigned m = -(secret & 1u);
    return ((a & ~m) | (b & m)) + q[1] + q[2];
}

unsigned value1(const unsigned *q, unsigned a, unsigned b, unsigned secret)
{
    unsigned m = -(secret & 1u);
    return ((a & ~m) | (b & m)) + q[1] + q[2];
}

unsigned value2(const unsigned *q, unsigned a, unsigned b, unsigned secret)
{
    unsigned m = -(secret & 1u);
    return ((a & ~m) | (b & m)) + q[1] + q[2];
}
