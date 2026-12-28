#include "cu_abi.h"
#include <stdatomic.h>

// One cell per kernel parameter, laid out as the kernel's own 32-byte parameter area at c[0][0x140].
struct cells {
    CUdeviceptr q;
    float scale;
    CUdeviceptr x;
    CUdeviceptr out;
};
_Static_assert(offsetof(struct cells, q) == 0 && sizeof((struct cells){0}.q) == 8, "q");
_Static_assert(offsetof(struct cells, scale) == 8 && sizeof((struct cells){0}.scale) == 4, "scale");
_Static_assert(offsetof(struct cells, x) == 16 && sizeof((struct cells){0}.x) == 8, "x");
_Static_assert(offsetof(struct cells, out) == 24 && sizeof((struct cells){0}.out) == 8, "out");
_Static_assert(sizeof(struct cells) == 32, "parameter area");

// kernelParams is an array of host pointers, one per parameter. The driver takes each width from
// the image and copies the values before cuLaunchKernel returns, so these cells may live here.
int32_t k80_launch_pointwise(uint64_t function, uint32_t grid_x, uint32_t grid_y, uint32_t grid_z,
                             uint32_t block_x, uint32_t block_y, uint32_t block_z,
                             uint64_t q, float scale, uint64_t x, uint64_t out) {
    struct cells cells = {q, scale, x, out};
    void *params[] = {&cells.q, &cells.scale, &cells.x, &cells.out};
    return cuLaunchKernel((CUfunction)(uintptr_t)function, grid_x, grid_y, grid_z,
                          block_x, block_y, block_z, 0, NULL, params, NULL);
}

// The quarantine latch. It is here because Blood has no variable that outlives a layer, and one process
// has one. Nothing opens it again.
static _Atomic int32_t latched;

void k80_quarantine(void) { atomic_store(&latched, 1); }
int32_t k80_quarantined(void) { return atomic_load(&latched); }
