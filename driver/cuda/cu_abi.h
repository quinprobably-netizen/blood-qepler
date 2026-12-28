// The 14 Driver API entries this project imports, for 64-bit Linux and CUDA 11.4 (driver 470).
// abi.txt holds the same signatures as clang reads them from NVIDIA's own cuda.h.
//
// The _v2 names are part of the ABI. The library also exports cuMemAlloc, cuMemFree, cuMemcpyHtoD
// and cuMemcpyDtoH without a suffix. Those take 32-bit device addresses.
#ifndef K80_CU_ABI_H
#define K80_CU_ABI_H

#include <stddef.h>
#include <stdint.h>

typedef int32_t CUresult;
typedef int32_t CUdevice;
typedef uint64_t CUdeviceptr;
typedef struct CUctx_st *CUcontext;
typedef struct CUmod_st *CUmodule;
typedef struct CUfunc_st *CUfunction;
typedef struct CUstream_st *CUstream;

_Static_assert(sizeof(void *) == 8, "64-bit host pointers");
_Static_assert(sizeof(size_t) == 8, "64-bit sizes");
_Static_assert(sizeof(unsigned) == 4, "32-bit dimensions and flags");

CUresult cuInit(unsigned flags);
CUresult cuDeviceGet(CUdevice *device, int ordinal);
CUresult cuDeviceGetAttribute(int *value, int attribute, CUdevice device);
CUresult cuCtxCreate_v2(CUcontext *context, unsigned flags, CUdevice device);
CUresult cuCtxDestroy_v2(CUcontext context);
CUresult cuCtxSynchronize(void);
CUresult cuModuleLoadData(CUmodule *module, const void *image);
CUresult cuModuleUnload(CUmodule module);
CUresult cuModuleGetFunction(CUfunction *function, CUmodule module, const char *name);
CUresult cuMemAlloc_v2(CUdeviceptr *address, size_t bytes);
CUresult cuMemFree_v2(CUdeviceptr address);
CUresult cuMemcpyHtoD_v2(CUdeviceptr to, const void *from, size_t bytes);
CUresult cuMemcpyDtoH_v2(void *to, CUdeviceptr from, size_t bytes);
CUresult cuLaunchKernel(CUfunction function, unsigned grid_x, unsigned grid_y, unsigned grid_z,
                        unsigned block_x, unsigned block_y, unsigned block_z,
                        unsigned shared_bytes, CUstream stream, void **params, void **extra);

#endif
