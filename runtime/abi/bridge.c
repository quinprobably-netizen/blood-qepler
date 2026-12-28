#include <stdint.h>

int record_launch(void *, unsigned, unsigned, unsigned, unsigned, unsigned,
                  unsigned, unsigned, void *, void **, void **);

int32_t submit_pointwise(uint32_t n, uint64_t q, float scale, uint64_t x, uint64_t out) {
    static char fake_function;
    void *params[] = {&q, &scale, &x, &out};
    return record_launch(&fake_function, 1, 1, 1, n, 1, 1, 0, 0, params, 0);
}
