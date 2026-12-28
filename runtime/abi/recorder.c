// Test double only. No GPU, pointers to device memory never dereferenced.
#include <stdint.h>
#include <string.h>

int record_launch(void *fn, unsigned gx, unsigned gy, unsigned gz,
                  unsigned bx, unsigned by, unsigned bz, unsigned shared,
                  void *stream, void **params, void **extra) {
    if (!fn || gx != 1 || gy != 1 || gz != 1 || bx != 33 || by != 1 ||
        bz != 1 || shared || stream || !params || extra) return 1;
    for (unsigned i = 0; i < 4; ++i)
        if (!params[i]) return 1;
    uint64_t q, x, out;
    uint32_t scale;
    memcpy(&q, params[0], sizeof q);
    memcpy(&scale, params[1], sizeof scale);
    memcpy(&x, params[2], sizeof x);
    memcpy(&out, params[3], sizeof out);
    if (scale != UINT32_C(0xbe000000)) return 2;
    if (q != UINT64_C(0x100000018) || x != UINT64_C(0x200000080) ||
        out != UINT64_C(0x300000084)) return 3;
    return 0;
}
