// SIGTERM and SIGINT ask the request to end. It then gives everything back in order, which dying at once would not.
#define _GNU_SOURCE
#include <signal.h>
#include <stdint.h>

static volatile sig_atomic_t stopped;
static void stop(int signal) { (void)signal; stopped = 1; }

// Until this is called a signal ends the program as usual. Nothing is held by then. Returns 0 if both are caught.
int32_t swap_listen(void) {
    struct sigaction action = {.sa_handler = stop, .sa_flags = SA_RESTART};
    return sigaction(SIGTERM, &action, 0) | sigaction(SIGINT, &action, 0);
}
int32_t swap_stopped(void) { return stopped; }
