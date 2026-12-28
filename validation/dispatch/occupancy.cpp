// Host-only oracle for a pinned version of cuda_occupancy.h. Device
// properties are explicit test inputs. Never call the CUDA runtime.
#include <cuda_occupancy.h>
#include <cstdio>
#include <cstdlib>

static void checked(cudaOccError status) {
    if (status != CUDA_OCC_SUCCESS) {
        std::fprintf(stderr, "occupancy calculation failed: %d\n", int(status));
        std::exit(2);
    }
}

int main() {
    cudaOccDeviceProp properties{};
    properties.computeMajor = 3;
    properties.computeMinor = 7;
    properties.warpSize = 32;
    properties.regsPerBlock = 65536;
    properties.maxThreadsPerBlock = 1024;
    cudaOccFuncAttributes attrs{};
    attrs.maxThreadsPerBlock = 1024;
    int granularity = 0, partitions = 0, perThread = 0;
    checked(cudaOccRegAllocationGranularity(&granularity, &properties));
    checked(cudaOccSubPartitionsPerMultiprocessor(&partitions, &properties));
    checked(cudaOccRegAllocationMaxPerThread(&perThread, &properties));
    std::fprintf(stderr, "sm_37 parameters: granularity=%d partitions=%d occupancy_thread_limit=%d\n",
                 granularity, partitions, perThread);
    if (granularity != 256 || partitions != 4) return 3;
    for (int threads = 1; threads <= 1024; ++threads) {
        for (int regs = 4; regs <= 255; ++regs) {
            attrs.numRegs = regs;
            int limit[2]{}, assigned[2]{};
            for (int sample = 0; sample < 2; ++sample) {
                properties.regsPerMultiprocessor = 65536 << sample;
                auto cache = PARTITIONED_GC_OFF;
                cudaOccResult result{};
                checked(cudaOccMaxBlocksPerSMRegsLimit(&limit[sample], &cache, &result,
                                                       &properties, &attrs, threads));
                assigned[sample] = result.allocatedRegistersPerBlock;
            }
            if (std::printf("%d\t%d\t%d\t%d\t%d\t%d\n", threads, regs, assigned[0], limit[0], assigned[1], limit[1]) < 0)
                return 4;
        }
    }
    return std::fflush(stdout) == 0 ? 0 : 5;
}
