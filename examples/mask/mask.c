void unpack(unsigned short out[256], const unsigned char in[32])
{
    for (unsigned i = 0; i < 32; ++i) {
        for (unsigned j = 0; j < 8; ++j) {
            unsigned mask = -((in[i] >> j) & 1u);
            out[8 * i + j] = mask & 1665u;
        }
    }
}
