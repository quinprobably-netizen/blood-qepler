// The pinned Blood runtime checks for optional glibc features with dlsym.
// Resolve only the allocator hooks by address. Keep optional stack sampling
// off because backtrace can load an unwinder outside the direct link.
#include <malloc.h>
#include <stddef.h>
#include <string.h>

void *__wrap_dlsym(void *handle, const char *name) {
    if (handle != NULL || name == NULL) return NULL;
    if (strcmp(name, "mallopt") == 0) return (void *)&mallopt;
    if (strcmp(name, "malloc_trim") == 0) return (void *)&malloc_trim;
    // This target predates __libc_single_threaded. dladdr profiling is optional.
    return NULL;
}
