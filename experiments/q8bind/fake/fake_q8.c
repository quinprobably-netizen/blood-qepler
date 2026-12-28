// A recording stand-in for libcuda.so.1 with two dies, for the Q8 images. Never install it.
//
// No GPU is behind it and it proves nothing about one. It writes down every call. Of a loaded image it reads three
// things from the file itself: the parameters, block and registers it declares, the bound in its code, and the distance
// of each panel. With those it works out a launch when the context is synchronized, the latest moment a driver may. So a
// right result needs the right image, rows, addresses and block count. It does not run the code. A block that needs more
// registers than the die allows does not start, and nor does one of another size than the image was compiled for.
//
// Both dies give out the same addresses, and a freed context's address is used again. All state belongs to one thread.
// It exports the 14 names of driver/cuda/cu_abi.h, as the real stub does, and k80_fake_*.
//
// A program that can't call k80_fake_* takes its faults from the environment, spelled as in driver/fake/fake_cuda.c:
//   FAKE_CUDA_LOG        file to append every call to, and one line at the end
//   FAKE_CUDA_FAULT      "K MODE CODE;...": what goes wrong at call K, counted from 1. MODE is one of
//                          refuse  return CODE and do nothing
//                          late    do the work, then return CODE
//                          hollow  do nothing and report success. CODE is 0
//                          hang    never return, so that the program can be killed there. CODE is 0
//                          skip    leave out byte CODE of a copy and report success. Several of these add up
//                          short   copy only the first CODE bytes and report success
//   FAKE_CUDA_ATTRIBUTE  "WHICH VALUE;...": another value for an attribute
#define _GNU_SOURCE
#include "cu_abi.h"
#include <elf.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/uio.h>
#include <unistd.h>

enum { OK = 0, INVALID_VALUE = 1, OUT_OF_MEMORY = 2, NOT_INITIALIZED = 3, INVALID_DEVICE = 101, INVALID_IMAGE = 200,
       INVALID_CONTEXT = 201, INVALID_HANDLE = 400, NOT_FOUND = 500, ILLEGAL_ADDRESS = 700,
       OUT_OF_RESOURCES = 701 };
enum { DIES = 2, SLOTS = 8, PANELS = 8, FIRST_DEVICE = 100, AREA = 16 };
enum mode { REFUSE, LATE, HOLLOW, HANG, SKIP, SHORT, MODES };

// Every handle needs more than 32 bits.
#define CONTEXT UINT64_C(0xc0a7e87000000001)
#define MODULE UINT64_C(0x90d01e0000000000)
#define FUNCTION UINT64_C(0xf0c7104000000000)
#define FIRST_ADDRESS UINT64_C(0x00007005fffe0000)
#define STRIDE UINT64_C(0x0000000100040000)

// `places` and `widths` are the parameters' own, in the 16-byte block that the code reads at c[0][0x140].
struct image { char entry[64]; unsigned block[3], params, places[4], widths[4], area, panels, offsets[PANELS], bound, guarded, registers; };
struct context {
    int open, has_module, module_told, pending;
    unsigned allocations;
    uint64_t module, function, next_address;
    struct image image, job;
    struct { uint64_t base; size_t bytes; unsigned char *host; int told; unsigned nth; } slots[SLOTS];
    uint64_t part, out, threads;
};
struct fault { unsigned at; int mode, code; };
struct at { unsigned nth; uint64_t value; };

static _Thread_local struct {
    struct context contexts[DIES];
    struct context *current;
    int started, ready, log, attributes[128], attribute_set[128];
    struct at placed, stray;
    uint64_t skipped_lane;
    unsigned calls, launches, misuse, faults;
    uint64_t handles;
    struct fault plan[8], *faulting;
    char text[1 << 16];
    size_t used;
} s;

static void say(const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = vsnprintf(s.text + s.used, sizeof s.text - s.used, format, args);
    va_end(args);
    if (n < 0 || s.used + n + 1 >= sizeof s.text) abort();
    if (s.log > 0 && write(s.log, s.text + s.used, n) != n) _exit(99);
    s.used += n;
}

void k80_fake_fault(uint32_t at, int32_t mode, int32_t code) {
    if (s.faults == sizeof s.plan / sizeof *s.plan || mode < 0 || mode >= MODES) abort();
    s.plan[s.faults++] = (struct fault){at, mode, code};
}
/// Forgets every planned fault and nothing else.
void k80_fake_forgive(void) { s.faults = 0; }
void k80_fake_attribute(int32_t which, int32_t value) {
    if (which < 0 || which >= 128) abort();
    s.attributes[which] = value, s.attribute_set[which] = 1;
}

static void malformed(void) { dprintf(2, "fake libcuda: malformed FAKE_CUDA_FAULT or FAKE_CUDA_ATTRIBUTE\n"); _exit(98); }

// The environment counts only for the thread that calls first, and only once.
static void start(void) {
    static const char *names[MODES] = {"refuse", "late", "hollow", "hang", "skip", "short"};
    static int read_already;
    s.started = 1;
    if (__atomic_exchange_n(&read_already, 1, __ATOMIC_SEQ_CST)) return;
    const char *path = getenv("FAKE_CUDA_LOG"), *faults = getenv("FAKE_CUDA_FAULT"), *attributes = getenv("FAKE_CUDA_ATTRIBUTE");
    if (path) s.log = open(path, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0600);
    while (faults && *faults) {
        unsigned at; int code, used = 0, mode = 0; char name[8];
        if (sscanf(faults, "%u %7[a-z] %d%n", &at, name, &code, &used) != 3 || !at) malformed();
        while (mode < MODES && strcmp(name, names[mode])) ++mode;
        if (mode == MODES || ((mode == REFUSE || mode == LATE) && !code)) malformed();
        k80_fake_fault(at, mode, code);
        faults += used;
        if (*faults && *faults++ != ';') malformed();
    }
    while (attributes && *attributes) {
        int which, value, used = 0;
        if (sscanf(attributes, "%d %d%n", &which, &value, &used) != 2) malformed();
        k80_fake_attribute(which, value);
        attributes += used;
        if (*attributes && *attributes++ != ';') malformed();
    }
}

// Starts a call. True means it must do nothing.
static int begin(void) {
    ++s.calls;
    s.faulting = 0;
    for (unsigned i = 0; i < s.faults; ++i) if (s.plan[i].at == s.calls) s.faulting = &s.plan[i];
    while (s.faulting && s.faulting->mode == HANG) pause();
    return s.faulting && (s.faulting->mode == REFUSE || s.faulting->mode == HOLLOW);
}
static CUresult end(CUresult code) {
    if (s.faulting && s.faulting->mode < SKIP) code = s.faulting->mode == HOLLOW ? OK : s.faulting->code;
    say(" = %d\n", code);
    return code;
}
// Whether the caller hears of what this call made. If not, only the end of the context can return it.
static int told(void) { return !s.faulting; }
#define CALL(...) do { if (!s.started) start(); say(__VA_ARGS__); if (begin()) return end(OK); } while (0)
#define NEED(condition, code) do { if (!(condition)) return end(code); } while (0)
#define NEED_CONTEXT NEED(s.current && s.current->open, INVALID_CONTEXT)

static int die(const struct context *c) { return c ? (int)(c - s.contexts) : -1; }
static uint64_t handle(const struct context *c) { return CONTEXT + ((uint64_t)die(c) << 8); }

// --- For the tests only. None of these is a driver call.

int32_t k80_fake_driver(void) { return 1; }
void k80_fake_reset(void) {
    for (int d = 0; d < DIES; ++d) for (int i = 0; i < SLOTS; ++i) free(s.contexts[d].slots[i].host);
    memset(&s, 0, sizeof s);
    s.started = 1;
}
void k80_fake_place(uint32_t nth, uint64_t address) { s.placed = (struct at){nth, address}; }
void k80_fake_stray(uint32_t nth, uint64_t at) { s.stray = (struct at){nth, at}; }
void k80_fake_skip_lane(uint64_t lane) { s.skipped_lane = lane + 1; }
uint32_t k80_fake_calls(void) { return s.calls; }
uint32_t k80_fake_launches(void) { return s.launches; }
/// Releases under a running kernel, second releases and the like.
uint32_t k80_fake_misuse(void) { return s.misuse; }
uint32_t k80_fake_left(void) {
    uint32_t left = 0;
    for (int d = 0; d < DIES; ++d) {
        left += s.contexts[d].open + s.contexts[d].has_module;
        for (int i = 0; i < SLOTS; ++i) left += s.contexts[d].slots[i].host != 0;
    }
    return left;
}
/// A line of the test's own in the record.
void k80_fake_note(const unsigned char *text, size_t bytes) { say("%.*s\n", (int)bytes, (const char *)text); }
/// Copies the record and empties it.
uint64_t k80_fake_take(unsigned char *to, size_t room) {
    if (s.used > room) abort();
    size_t n = s.used;
    memcpy(to, s.text, n);
    s.used = 0;
    return n;
}

// The state of the thread that ends the program, which is the one a program without threads has.
__attribute__((destructor)) static void unloaded(void) {
    if (s.log > 0) dprintf(s.log, "exit calls=%u launches=%u misuse=%u left=%u\n", s.calls, s.launches, s.misuse, k80_fake_left());
}

// --- The driver

CUresult cuInit(unsigned flags) {
    CALL("cuInit flags=%u", flags);
    NEED(!flags, INVALID_VALUE);
    s.ready = 1;
    return end(OK);
}

CUresult cuDeviceGet(CUdevice *device, int ordinal) {
    CALL("cuDeviceGet ordinal=%d", ordinal);
    NEED(s.ready, NOT_INITIALIZED);
    NEED(device && ordinal >= 0 && ordinal < DIES, INVALID_DEVICE);
    *device = FIRST_DEVICE + ordinal;
    return end(OK);
}

CUresult cuDeviceGetAttribute(int *value, int attribute, CUdevice device) {
    CALL("cuDeviceGetAttribute attribute=%d device=%d", attribute, device);
    NEED(s.ready, NOT_INITIALIZED);
    NEED(device >= FIRST_DEVICE && device < FIRST_DEVICE + DIES, INVALID_DEVICE);
    NEED(value && attribute >= 0 && attribute < 128, INVALID_VALUE);
    static const struct { int which, value; } known[] = {
        {1, 1024}, {2, 1024}, {5, 2147483647}, {12, 65536}, {33, 0x83}, {34, 0}, {50, 0}, {75, 3}, {76, 7}};
    int found = s.attribute_set[attribute], result = s.attributes[attribute];
    for (unsigned i = 0; !found && i < sizeof known / sizeof *known; ++i)
        if (known[i].which == attribute) found = 1, result = known[i].value + (attribute == 33 ? device - FIRST_DEVICE : 0);
    NEED(found, INVALID_VALUE);
    *value = result;
    return end(OK);
}

CUresult cuCtxCreate_v2(CUcontext *context, unsigned flags, CUdevice device) {
    CALL("cuCtxCreate_v2 flags=%u device=%d", flags, device);
    NEED(s.ready, NOT_INITIALIZED);
    NEED(context && device >= FIRST_DEVICE && device < FIRST_DEVICE + DIES, INVALID_VALUE);
    struct context *c = &s.contexts[device - FIRST_DEVICE];
    NEED(!c->open, INVALID_VALUE);
    *c = (struct context){.open = 1, .next_address = FIRST_ADDRESS};
    s.current = c;
    *context = (CUcontext)(uintptr_t)handle(c);
    return end(OK);
}

CUresult cuCtxDestroy_v2(CUcontext context) {
    CALL("cuCtxDestroy_v2 context=%#lx", (uint64_t)(uintptr_t)context);
    for (int d = 0; d < DIES; ++d) {
        struct context *c = &s.contexts[d];
        if (!c->open || handle(c) != (uint64_t)(uintptr_t)context) continue;
        // What the caller never heard of can only go this way.
        s.misuse += c->pending || (c->has_module && c->module_told);
        c->open = c->has_module = c->pending = 0;
        for (int i = 0; i < SLOTS; ++i) {
            s.misuse += c->slots[i].host && c->slots[i].told;
            free(c->slots[i].host);
            c->slots[i].host = 0;
        }
        if (s.current == c) s.current = 0;
        return end(OK);
    }
    ++s.misuse;
    return end(INVALID_CONTEXT);
}

static uint32_t word(const unsigned char *at) { uint32_t w; memcpy(&w, at, 4); return w; }
static uint64_t wide(const unsigned char *at) { uint64_t w; memcpy(&w, at, 8); return w; }

// Reads the launch facts of an sm_37 image with one entry. The caller has checked that the tables lie inside it.
static int read_image(const unsigned char *b, struct image *image) {
    memset(image, 0, sizeof *image);
    const Elf64_Ehdr *header = (const void *)b;
    if (memcmp(b, ELFMAG, SELFMAG) || header->e_machine != EM_CUDA) return 0;
    const Elf64_Shdr *sections = (const void *)(b + header->e_shoff);
    const char *names = (const char *)b + sections[header->e_shstrndx].sh_offset;
    for (unsigned i = 0; i < header->e_shnum; ++i) {
        const char *name = names + sections[i].sh_name;
        const unsigned char *at = b + sections[i].sh_offset, *stop = at + sections[i].sh_size;
        if (!strncmp(name, ".text.", 6)) {
            snprintf(image->entry, sizeof image->entry, "%s", name + 6);
            image->registers = sections[i].sh_info >> 24;
            for (unsigned k = 0; at + 8 * k < stop; ++k) {
                uint64_t w = wide(at + 8 * k);
                if (k % 8 == 0) continue;  // Control words.
                if (w >> 52 == 0xc68 && image->panels < PANELS) image->offsets[image->panels++] = (w >> 23) & 0xffffff;
                if ((w & ~(UINT64_C(0x7ffff) << 23 | UINT64_C(0xff) << 10)) == UINT64_C(0xb3601c00001c001d)) image->bound = (w >> 23) & 0x7ffff;
                if (w == UINT64_C(0x180000000000003c)) image->guarded = 1;
            }
        } else if (!strncmp(name, ".nv.info.", 9)) {
            while (at + 4 <= stop) {
                uint32_t tag = word(at);  // Format, attribute, and a value or a length.
                unsigned bytes = (tag & 0xff) == 4 ? tag >> 16 : 0;
                if ((tag & 0xffff) == 0x1704 && bytes == 12) {
                    unsigned place = word(at + 8) & 0xffff;
                    if (place >= 4) return 0;
                    image->places[place] = word(at + 8) >> 16, image->widths[place] = word(at + 12) >> 18, ++image->params;
                }
                if ((tag & 0xffff) == 0x1004 && bytes == 12) for (int d = 0; d < 3; ++d) image->block[d] = word(at + 4 + 4 * d);
                if ((tag & 0xffff) == 0x1903) image->area = tag >> 16;
                at += 4 + bytes;
            }
        }
    }
    for (unsigned i = 0; i < image->params; ++i)
        if (image->widths[i] > 8 || image->places[i] + image->widths[i] > image->area) return 0;
    return image->entry[0] && (image->panels == 2 || image->panels == 8) && image->params && image->area == AREA && image->block[0];
}

CUresult cuModuleLoadData(CUmodule *module, const void *image) {
    CALL("cuModuleLoadData die=%d", die(s.current));
    NEED_CONTEXT;
    NEED(module && image && !s.current->has_module, INVALID_VALUE);
    NEED(read_image(image, &s.current->image), INVALID_IMAGE);
    s.current->has_module = 1;
    s.current->module_told = told();
    s.current->module = MODULE + ++s.handles;
    s.current->function = 0;
    *module = (CUmodule)(uintptr_t)s.current->module;
    return end(OK);
}

CUresult cuModuleUnload(CUmodule module) {
    CALL("cuModuleUnload die=%d module=%#lx", die(s.current), (uint64_t)(uintptr_t)module);
    NEED_CONTEXT;
    if (!s.current->has_module || s.current->module != (uint64_t)(uintptr_t)module) { ++s.misuse; return end(INVALID_HANDLE); }
    s.misuse += s.current->pending;
    s.current->has_module = 0;
    return end(OK);
}

CUresult cuModuleGetFunction(CUfunction *function, CUmodule module, const char *name) {
    CALL("cuModuleGetFunction die=%d module=%#lx name=%s", die(s.current), (uint64_t)(uintptr_t)module, name ? name : "(null)");
    NEED_CONTEXT;
    NEED(function && name && s.current->has_module && s.current->module == (uint64_t)(uintptr_t)module, INVALID_HANDLE);
    NEED(!strcmp(name, s.current->image.entry), NOT_FOUND);
    s.current->function = FUNCTION + ++s.handles;
    *function = (CUfunction)(uintptr_t)s.current->function;
    return end(OK);
}

CUresult cuMemAlloc_v2(CUdeviceptr *address, size_t bytes) {
    CALL("cuMemAlloc_v2 die=%d bytes=%zu", die(s.current), bytes);
    NEED_CONTEXT;
    int i = 0;
    while (i < SLOTS && s.current->slots[i].host) ++i;
    NEED(address && bytes && i < SLOTS && bytes <= 1 << 18, OUT_OF_MEMORY);
    unsigned char *host = malloc(bytes);
    if (!host) abort();
    memset(host, 0x5c, bytes);  // Fresh device memory is not zero. No guard, poison or NaN has this byte.
    s.current->slots[i].nth = ++s.current->allocations;
    s.current->slots[i].told = told() && s.placed.nth != s.current->allocations;
    *address = s.current->slots[i].base = s.placed.nth == s.current->allocations ? s.placed.value : s.current->next_address;
    s.current->slots[i].bytes = bytes;
    s.current->slots[i].host = host;
    s.current->next_address += STRIDE;
    return end(OK);
}

CUresult cuMemFree_v2(CUdeviceptr address) {
    CALL("cuMemFree_v2 die=%d at=%#lx", die(s.current), address);
    NEED_CONTEXT;
    for (int i = 0; i < SLOTS; ++i)
        if (s.current->slots[i].host && s.current->slots[i].base == address) {
            s.misuse += s.current->pending;
            free(s.current->slots[i].host);
            s.current->slots[i].host = 0;
            return end(OK);
        }
    ++s.misuse;
    return end(INVALID_VALUE);
}

// The host bytes behind a device range that lies wholly inside one allocation of the context.
static unsigned char *resolve(const struct context *c, uint64_t at, uint64_t bytes) {
    for (int i = 0; i < SLOTS; ++i)
        if (c->slots[i].host && at >= c->slots[i].base && at - c->slots[i].base <= c->slots[i].bytes &&
            bytes <= c->slots[i].bytes - (at - c->slots[i].base))
            return c->slots[i].host + (at - c->slots[i].base);
    return 0;
}

static int skips(size_t i) {
    if (!s.faulting || s.faulting->mode < SKIP) return 0;
    for (const struct fault *f = s.plan; f < s.plan + s.faults; ++f)
        if (f->at == s.calls && (f->mode == SHORT ? i >= (size_t)f->code : f->mode == SKIP && i == (size_t)f->code)) return 1;
    return 0;
}

CUresult cuMemcpyHtoD_v2(CUdeviceptr to, const void *from, size_t bytes) {
    CALL("cuMemcpyHtoD_v2 die=%d to=%#lx bytes=%zu", die(s.current), to, bytes);
    NEED_CONTEXT;
    unsigned char *host = resolve(s.current, to, bytes);
    NEED(host && from, INVALID_VALUE);
    s.misuse += s.current->pending;
    for (size_t i = 0; i < bytes; ++i) if (!skips(i)) host[i] = ((const unsigned char *)from)[i];
    return end(OK);
}

CUresult cuMemcpyDtoH_v2(void *to, CUdeviceptr from, size_t bytes) {
    CALL("cuMemcpyDtoH_v2 die=%d from=%#lx bytes=%zu", die(s.current), from, bytes);
    NEED_CONTEXT;
    unsigned char *host = resolve(s.current, from, bytes);
    NEED(host && to, INVALID_VALUE);
    s.misuse += s.current->pending;
    for (size_t i = 0; i < bytes; ++i) if (!skips(i)) ((unsigned char *)to)[i] = host[i];
    return end(OK);
}

static unsigned limit(int which, int otherwise) { return s.attribute_set[which] ? s.attributes[which] : otherwise; }

// What cuda_occupancy.h calls regsAssumedPerCTA: whole warps, a warp's registers in steps of 256, warps in fours.
static unsigned registers(unsigned threads, unsigned each) {
    unsigned warps = threads / 32 + (threads % 32 != 0), step = each * 32;
    while (step % 256) ++step;
    while (warps % 4) ++warps;
    return warps * step;
}

// Reads the program's own memory. False where a real driver would have crashed.
static int peek(void *to, const void *from, size_t bytes) {
    struct iovec here = {to, bytes}, there = {(void *)from, bytes};
    return process_vm_readv(getpid(), &here, 1, &there, 1, 0) == (ssize_t)bytes;
}

CUresult cuLaunchKernel(CUfunction function, unsigned grid_x, unsigned grid_y, unsigned grid_z,
                        unsigned block_x, unsigned block_y, unsigned block_z,
                        unsigned shared_bytes, CUstream stream, void **params, void **extra) {
    // The function says which parameters to read, as far as it is one of ours.
    struct context *owner = 0;
    for (int d = 0; d < DIES; ++d)
        if (s.contexts[d].has_module && s.contexts[d].function && s.contexts[d].function == (uint64_t)(uintptr_t)function) owner = &s.contexts[d];
    unsigned count = owner ? owner->image.params : 2;
    uint64_t cells[4] = {0}, values[4] = {0};
    const char *state = "separate";
    for (unsigned i = 0; i < count; ++i) {
        unsigned width = owner ? owner->image.widths[i] : 8;
        if (!params || width > 8 || !peek(&cells[i], params + i, 8) || !peek(&values[i], (void *)cells[i], width)) { state = "unreadable"; break; }
        if (cells[i] % width) state = "misaligned";
        for (unsigned j = 0; j < i; ++j) if (cells[i] < cells[j] + 8 && cells[j] < cells[i] + 8) state = "shared";
    }
    // As the driver does it: every value goes to its parameter's own place in the block, and the code reads from there.
    uint64_t area[AREA / 8] = {0};
    if (owner) for (unsigned i = 0; i < count; ++i) memcpy((char *)area + owner->image.places[i], &values[i], owner->image.widths[i]);
    // A function that isn't one of ours is written down as it came.
    char unknown[24];
    snprintf(unknown, sizeof unknown, "%#lx", (uint64_t)(uintptr_t)function);
    ++s.launches;
    CALL("cuLaunchKernel die=%d entry=%s grid=%u,%u,%u block=%u,%u,%u shared=%u stream=%#lx extra=%#lx cells=%u,%s part=%#lx out=%#lx",
         die(s.current), owner ? owner->image.entry : unknown, grid_x, grid_y, grid_z, block_x, block_y, block_z, shared_bytes,
         (uint64_t)(uintptr_t)stream, (uint64_t)(uintptr_t)extra, count, state, values[0], values[1]);
    NEED_CONTEXT;
    NEED(owner && owner == s.current, INVALID_HANDLE);
    // Stricter than a driver, which would take shared memory and more blocks in y and z.
    NEED(!strcmp(state, "separate") && !extra && !stream && !shared_bytes && grid_x && grid_y == 1 && grid_z == 1, INVALID_VALUE);
    NEED(grid_x <= limit(5, 2147483647), INVALID_VALUE);
    NEED(block_x == owner->image.block[0] && block_y == owner->image.block[1] && block_z == owner->image.block[2], INVALID_VALUE);
    NEED(registers(block_x * block_y * block_z, owner->image.registers) <= limit(12, 65536), OUT_OF_RESOURCES);
    s.misuse += owner->pending;
    owner->pending = 1;
    owner->job = owner->image;
    owner->part = area[0], owner->out = area[1];
    owner->threads = (uint64_t)grid_x * block_x;
    return end(OK);
}

static CUresult work(struct context *c) {
    if (!c->pending) return OK;
    c->pending = 0;
    for (uint64_t i = 0; i < c->threads; ++i) {
        if (c->job.guarded && i >= c->job.bound) continue;
        float sum[4], panel[4];
        for (unsigned k = 0; k < c->job.panels; ++k) {
            const unsigned char *from = resolve(c, c->part + 16 * i + c->job.offsets[k], 16);
            if (!from) return ILLEGAL_ADDRESS;
            memcpy(k ? panel : sum, from, 16);
            if (k) for (int lane = 0; lane < 4; ++lane) sum[lane] += panel[lane];
        }
        unsigned char *to = resolve(c, c->out + 16 * i, 16);
        if (!to) return ILLEGAL_ADDRESS;
        for (unsigned lane = 0; lane < 4; ++lane) if (s.skipped_lane != 4 * i + lane + 1) memcpy(to + 4 * lane, sum + lane, 4);
    }
    for (int i = 0; i < SLOTS; ++i)
        if (c->slots[i].host && s.stray.nth && c->slots[i].nth == s.stray.nth) c->slots[i].host[s.stray.value] ^= 1;
    return OK;
}

CUresult cuCtxSynchronize(void) {
    CALL("cuCtxSynchronize die=%d", die(s.current));
    NEED_CONTEXT;
    return end(work(s.current));
}
