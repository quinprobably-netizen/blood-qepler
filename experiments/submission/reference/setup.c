/* Run Mesa's own compute setup and launch lines on plain numbers and print the words they push.
 *
 * Nothing from Mesa is stored here. setup.sh cuts the named line ranges out of the hash-checked tree
 * into *.inc files in a disposable directory, and the headers are included where they lie. The types
 * below hold only the members those lines read. The push buffer is an array: no libdrm, no device.
 *
 * The fence behind them is nouveau's, see fence.c.
 *
 *   setup STACK STACK_BYTES UNITS CODE DESCRIPTOR      all in hex
 */
#include <stdio.h>
#include <stdlib.h>

#include "nvc0_winsys.h"
#include "nv_object.xml.h"
#include "nve4_compute.xml.h"

struct object { uint32_t oclass; };
struct screen { struct object *compute; struct nouveau_bo *tls, *text; uint32_t mp_count; };

int main(int argc, char **argv) {
    uint64_t in[5];
    if (argc != 6) return 64;
    for (int i = 0; i < 5; i++) in[i] = strtoull(argv[i + 1], 0, 16);
    uint32_t words[256];
    struct nouveau_pushbuf array = { words, words + 256 }, *push = &array;
    uint32_t obj_class = NVF0_COMPUTE_CLASS;
    struct object compute = { obj_class };
    struct nouveau_bo tls = { .offset = in[0], .size = in[1] }, text = { .offset = in[3] };
    struct screen held = { &compute, &tls, &text, in[2] }, *screen = &held;
    uint64_t desc_gpuaddr = in[4];
    int i;

#include "bind.inc"    /* class, stack, windows, code, 0x310 */
#include "table.inc"   /* 0x248 and the wait after it */
#include "flush.inc"
#include "launch.inc"

    fwrite(words, 4, push->cur - words, stdout);
    return 0;
}
