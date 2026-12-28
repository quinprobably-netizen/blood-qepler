/* Run Mesa's own descriptor and launch code on plain numbers and print the words.
 *
 * Nothing from Mesa is stored here. run.sh cuts the named line ranges out of the hash-checked tree
 * into *.inc files in a disposable directory, and the headers are included where they lie.
 * The types below hold only the members those lines read.
 *
 * One request per input line, numbers in hex:
 *   mesa OFFSET GX GY GZ BX BY BZ REGISTERS SHARED LOCAL BARRIERS UNIFORM   Mesa's function, 64 words
 *   named OFFSET LANES REGISTERS BANK BYTES                                 our choice of fields through Mesa's macros
 *   bank SLOT ADDRESS BYTES                                                 one constant buffer by Mesa's setter, else zero
 *   launch ADDRESS                                                          Mesa's six launch words
 *   place ADDRESS                                                           where Mesa puts a descriptor
 */
#include <stdio.h>
#include <string.h>

#include "nvc0_winsys.h"
#include "nv_object.xml.h"
#include "nve4_compute.xml.h"
#include "drf.h"
#include "cla0c0qmd.h"

#include "cb.inc"      /* nvc0_context.h, where the two constant buffers lie */
#include "macros.inc"  /* nve4_compute.c, the two field setters */

struct nvc0_program {
    uint32_t code_base, hdr[20], parm_size;
    uint8_t num_gprs, num_barriers;
    struct { uint32_t lmem_size, smem_size; } cp;
};
struct nvc0_screen { struct nouveau_bo *uniform_bo; };
struct nvc0_context {
    struct nvc0_screen *screen;
    struct nvc0_program *compprog;
    struct { bool user; struct { void *buf; } u; } constbuf[6][16];
};
struct pipe_grid_info { uint32_t block[3], grid[3]; };
struct nouveau_context { uint8_t *memory; uint64_t address; };

static uint32_t align(uint32_t value, uint32_t to) { return (value + to - 1) & ~(to - 1); }

/* The caller binds no buffers of its own, so this loop in Mesa would do nothing. */
static void nve4_compute_setup_buf_cb(struct nvc0_context *nvc0, bool gp100, void *desc) {
    for (int i = 0; i <= 6; i++) assert(!nvc0->constbuf[5][i].u.buf);
}

static void *nouveau_scratch_get(struct nouveau_context *nv, unsigned size, uint64_t *address, struct nouveau_bo **bo) {
    *address = nv->address;
    return nv->memory;
}

#include "set_cb.inc"
#include "descriptor.inc"
#include "place.inc"

static void launch(struct nouveau_pushbuf *push, uint64_t desc_gpuaddr) {
#include "launch.inc"
}

static void show(const uint32_t *words, int n) {
    for (int i = 0; i < n; i++) printf("%08x%c", words[i], i == n - 1 ? '\n' : ' ');
}

int main(void) {
    char line[512], kind[16];
    unsigned long long a[12];
    while (fgets(line, sizeof line, stdin)) {
        uint32_t qmd[64] = {0};
        int n = sscanf(line, "%15s %llx %llx %llx %llx %llx %llx %llx %llx %llx %llx %llx %llx", kind,
                       a, a + 1, a + 2, a + 3, a + 4, a + 5, a + 6, a + 7, a + 8, a + 9, a + 10, a + 11) - 1;
        if (!strcmp(kind, "mesa") && n == 12) {
            struct nouveau_bo uniform = { .offset = a[11] };
            struct nvc0_screen screen = { .uniform_bo = &uniform };
            struct nvc0_program cp = { .code_base = a[0], .num_gprs = a[7], .num_barriers = a[10], .parm_size = 32,
                                       .cp = { .smem_size = a[8], .lmem_size = a[9] } };
            struct nvc0_context nvc0 = { .screen = &screen, .compprog = &cp };
            struct pipe_grid_info info = { .grid = { a[1], a[2], a[3] }, .block = { a[4], a[5], a[6] } };
            nve4_compute_setup_launch_desc(&nvc0, qmd, &info);
            show(qmd, 64);
        } else if (!strcmp(kind, "named") && n == 5) {
#define VALUE(...) NVA0C0_QMDV00_06_VAL_SET(qmd, __VA_ARGS__)
#define NAMED(...) NVA0C0_QMDV00_06_DEF_SET(qmd, __VA_ARGS__)
            VALUE(PROGRAM_OFFSET, a[0]);
            VALUE(CTA_THREAD_DIMENSION0, a[1]);
            VALUE(CTA_THREAD_DIMENSION1, 1);
            VALUE(CTA_THREAD_DIMENSION2, 1);
            VALUE(CTA_RASTER_WIDTH, 1);
            VALUE(CTA_RASTER_HEIGHT, 1);
            VALUE(CTA_RASTER_DEPTH, 1);
            VALUE(REGISTER_COUNT, a[2]);
            VALUE(CONSTANT_BUFFER_ADDR_LOWER, 0, a[3] & 0xffffffff);
            VALUE(CONSTANT_BUFFER_ADDR_UPPER, 0, a[3] >> 32);
            VALUE(CONSTANT_BUFFER_SIZE, 0, a[4]);
            NAMED(CONSTANT_BUFFER_VALID, 0, TRUE);
            /* Taken over from Mesa, not known to be needed. */
            NAMED(INVALIDATE_TEXTURE_HEADER_CACHE, TRUE);
            NAMED(INVALIDATE_TEXTURE_SAMPLER_CACHE, TRUE);
            NAMED(INVALIDATE_TEXTURE_DATA_CACHE, TRUE);
            NAMED(INVALIDATE_SHADER_DATA_CACHE, TRUE);
            NAMED(INVALIDATE_SHADER_CONSTANT_CACHE, TRUE);
            NAMED(RELEASE_MEMBAR_TYPE, FE_SYSMEMBAR);
            NAMED(CWD_MEMBAR_TYPE, L1_SYSMEMBAR);
            NAMED(API_VISIBLE_CALL_LIMIT, NO_CHECK);
            NAMED(L1_CONFIGURATION, DIRECTLY_ADDRESSABLE_MEMORY_SIZE_16KB);
            VALUE(SHADER_LOCAL_MEMORY_CRS_SIZE, 0x800);
            VALUE(SASS_VERSION, 0x30);
            show(qmd, 64);
        } else if (!strcmp(kind, "bank") && n == 3) {
            struct nouveau_bo bo = { .offset = a[1] };
            nve4_cp_launch_desc_set_cb(qmd, a[0], &bo, 0, a[2]);
            show(qmd, 64);
        } else if (!strcmp(kind, "launch") && n == 1) {
            uint32_t words[8] = {0};
            struct nouveau_pushbuf push = { words, words + 8 };
            launch(&push, a[0]);
            show(words, push.cur - words);
        } else if (!strcmp(kind, "place") && n == 1) {
            uint8_t memory[512];
            memset(memory, 0xff, sizeof memory);
            struct nouveau_context nv = { memory, a[0] };
            struct nouveau_bo *bo;
            uint64_t at;
            uint8_t *p = nve4_compute_alloc_launch_desc(&nv, &bo, &at);
            int zeros = 0;
            for (int i = 0; i < 512; i++) zeros += !memory[i];
            printf("%llx %d %d\n", (unsigned long long)at, (int)(p - memory), zeros);
        } else {
            fprintf(stderr, "bad request: %s", line);
            return 2;
        }
    }
    return 0;
}
