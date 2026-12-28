// The one C function a process with a driver links to launch the exchange kernel.
#include <stddef.h>
#include <stdint.h>

// The same types and declaration as in driver/cuda/cu_abi.h, so a file may include both.
typedef struct CUfunc_st *CUfunction;
typedef struct CUstream_st *CUstream;
int32_t cuLaunchKernel(CUfunction function, unsigned grid_x, unsigned grid_y, unsigned grid_z,
                       unsigned block_x, unsigned block_y, unsigned block_z,
                       unsigned shared_bytes, CUstream stream, void **params, void **extra);

// One cell per kernel parameter, laid out as the kernel's own 16-byte parameter area at c[0][0x140].
struct cells {
    uint64_t input;
    uint64_t output;
};
_Static_assert(offsetof(struct cells, input) == 0, "input");
_Static_assert(offsetof(struct cells, output) == 8, "output");
_Static_assert(sizeof(struct cells) == 16, "parameter area");
_Static_assert(sizeof(void *) == 8 && sizeof(unsigned) == 4, "64-bit Linux");

// kernelParams is an array of host pointers, one per parameter. The driver takes each width from the
// image and copies the values before cuLaunchKernel returns, so these cells may live here.
// shared_bytes is dynamic shared memory, on top of what the image reserves.
// Nothing is checked here. The arguments are the fields of a Call, and only Session.plan makes one.
int32_t k80_launch_swap(uint64_t function, uint32_t grid_x, uint32_t grid_y, uint32_t grid_z,
                        uint32_t block_x, uint32_t block_y, uint32_t block_z,
                        uint32_t shared_bytes, uint64_t input, uint64_t output) {
    struct cells cells = {input, output};
    void *params[] = {&cells.input, &cells.output};
    return cuLaunchKernel((CUfunction)(uintptr_t)function, grid_x, grid_y, grid_z,
                          block_x, block_y, block_z, shared_bytes, NULL, params, NULL);
}
