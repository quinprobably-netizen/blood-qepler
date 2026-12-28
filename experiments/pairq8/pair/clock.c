#include <pthread.h>
#include <stdint.h>
#include <time.h>

// Every time of the coordinator, in nanoseconds since the machine started, and always below 2^63. CLOCK_BOOTTIME, because
// Blood's own clock stops while the machine sleeps, and a die doesn't. If it fails even once, it isn't asked again:
// pairq8_clock_failed says so, nothing may be launched or committed any more, and CLOCK_MONOTONIC carries on from the last
// good time, only so that everything can still be ended in time.

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;  // the lookout asks too
static uint64_t last, failed, substitute;

static int ask(clockid_t id, uint64_t *ns) {
    struct timespec t;
    if (clock_gettime(id, &t) || t.tv_sec < 0 || t.tv_sec >= INT64_MAX / 1000000000) return 0;
    *ns = (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
    return 1;
}

uint64_t pairq8_boottime(void) {
    uint64_t t = 0;
    pthread_mutex_lock(&lock);
    if (!failed && ask(CLOCK_BOOTTIME, &t)) {
        if (t > last) last = t;
    } else {
        if (!failed) failed = last ? last : 1;
        if (!ask(CLOCK_MONOTONIC, &t)) last += 1000000;  // no clock at all: every question counts as a millisecond
        else {
            if (substitute && t > substitute) last += t - substitute;
            substitute = t;
        }
    }
    t = last;
    pthread_mutex_unlock(&lock);
    return t;
}

// 0 as long as the clock works, and then the last time it gave.
uint64_t pairq8_clock_failed(void) {
    pthread_mutex_lock(&lock);
    uint64_t t = failed;
    pthread_mutex_unlock(&lock);
    return t;
}
