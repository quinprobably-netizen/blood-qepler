// What Blood's standard library can't ask the kernel, and the lookout: a thread that dates what the workers do and when a
// stop comes, so that a date is right even if the coordinator was busy or asleep. It decides nothing and reads nothing.
#define _GNU_SOURCE
#include <dirent.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/ioctl.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

uint64_t pairq8_boottime(void);

// A slot is one thing that can happen. Worker w has w * EACH + one of these, and the stop comes behind both workers.
enum { IN, OUT, ERR, END, EACH, STOP = 2 * EACH, SLOTS };

// It wasn't there at `after`, and it was at `by`, or `by` is 0. `turn` tells an event of before `arm` from one after it.
static struct { int fd; uint32_t turn; uint64_t after, by; } slots[SLOTS];
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t quiet;  // last empty observer poll
static uint64_t before_read[SLOTS];
static int ep = -1;

static uint64_t later(uint64_t a, uint64_t b) { return a > b ? a : b; }

static void *look(void *unused) {
    (void)unused;
    for (int found = 0;;) {
        struct epoll_event events[SLOTS];
        uint64_t began = pairq8_boottime();
        // Behind an event comes a look that doesn't wait. What it doesn't find is younger than that event.
        found = epoll_wait(ep, events, SLOTS, found > 0 ? 0 : 1);
        uint64_t by = pairq8_boottime();
        pthread_mutex_lock(&lock);
        if (!found) quiet = began;
        for (int i = 0; i < found; i++) {
            uint32_t slot = (uint32_t)events[i].data.u64;
            if (slots[slot].by || slots[slot].turn != events[i].data.u64 >> 32) continue;
            slots[slot].after = later(slots[slot].after, quiet);
            slots[slot].by = by;
        }
        pthread_mutex_unlock(&lock);
    }
    return NULL;
}

// Wait for the next time. If something is there already, it can be as old as `after`. Needs the lock.
static int arm(uint32_t slot, int op) {
    short want = slot % EACH == IN && slot != STOP ? 0 : POLLIN;  // of a pipe to a worker, only that nobody can read it any more
    before_read[slot] = 0;
    slots[slot].by = 0;
    struct epoll_event event = {.events = (uint32_t)want | EPOLLONESHOT, .data.u64 = (uint64_t)++slots[slot].turn << 32 | slot};
    if (epoll_ctl(ep, op, slots[slot].fd, &event)) return -1;
    uint64_t now = pairq8_boottime();
    struct pollfd p = {.fd = slots[slot].fd, .events = want};
    if (poll(&p, 1, 0) > 0) slots[slot].by = pairq8_boottime();
    else slots[slot].after = now;
    return 0;
}

static int add(uint32_t slot, int fd, uint64_t since) {
    pthread_mutex_lock(&lock);
    slots[slot].fd = fd;
    slots[slot].after = since;
    int status = arm(slot, EPOLL_CTL_ADD);
    pthread_mutex_unlock(&lock);
    return status;
}

// The children of this process, those it was handed included. -1 if there is no telling.
static int children(pid_t *pids, int most) {
    int n = 0;
    DIR *tasks = opendir("/proc/self/task");
    if (!tasks) return -1;
    for (struct dirent *task; (task = readdir(tasks));) {
        char path[300];
        if (task->d_name[0] == '.') continue;
        snprintf(path, sizeof path, "/proc/self/task/%s/children", task->d_name);
        FILE *list = fopen(path, "re");
        if (!list) { closedir(tasks); return -1; }
        while (n < most && fscanf(list, "%d", &pids[n]) == 1) n++;
        fclose(list);
    }
    closedir(tasks);
    return n;
}

// Begin. `signals` is a signalfd. From here on the orphans below this process are handed to it, whatever session or group
// they are in. -1 if any of this can't be had.
int32_t pairq8_lookout(int32_t signals, uint64_t since) {
    pid_t none[1];
    pthread_t thread;
    for (int slot = 0; slot < SLOTS; slot++) slots[slot].fd = -1;
    sigset_t all, before;
    if (prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) || children(none, 1) < 0) return -1;
    if ((ep = epoll_create1(EPOLL_CLOEXEC)) < 0 || add(STOP, signals, since)) return -1;
    sigfillset(&all);
    pthread_sigmask(SIG_BLOCK, &all, &before);  // the thread keeps this, so it never gets a signal
    int status = pthread_create(&thread, NULL, look, NULL);
    pthread_sigmask(SIG_SETMASK, &before, NULL);
    return status ? -1 : 0;
}

// Watch a worker that has just been started. Its three pipes are the ones that are ours, since nothing that is closed on
// exec can come from our caller, and that aren't watched yet. Blood opens the one for stdout before the one for stderr,
// and a new descriptor gets the lowest free number. The drill would notice if that changed: every date would be wrong.
int32_t pairq8_watch(uint32_t worker, uint32_t pid, uint64_t since) {
    int ends[EACH] = {-1, -1, -1, -1}, highest = -1, more = 0;
    DIR *all = opendir("/proc/self/fd");
    if (!all) return -1;
    for (struct dirent *entry; (entry = readdir(all));)
        if (entry->d_name[0] != '.' && atoi(entry->d_name) > highest) highest = atoi(entry->d_name);
    closedir(all);
    for (int fd = 0; fd <= highest; fd++) {
        struct stat s;
        int flags = fcntl(fd, F_GETFD), watched = 0;
        if (flags < 0 || !(flags & FD_CLOEXEC) || fstat(fd, &s) || !S_ISFIFO(s.st_mode)) continue;
        for (uint32_t slot = 0; slot < SLOTS; slot++) watched |= slots[slot].fd == fd;
        if (watched) continue;
        int end = (fcntl(fd, F_GETFL) & O_ACCMODE) == O_WRONLY ? IN : ends[OUT] < 0 ? OUT : ERR;
        more |= ends[end] >= 0;
        ends[end] = fd;
    }
    ends[END] = (int)syscall(SYS_pidfd_open, pid, 0);
    if (ends[END] >= 0) fcntl(ends[END], F_SETFD, FD_CLOEXEC);
    for (uint32_t end = 0; end < EACH; end++)
        if (more || ends[end] < 0 || add(worker * EACH + end, ends[end], since)) return -1;
    return 0;
}

// Take the lower bound before a read can drain the pipe or signalfd. An
// empty epoll after the read may be newer than the event we just consumed.
void pairq8_reading(uint32_t slot) {
    pthread_mutex_lock(&lock);
    before_read[slot] = slots[slot].by ? slots[slot].after : later(slots[slot].after, quiet);
    pthread_mutex_unlock(&lock);
}

// When it came: span[0] is a time when it wasn't there, and span[1] one when it was, now at the latest.
void pairq8_seen(uint32_t slot, uint64_t *span, size_t two) {
    if (two != 2) abort();
    pthread_mutex_lock(&lock);
    span[0] = before_read[slot] ? before_read[slot] : (slots[slot].by ? slots[slot].after : later(slots[slot].after, quiet));
    span[1] = slots[slot].by ? slots[slot].by : pairq8_boottime();
    pthread_mutex_unlock(&lock);
}

// What came last has been read. The next thing gets a date of its own.
void pairq8_again(uint32_t slot) {
    pthread_mutex_lock(&lock);
    arm(slot, EPOLL_CTL_MOD);
    pthread_mutex_unlock(&lock);
}

// Bytes that a worker hasn't taken out of its stdin yet, or -1 if it can't any more. Both ends of a pipe know.
int32_t pairq8_unread(uint32_t worker) {
    int fd = slots[worker * EACH + IN].fd, bytes;
    struct pollfd p = {.fd = fd};
    return poll(&p, 1, 0) || ioctl(fd, FIONREAD, &bytes) ? -1 : bytes;
}

// Kill every child but the workers `a` and `b`, which are 0 once they have been waited for. Returns how many there were and
// puts the first ones in `left`. Only 0 means that nobody is left: what a dead one leaves behind comes to us a moment later.
int32_t pairq8_sweep(uint32_t a, uint32_t b, uint32_t *left, size_t most) {
    pid_t pids[256];
    int found = children(pids, 256), n = 0;
    if (found < 0) return -1;
    for (int i = 0; i < found; i++) {
        if (pids[i] == (pid_t)a || pids[i] == (pid_t)b) continue;
        kill(pids[i], SIGKILL);  // nobody else gets its number before we have waited for it
        waitpid(pids[i], NULL, WNOHANG);
        if ((size_t)n < most) left[n] = (uint32_t)pids[i];
        n++;
    }
    // The list can miss one while others end. This is the kernel's own answer, but it can't leave out a worker.
    siginfo_t info;
    if (!n && !a && !b && !waitid(P_ALL, 0, &info, WEXITED | WNOHANG | WNOWAIT)) {
        left[0] = 0;
        n = 1;
    }
    return n;
}
