/* Run Mesa's own lines that size the stack on plain numbers and print one row for each case.
 *
 * As in setup.c nothing from Mesa is stored here. stack.sh cuts the lines out of the hash-checked tree.
 *
 *   stack sizes LOW HIGH CALLS UNITS ...      any number of groups of four, decimal or 0x
 *   stack limit LOW HIGH CALLS ...            whether Mesa takes these
 *   stack share UNITS                         one row for each number of units, for call stacks of 0x200 to 0x800
 */
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct device { uint32_t chipset; };
struct bo { uint64_t size; };
struct screen { struct { struct device *device; } base; uint32_t mp_count; struct bo *tls; };

/* Mesa's message about a size it refuses. The row says it. */
#define NOUVEAU_ERR(...) ((void)size)

static uint64_t align(uint64_t value, uint64_t to) { return (value + to - 1) / to * to; }

/* -1 for a size that Mesa refuses. */
static int64_t total(struct screen *screen, uint32_t lpos, uint32_t lneg, uint32_t cstack) {
#include "stack.inc"
    return size;
}

/* High and low word, as Mesa pushes them. */
static uint64_t share(struct screen *screen) {
    uint32_t words[2], *push = words;
#define PUSH_DATAh(push, data) (*push++ = (uint64_t)(data) >> 32)
#define PUSH_DATA(push, data) (*push++ = (data))
#include "share.inc"
    return (uint64_t)words[0] << 32 | words[1];
}

int main(int argc, char **argv) {
    /* GK110B. Mesa only asks whether it is at least 0xe0. */
    struct device kepler = { 0xf1 };
    if (argc < 3) return 64;
    if (!strcmp(argv[1], "share")) {
        for (uint32_t units = 1; units <= strtoul(argv[2], 0, 0); units++)
            for (uint32_t calls = 0x200; calls <= 0x800; calls += 0x200) {
                struct bo tls;
                struct screen all = { { &kepler }, units, &tls };
                tls.size = total(&all, 0, 0, calls);
                printf("0x%" PRIx64 "%c", share(&all), calls == 0x800 ? '\n' : ' ');
            }
        return 0;
    }
    int sizes = !strcmp(argv[1], "sizes"), group = sizes ? 4 : 3;
    for (int i = 2; i + group <= argc; i += group) {
        uint32_t in[4] = { 0, 0, 0, 8 };
        for (int j = 0; j < group; j++) in[j] = strtoul(argv[i + j], 0, 0);
        struct screen all = { { &kepler }, in[3], 0 };
        /* Eight units of any size need no last rounding, as 8 * 0x8000 is a multiple of it. */
        struct screen eight = { { &kepler }, 8, 0 };
        int64_t each = total(&eight, in[0], in[1], in[2]) / 8;
        if (sizes) printf("0x%x 0x%x 0x%x %u 0x%" PRIx64 " 0x%" PRIx64 "\n", in[0], in[1], in[2], in[3], each, total(&all, in[0], in[1], in[2]));
        else printf("0x%x 0x%x 0x%x %s\n", in[0], in[1], in[2], total(&all, in[0], in[1], in[2]) < 0 ? "false" : "true");
    }
    return 0;
}
