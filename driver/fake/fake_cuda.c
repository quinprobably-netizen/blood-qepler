// A stand-in libcuda.so.1 for tests. Never install it.
//
// It has no GPU behind it and proves nothing about one. It checks every argument, keeps "device"
// memory in host buffers under made-up 64-bit addresses, and works out a launch only when
// cuCtxSynchronize is called, the latest moment a real driver may. It writes one line per call.
//
//   FAKE_CUDA_LOG    file to append the calls to
//   FAKE_CUDA_FAULT  "K MODE CODE": what goes wrong at call number K, counted from 1. Up to 32 of
//                    these with ; between them, for different calls. Anything else ends the program
//                    with status 98 before its first call.
//                      refuse  return CODE and do nothing
//                      late    do the work, then return CODE
//                      hollow  do nothing and report success. CODE is 0
//                      hang    never return, so that the program can be killed there. CODE is 0
//   FAKE_CUDA_OP     signed-mul, signed-add, unsigned-mul or unsigned-add, for an entry whose name
//                    is not one of the four frozen ones
#define _GNU_SOURCE
#include "../cuda/cu_abi.h"
#include <elf.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

// Keep the same kernel thread identity on glibc before gettid was exported.
static pid_t owner_thread(void) { return (pid_t)syscall(SYS_gettid); }

enum { OK = 0, INVALID_VALUE = 1, OUT_OF_MEMORY = 2, NOT_INITIALIZED = 3, INVALID_DEVICE = 101,
       INVALID_IMAGE = 200, INVALID_CONTEXT = 201, INVALID_HANDLE = 400, NOT_FOUND = 500,
       ILLEGAL_ADDRESS = 700 };

// Every bit pattern would break if a caller kept only 32 bits.
#define CONTEXT UINT64_C(0xc0a7e87000000001)
#define MODULE UINT64_C(0x90d01e0000000002)
#define FUNCTION UINT64_C(0xf0c7104000000003)
#define FIRST_ADDRESS UINT64_C(0x0000700500000100)
#define STRIDE UINT64_C(0x0000000100010000)
#define SLOTS 8

// A device handle is not its ordinal, so a caller that mixes them up is refused. The log shows the
// ordinal behind a good handle, and ? with the number for any other.
#define FIRST_DEVICE 100

enum mode { REFUSE, LATE, HOLLOW, HANG, MODES };
static struct fault { int at, code; enum mode mode; } faults[32], *faulting;
static int log_fd = -1, calls, planned;
static int ready, selected, context_owner, has_module, has_function, pending, op;
static struct { uint64_t base; size_t bytes; unsigned char *host; } slots[SLOTS];
static uint64_t next_address = FIRST_ADDRESS;
static struct { uint64_t q, x, out; float scale; unsigned n; } job;

static void say(const char *format, ...) {
    char line[512];
    va_list args;
    va_start(args, format);
    int n = vsnprintf(line, sizeof line - 1, format, args);
    va_end(args);
    if (n > (int)sizeof line - 2) n = sizeof line - 2;
    line[n++] = '\n';
    if (log_fd >= 0 && write(log_fd, line, n) != n) _exit(99);
}

static void malformed(void) {
    dprintf(2, "fake libcuda: malformed FAKE_CUDA_FAULT\n");
    _exit(98);
}

// Reads a number of at most nine digits without a leading zero, and moves past it.
static int number(const char **text) {
    const char *at = *text;
    int value = 0;
    while (*at >= '0' && *at <= '9') {
        if (at - *text == 9 || (at > *text && !value)) malformed();
        value = 10 * value + (*at++ - '0');
    }
    if (at == *text) malformed();
    *text = at;
    return value;
}

static void plan_faults(const char *text) {
    static const char *modes[MODES] = {"refuse ", "late ", "hollow ", "hang "};
    for (;;) {
        if (planned == sizeof faults / sizeof *faults) malformed();
        struct fault *next = &faults[planned];
        next->at = number(&text);
        for (int i = 0; i < planned; ++i) if (faults[i].at == next->at) malformed();
        if (!next->at || *text++ != ' ') malformed();
        int mode = 0;
        while (mode < MODES && strncmp(text, modes[mode], strlen(modes[mode]))) ++mode;
        if (mode == MODES) malformed();
        text += strlen(modes[mode]);
        next->mode = mode;
        // No CUresult is negative. A test may still ask for one, to see what the caller makes of it.
        int sign = *text == '-' ? -1 : 1;
        text += sign < 0;
        next->code = sign * number(&text);
        if ((mode == REFUSE || mode == LATE) ? !next->code : next->code || sign < 0) malformed();
        ++planned;
        if (!*text) return;
        if (*text++ != ';') malformed();
    }
}

__attribute__((constructor)) static void loaded(void) {
    const char *path = getenv("FAKE_CUDA_LOG"), *plan = getenv("FAKE_CUDA_FAULT");
    if (path) log_fd = open(path, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0600);
    if (plan) plan_faults(plan);
    say("loaded");
}

__attribute__((destructor)) static void unloaded(void) {
    int memory = 0;
    for (int i = 0; i < SLOTS; ++i) memory += slots[i].host != 0;
    say("exit calls=%d context=%d module=%d memory=%d", calls, context_owner != 0, has_module, memory);
}

int32_t k80_fake_driver(void) { return 1; }

// Starts a call. True means the call must do nothing.
static int begin(void) {
    ++calls;
    faulting = 0;
    for (int i = 0; i < planned; ++i) if (faults[i].at == calls) faulting = &faults[i];
    while (faulting && faulting->mode == HANG) pause();
    return faulting && faulting->mode != LATE;
}
static CUresult end(CUresult code) {
    if (faulting) code = faulting->code;
    say("  = %d", code);
    return code;
}
#define CALL(...) do { say(__VA_ARGS__); if (begin()) return end(OK); } while (0)
#define NEED(condition, code) do { if (!(condition)) return end(code); } while (0)
#define NEED_CONTEXT do { NEED(ready, NOT_INITIALIZED); \
                          NEED(context_owner == owner_thread(), INVALID_CONTEXT); } while (0)

// The host bytes behind a device range that lies wholly inside one allocation.
static unsigned char *resolve(uint64_t address, uint64_t bytes) {
    for (int i = 0; i < SLOTS; ++i)
        if (slots[i].host && address >= slots[i].base && address - slots[i].base <= slots[i].bytes &&
            bytes <= slots[i].bytes - (address - slots[i].base))
            return slots[i].host + (address - slots[i].base);
    return 0;
}

static int known(CUdevice device) { return selected && device == selected; }
static const char *shown(CUdevice device) {
    static char text[16];
    if (known(device)) snprintf(text, sizeof text, "%d", device - FIRST_DEVICE);
    else snprintf(text, sizeof text, "?%d", device);
    return text;
}

CUresult cuInit(unsigned flags) {
    CALL("cuInit flags=%#x", flags);
    NEED(flags == 0, INVALID_VALUE);
    ready = 1;
    return end(OK);
}

CUresult cuDeviceGet(CUdevice *device, int ordinal) {
    CALL("cuDeviceGet ordinal=%d", ordinal);
    NEED(ready, NOT_INITIALIZED);
    NEED(device, INVALID_VALUE);
    NEED(ordinal == 0 || ordinal == 1, INVALID_DEVICE);  // The K80's two dies.
    *device = selected = FIRST_DEVICE + ordinal;
    return end(OK);
}

CUresult cuDeviceGetAttribute(int *value, int attribute, CUdevice device) {
    CALL("cuDeviceGetAttribute attribute=%d device=%s", attribute, shown(device));
    NEED(ready, NOT_INITIALIZED);
    NEED(known(device), INVALID_DEVICE);
    NEED(value && (attribute == 1 || attribute == 2 || attribute == 75 || attribute == 76), INVALID_VALUE);
    *value = attribute == 75 ? 3 : attribute == 76 ? 7 : 1024;
    return end(OK);
}

CUresult cuCtxCreate_v2(CUcontext *context, unsigned flags, CUdevice device) {
    CALL("cuCtxCreate_v2 flags=%#x device=%s", flags, shown(device));
    NEED(ready, NOT_INITIALIZED);
    NEED(known(device), INVALID_DEVICE);
    NEED(context && !(flags & ~7u) && !context_owner, INVALID_VALUE);
    context_owner = owner_thread();
    *context = (CUcontext)CONTEXT;
    return end(OK);
}

CUresult cuCtxDestroy_v2(CUcontext context) {
    CALL("cuCtxDestroy_v2 context=%#lx", (uint64_t)context);
    NEED_CONTEXT;
    NEED((uint64_t)context == CONTEXT, INVALID_CONTEXT);
    context_owner = pending = 0;  // A launch does not outlive its context.
    return end(OK);
}

CUresult cuCtxSynchronize(void) {
    CALL("cuCtxSynchronize");
    NEED_CONTEXT;
    if (pending) {
        pending = 0;
        const unsigned char *q = resolve(job.q, job.n), *x = resolve(job.x, 4 * (uint64_t)job.n);
        unsigned char *out = resolve(job.out, 4 * (uint64_t)job.n);
        NEED(q && x && out, ILLEGAL_ADDRESS);
        for (unsigned i = 0; i < job.n; ++i) {
            float value, scaled = (float)(op & 2 ? (int)q[i] : (int)(signed char)q[i]) * job.scale;
            memcpy(&value, x + 4 * i, 4);
            value = op & 1 ? scaled + value : scaled * value;
            memcpy(out + 4 * i, &value, 4);
        }
    }
    return end(OK);
}

// Entry names are read from the ".text.NAME" sections while the image is in hand, because the caller
// may free it after the load. The code in it is never run.
static char entries[8][128];

static int read_entries(const unsigned char *image) {
    const Elf64_Ehdr *header = (const void *)image;
    if (memcmp(header->e_ident, ELFMAG, SELFMAG) || header->e_machine != EM_CUDA) return 0;
    if (header->e_shentsize != sizeof(Elf64_Shdr) || header->e_shstrndx >= header->e_shnum) return 0;
    const Elf64_Shdr *sections = (const void *)(image + header->e_shoff);
    const char *names = (const char *)image + sections[header->e_shstrndx].sh_offset;
    int count = 0;
    memset(entries, 0, sizeof entries);
    for (unsigned i = 0; i < header->e_shnum && count < 8; ++i) {
        const char *name = names + sections[i].sh_name;
        if (!strncmp(name, ".text.", 6)) snprintf(entries[count++], sizeof *entries, "%s", name + 6);
    }
    return count;
}

CUresult cuModuleLoadData(CUmodule *module, const void *image) {
    CALL("cuModuleLoadData image=%s", image ? "set" : "null");
    NEED_CONTEXT;
    NEED(module && image && !has_module, INVALID_VALUE);
    NEED(read_entries(image), INVALID_IMAGE);
    has_module = 1;
    *module = (CUmodule)MODULE;
    return end(OK);
}

CUresult cuModuleUnload(CUmodule module) {
    CALL("cuModuleUnload module=%#lx", (uint64_t)module);
    NEED_CONTEXT;
    NEED(has_module && (uint64_t)module == MODULE, INVALID_HANDLE);
    has_module = has_function = 0;
    return end(OK);
}

CUresult cuModuleGetFunction(CUfunction *function, CUmodule module, const char *name) {
    CALL("cuModuleGetFunction module=%#lx name=%s", (uint64_t)module, name ? name : "(null)");
    NEED_CONTEXT;
    NEED(function && name, INVALID_VALUE);
    NEED(has_module && (uint64_t)module == MODULE, INVALID_HANDLE);
    int found = 0;
    for (int i = 0; i < 8; ++i) found |= *name && !strcmp(entries[i], name);
    NEED(found, NOT_FOUND);
    static const char *frozen[] = {"dequant", "offset", "unsigned_weight", "unsigned_offset"};
    static const char *ops[] = {"signed-mul", "signed-add", "unsigned-mul", "unsigned-add"};
    const char *chosen = getenv("FAKE_CUDA_OP");
    op = -1;
    for (int i = 0; i < 4; ++i)
        if (chosen ? !strcmp(chosen, ops[i]) : !strcmp(name, frozen[i])) op = i;
    NEED(op >= 0, NOT_FOUND);
    has_function = 1;
    *function = (CUfunction)FUNCTION;
    return end(OK);
}

CUresult cuMemAlloc_v2(CUdeviceptr *address, size_t bytes) {
    CALL("cuMemAlloc_v2 bytes=%zu", bytes);
    NEED_CONTEXT;
    NEED(address && bytes, INVALID_VALUE);
    int i = 0;
    while (i < SLOTS && slots[i].host) ++i;
    NEED(i < SLOTS && bytes <= 1 << 20, OUT_OF_MEMORY);
    slots[i].host = malloc(bytes);
    if (!slots[i].host) _exit(97);
    memset(slots[i].host, 0xa5, bytes);  // Fresh device memory is not zero.
    slots[i].base = next_address;
    slots[i].bytes = bytes;
    next_address += STRIDE;
    *address = slots[i].base;
    say("  at %#lx", slots[i].base);
    return end(OK);
}

CUresult cuMemFree_v2(CUdeviceptr address) {
    CALL("cuMemFree_v2 at=%#lx", address);
    NEED_CONTEXT;
    int i = 0;
    while (i < SLOTS && !(slots[i].host && slots[i].base == address)) ++i;
    NEED(i < SLOTS, INVALID_VALUE);
    free(slots[i].host);
    slots[i].host = 0;
    return end(OK);
}

CUresult cuMemcpyHtoD_v2(CUdeviceptr to, const void *from, size_t bytes) {
    CALL("cuMemcpyHtoD_v2 to=%#lx bytes=%zu", to, bytes);
    NEED_CONTEXT;
    unsigned char *host = resolve(to, bytes);
    NEED(host && from, INVALID_VALUE);
    memcpy(host, from, bytes);
    return end(OK);
}

// A real driver would first wait for the kernel here. Leaving the poison in place exposes a caller
// that forgot to.
CUresult cuMemcpyDtoH_v2(void *to, CUdeviceptr from, size_t bytes) {
    CALL("cuMemcpyDtoH_v2 from=%#lx bytes=%zu", from, bytes);
    NEED_CONTEXT;
    const unsigned char *host = resolve(from, bytes);
    NEED(host && to, INVALID_VALUE);
    memcpy(to, host, bytes);
    return end(OK);
}

CUresult cuLaunchKernel(CUfunction function, unsigned grid_x, unsigned grid_y, unsigned grid_z,
                        unsigned block_x, unsigned block_y, unsigned block_z,
                        unsigned shared_bytes, CUstream stream, void **params, void **extra) {
    uint32_t scale = 0;
    memset(&job, 0, sizeof job);
    if (params && params[0] && params[1] && params[2] && params[3]) {
        memcpy(&job.q, params[0], 8);
        memcpy(&job.scale, params[1], 4);
        memcpy(&scale, params[1], 4);
        memcpy(&job.x, params[2], 8);
        memcpy(&job.out, params[3], 8);
    }
    job.n = block_x;
    CALL("cuLaunchKernel function=%#lx grid=%u,%u,%u block=%u,%u,%u shared=%u stream=%#lx extra=%#lx "
         "q=%#lx scale=%#x x=%#lx out=%#lx", (uint64_t)function, grid_x, grid_y, grid_z, block_x,
         block_y, block_z, shared_bytes, (uint64_t)stream, (uint64_t)extra, job.q, scale, job.x, job.out);
    NEED_CONTEXT;
    NEED(has_function && (uint64_t)function == FUNCTION, INVALID_HANDLE);
    NEED(params && params[0] && params[1] && params[2] && params[3], INVALID_VALUE);
    NEED(grid_x == 1 && grid_y == 1 && grid_z == 1 && block_x && block_x <= 1024 && block_y == 1 &&
         block_z == 1 && !shared_bytes && !stream && !extra && !pending, INVALID_VALUE);
    pending = 1;
    return end(OK);
}

// The first versions of these calls, which the real library exports too, with 32-bit addresses.
#define OLD(name) int name(void) { say("old " #name); return 999; }
OLD(cuCtxCreate)
OLD(cuCtxDestroy)
OLD(cuMemAlloc)
OLD(cuMemFree)
OLD(cuMemcpyHtoD)
OLD(cuMemcpyDtoH)
