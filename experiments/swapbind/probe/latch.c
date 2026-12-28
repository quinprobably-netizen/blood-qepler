// The process gets quarantined while a driver call runs, as another thread could do it. The fake library sends the
// signal in the middle of the call that FAKE_CUDA_FAULT names.
#define _GNU_SOURCE
#include <signal.h>
#include <stdint.h>

void k80_quarantine(void);  // driver/cuda/launch.c. It stores one atomic number.
static void latch(int signal) { (void)signal; k80_quarantine(); }

static int32_t on_sigterm(void (*handler)(int)) {
    struct sigaction action = {.sa_handler = handler, .sa_flags = SA_RESTART};
    return sigaction(SIGTERM, &action, 0);
}

int32_t swapprobe_latch_on_sigterm(void) { return on_sigterm(latch); }

// Or the caller wants the request to end, and only swapbind.run is there to ask. The worker asks once more by itself.
static volatile sig_atomic_t stopped;
static void stop(int signal) { (void)signal; stopped = 1; }
// Each call begins a new request, which nobody has asked to stop yet.
int32_t swapprobe_stop_on_sigterm(void) { stopped = 0; return on_sigterm(stop); }
int32_t swapprobe_stopped(void) { return stopped; }
