/* What nvc0_winsys.h needs from its neighbours, without libdrm. */
#pragma once
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>

struct nouveau_bo { uint64_t offset, size; struct { struct { uint32_t memtype; } nvc0; } config; };
struct nouveau_bufref { void *priv; uint32_t priv_data; };
struct nouveau_bufctx;
struct nv04_resource { struct nouveau_bo *bo; uint32_t domain; };
struct nouveau_pushbuf { uint32_t *cur, *end; };

struct nouveau_bufref *nouveau_bufctx_refn(struct nouveau_bufctx *, int, struct nouveau_bo *, uint32_t);

static inline bool PUSH_SPACE(struct nouveau_pushbuf *push, uint32_t size) {
    assert(push->end - push->cur >= size);
    return true;
}

static inline void PUSH_DATA(struct nouveau_pushbuf *push, uint32_t data) {
    assert(push->cur < push->end);
    *push->cur++ = data;
}
