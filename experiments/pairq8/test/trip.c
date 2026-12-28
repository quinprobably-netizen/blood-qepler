// Something happens at the very moment when the coordinator has done one thing and not yet the next. Only for the drill,
// preloaded into the coordinator alone.
//   TRIP="EVENT NTH ACTION ARG;..."
// EVENT   start   it has not begun yet                go      it is writing a READY line to a worker
//         ready   it has read a READY line           ask     it has read both, and has looked for a signal once more
//         input   it is writing anything else, to a pipe      sync    it has flushed the result to the disk
//         end     it is killing a process            nap     it has given both GOs, and waits a moment between two looks
// NTH     which of these, from 1, or 0 for all of them
// ACTION  leap    the clock jumps ahead ARG ms       short   the write takes ARG bytes at most
//         kill    it gets the signal ARG             fail    the call fails with the number ARG
//         sleep   nothing happens here for ARG ms   drop    the call does nothing and reports success
//         mark    record the time here in markARG for the stand-ins and drill
//         blind   CLOCK_BOOTTIME fails from now on, and with ARG 1 CLOCK_MONOTONIC too
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/signalfd.h>
#include <time.h>
#include <unistd.h>

enum { READY, GO, INPUT, SYNC, END, START, ASK, NAP, EVENTS };
static const char *const events[EVENTS] = {"ready", "go", "input", "sync", "end", "start", "ask", "nap"};
static unsigned seen[EVENTS];
static int64_t ahead;
static int blind;

static void *next(const char *name) {
    void *f = dlsym(RTLD_NEXT, name);
    if (!f) abort();
    return f;
}

// What the plan has for one more of these: `size` cut down, or -1 with errno.
static ssize_t trip(int event, size_t size, int count) {
    const char *plan = getenv("TRIP");
    seen[event] += count;
    for (const char *p = plan; p && *p; p = strchr(p, ';') ? strchr(p, ';') + 1 : "") {
        char name[8], action[8];
        unsigned nth;
        long arg;
        if (sscanf(p, "%7s %u %7s %ld", name, &nth, action, &arg) != 4) abort();
        if (strcmp(name, events[event]) || (nth && nth != seen[event])) continue;
        if (!strcmp(action, "leap")) ahead += arg * 1000000;
        else if (!strcmp(action, "kill")) ((int (*)(pid_t, int))next("kill"))(getpid(), (int)arg);  // to the process, as from outside
        else if (!strcmp(action, "blind")) blind = 1 + (int)arg;
        else if (!strcmp(action, "mark")) {
            struct timespec t;
            char path[4096];
            if (clock_gettime(CLOCK_BOOTTIME, &t) || !getenv("TRACE")) abort();
            int n = snprintf(path, sizeof path, "%s/mark%ld", getenv("TRACE"), arg);
            if (n < 0 || (size_t)n >= sizeof path) abort();
            FILE *f = fopen(path, "wx");
            if (!f || fprintf(f, "%lld%09ld", (long long)t.tv_sec, t.tv_nsec) < 0 || fclose(f)) abort();
        }
        else if (!strcmp(action, "sleep")) ((int (*)(useconds_t))next("usleep"))((useconds_t)arg * 1000);
        else if (!strcmp(action, "short")) size = size < (size_t)arg ? size : (size_t)arg;
        else if (!strcmp(action, "fail")) { errno = (int)arg; return -1; }
        else if (!strcmp(action, "drop")) return 0;
        else abort();
    }
    return (ssize_t)size;
}

static int is_ready(const void *bytes, ssize_t n) { return n > 10 && !memcmp(bytes, "{\"domain\":", 10); }

__attribute__((constructor)) static void start(void) { trip(START, 0, 1); }

int clock_gettime(clockid_t id, struct timespec *t) {
    if (blind && (id == CLOCK_BOOTTIME || (blind > 1 && id == CLOCK_MONOTONIC))) { errno = EINVAL; return -1; }
    int status = ((int (*)(clockid_t, struct timespec *))next("clock_gettime"))(id, t);
    if (!status && id == CLOCK_BOOTTIME) {
        int64_t ns = t->tv_nsec + ahead;
        t->tv_sec += ns / 1000000000;
        t->tv_nsec = ns % 1000000000;
    }
    return status;
}

ssize_t read(int fd, void *bytes, size_t n) {
    ssize_t got = ((ssize_t (*)(int, void *, size_t))next("read"))(fd, bytes, n);
    int before = errno;
    if (is_ready(bytes, got)) trip(READY, 0, 1);
    else if (seen[READY] >= 2 && n == sizeof(struct signalfd_siginfo)) trip(ASK, 0, 1);
    errno = before;
    return got;
}

// A GO is one write, and whatever is planned for it happens before it.
ssize_t write(int fd, const void *bytes, size_t n) {
    struct stat s;
    ssize_t (*real)(int, const void *, size_t) = (ssize_t (*)(int, const void *, size_t))next("write");
    if (fd < 3 || fstat(fd, &s) || !S_ISFIFO(s.st_mode)) return real(fd, bytes, n);
    ssize_t most = trip(is_ready(bytes, (ssize_t)n) ? GO : INPUT, n, 1);
    return most < 0 ? -1 : real(fd, bytes, (size_t)most);
}

int usleep(useconds_t us) {
    if (seen[GO] >= 2) trip(NAP, 0, 1);
    return ((int (*)(useconds_t))next("usleep"))(us);
}

// Like a process that is stuck in the kernel and doesn't end when it's told to.
int kill(pid_t pid, int number) {
    if (number == SIGKILL && !trip(END, 1, 1)) return 0;
    return ((int (*)(pid_t, int))next("kill"))(pid, number);
}

static int flush(const char *name, int fd) {
    int status = ((int (*)(int))next(name))(fd);
    return trip(SYNC, 0, 1) < 0 ? -1 : status;
}
int fsync(int fd) { return flush("fsync", fd); }
int fdatasync(int fd) { return flush("fdatasync", fd); }
