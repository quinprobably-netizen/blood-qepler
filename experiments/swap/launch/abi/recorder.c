// Test double only. It stands in for the driver's entry and keeps what it was given, by value, as the
// driver would. Device addresses are never followed.
#include <stdint.h>
#include <string.h>

typedef struct CUfunc_st *CUfunction;
typedef struct CUstream_st *CUstream;

enum { FIELDS = 14, INVALID_VALUE = 1 };
static uint64_t seen[FIELDS];
static int32_t answer;

int32_t cuLaunchKernel(CUfunction function, unsigned grid_x, unsigned grid_y, unsigned grid_z,
                       unsigned block_x, unsigned block_y, unsigned block_z,
                       unsigned shared_bytes, CUstream stream, void **params, void **extra) {
    uint64_t now[FIELDS] = {(uintptr_t)function, grid_x, grid_y, grid_z, block_x, block_y, block_z,
                            shared_bytes, (uintptr_t)stream, (uintptr_t)extra, 0, 0, 0, seen[13] + 1};
    // This kernel has two parameters, and each needs a host address.
    int given = params && params[0] && params[1];
    if (given) {
        memcpy(&now[10], params[0], 8);
        memcpy(&now[11], params[1], 8);
        // The second cell follows the first, as in the kernel's parameter area.
        now[12] = (uint64_t)((uintptr_t)params[1] - (uintptr_t)params[0]);
    }
    memcpy(seen, now, sizeof seen);
    return given ? answer : INVALID_VALUE;
}

uint64_t recorded(uint32_t i) { return i < FIELDS ? seen[i] : ~UINT64_C(0); }
void answer_with(int32_t code) { answer = code; }
