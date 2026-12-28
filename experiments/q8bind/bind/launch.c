#include <stddef.h>
#include <stdint.h>

// As in driver/cuda/cu_abi.h, which a package may not include from outside. steps.sh has clang compare the two.
typedef int32_t CUresult;
typedef uint64_t CUdeviceptr;
typedef struct CUfunc_st *CUfunction;
typedef struct CUstream_st *CUstream;
CUresult cuLaunchKernel(CUfunction function, unsigned grid_x, unsigned grid_y, unsigned grid_z,
                        unsigned block_x, unsigned block_y, unsigned block_z,
                        unsigned shared_bytes, CUstream stream, void **params, void **extra);

_Static_assert(sizeof(void *) == 8 && sizeof(unsigned) == 4, "64-bit host pointers and 32-bit dimensions");
// geometry.blood checks the same two widths against the image.
_Static_assert(sizeof(CUdeviceptr) == 8, "each parameter is an 8-byte address");

// The two parameters of every q8_* image: the panels at c[0][0x140], the result at c[0][0x148]. Each gets a
// cell of its own, and `params` holds the cells' host addresses. The driver copies the values before
// cuLaunchKernel returns, so they may live here. No shared memory, the default stream and no `extra`.
int32_t k80_launch_q8(uint64_t function, uint32_t grid_x, uint32_t grid_y, uint32_t grid_z,
                      uint32_t block_x, uint32_t block_y, uint32_t block_z, uint64_t part, uint64_t out) {
    CUdeviceptr part_cell = part, out_cell = out;
    void *params[] = {&part_cell, &out_cell};
    return cuLaunchKernel((CUfunction)(uintptr_t)function, grid_x, grid_y, grid_z,
                          block_x, block_y, block_z, 0, NULL, params, NULL);
}
