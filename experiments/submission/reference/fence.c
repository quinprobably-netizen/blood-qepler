/* Run nouveau's own fence on plain numbers and print the words it pushes.
 *
 * Nothing from the kernel is stored here. setup.sh cuts the function out of the hash-checked tree into fence.inc in a
 * disposable directory, and the headers are included where they lie. The push buffer is an array: no driver, no device.
 *
 *   fence FENCE SUBMISSION      in hex
 */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint32_t u32;
typedef uint64_t u64;
#define __must_check
#define upper_32_bits(n) ((u32)((n) >> 32))
#define lower_32_bits(n) ((u32)(n))

#include <nvif/push906f.h>
#include <nvhw/class/cl906f.h>

struct nouveau_channel { struct { struct nvif_push push; } chan; };

static int full(struct nvif_push *push, u32 size) { (void)push; (void)size; return -1; }
static void kicked(struct nvif_push *push) { (void)push; }

#include "fence.inc"

int main(int argc, char **argv) {
    if (argc != 3) return 64;
    u32 words[16];
    struct nouveau_channel chan = {{ .push = { .wait = full, .kick = kicked, .bgn = words, .cur = words, .end = words + 16 } }};
    if (nvc0_fence_emit32(&chan, strtoull(argv[1], 0, 16), strtoul(argv[2], 0, 16))) return 1;
    fwrite(words, 4, chan.chan.push.cur - words, stdout);
    return 0;
}
