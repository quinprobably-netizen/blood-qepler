#!/usr/bin/env python3
"""Run one worker under a guard.

    guard.py [--events-fd N] [--telemetry-fd N] LIMIT GRACE COMMAND [ARGUMENT...]

The worker lives in a PID namespace of its own. The first process in it, the keeper, belongs to
this program. When the keeper ends, the kernel kills everything else in the namespace, including
helpers that the worker started. The kernel ends the keeper when the guard dies.

With --telemetry-fd the guard reads one JSON array per line, [CLOCK_BOOTTIME in ns, watts of die 0,
watts of die 1, degrees of die 0, degrees of die 1]. The worker starts after the first good row and
is stopped at the first row that is malformed, out of order or at a limit, when the newest good row
is over 500 ms old, and when the stream ends. Where the rows come from is not known here.

The keeper holds a lease that runs out 500 ms after the newest good row and that every good row
extends. So a guard that hangs loses its worker too. Without telemetry the guard's clock extends it.

The worker is stopped after LIMIT seconds, or when the guard gets SIGTERM or SIGINT. It first gets
SIGTERM and has GRACE seconds. If the keeper does not do its part, the guard kills it.

A worker is never started twice. After the keeper has ended, the kernel refuses to create a
process in its namespace, and this process can no longer create one anywhere else.

Events are JSON lines, their times are CLOCK_BOOTTIME nanoseconds. They go to --events-fd, which the
worker does not get. Without that option they go to stderr, where the worker can write as well. An
event that cannot be written at once is lost. Exit status: 0 the worker succeeded, left no process
and no event was lost, 1 one of these is false, 2 it was stopped, or not started, or the telemetry
does not cover its end, 3 it cannot be killed, 64 these arguments make no sense and nothing was started.

The worker's output goes straight to its reader. Only exit status 0 makes it a result.
"""
import ctypes
import fcntl
import json
import math
import os
import select
import signal
import stat
import struct
import sys
import time

OK, FAILED, STOPPED, STUCK, USAGE = 0, 1, 2, 3, 64
UNHEARD = 4  # from the keeper to the guard only: it stopped the worker, and an event of its own was lost
SECOND = 10**9
# The stop conditions: watts and degrees of die 0 and die 1. These are examples, chosen for one card and its cooling.
# Set yours before you run a card (docs/book/running.md). caller.py has a copy, and the tests expect these values.
STOPS = (97, 111, 70, 70)
STOP_BOTH = 207
GAP = SECOND // 2  # between two rows, and the age of the newest one
BEAT = GAP // 4  # between two extensions of the lease without telemetry
SLACK = SECOND // 4  # that the guard allows the keeper beyond GRACE, and the kernel for a kill
MAX_GRACE = 0.2  # seconds with telemetry. A caller wants the worker gone a second after a trip: GAP + MAX_GRACE + SLACK = 0.95
MAX_LINE = 256  # bytes in a row
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)

sink, lost = None, False


def now():
    """Unlike CLOCK_MONOTONIC, this clock counts while the machine sleeps."""
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def opened(fd):
    """A way to write to fd without ever waiting. Its own flags are shared with other programs and stay as they are."""
    kind = os.fstat(fd).st_mode
    if stat.S_ISSOCK(kind):
        import socket
        end = socket.socket(fileno=os.dup(fd))
        return lambda line: end.send(line, socket.MSG_DONTWAIT)
    if not stat.S_ISREG(kind):  # a file has a position, which a second opening would lose
        fd = os.open(f"/proc/self/fd/{fd}", os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
    return lambda line: os.write(fd, line)


def say(event, at=None, **facts):
    """Write one event and return its time. Always act first: whoever reads this may have stopped."""
    global lost
    at = at or now()
    line = json.dumps({"event": event, "t": at, **facts}).encode() + b"\n"
    if len(line) > select.PIPE_BUF:  # a pipe could take a part of it
        line = json.dumps({"event": event, "t": at, "omitted": len(line)}).encode() + b"\n"
    try:
        lost |= sink(line) != len(line)
    except OSError:
        lost = True
    return at


def until(deadline, timer, *files):
    """Wait for news in files and return which have some. None once the deadline has passed, whatever news there is.

    The kernel's timer runs on CLOCK_BOOTTIME. A timeout given to poll would stop while the machine sleeps.
    """
    poll = select.poll()
    for file in (timer, *files):
        poll.register(file, select.POLLIN)
    while now() < deadline:
        os.timerfd_settime_ns(timer, flags=os.TFD_TIMER_ABSTIME, initial=deadline)
        news = {file for file, _ in poll.poll()} - {timer}
        if news and now() < deadline:
            return news
    return None


def new_timer():
    return os.timerfd_create(time.CLOCK_BOOTTIME, flags=os.TFD_NONBLOCK | os.TFD_CLOEXEC)


def extend(lease, deadline):
    """Tell the keeper until when the worker may run. 0 is always in the past and stops it."""
    try:
        os.write(lease, struct.pack("q", deadline))
    except OSError:
        pass  # the keeper has ended, or has not read for minutes and its lease runs out


def newest(lease, deadline):
    """The deadline that the guard sent last. None if the guard is gone."""
    while True:
        try:
            data = os.read(lease, 4096)
        except BlockingIOError:
            return deadline
        if not data:
            return None
        deadline = struct.unpack("q", data[-8:])[0]


def die_with_guard():
    if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0):  # PR_SET_PDEATHSIG
        raise OSError(ctypes.get_errno(), "prctl")


def own_proc():
    """Show this namespace in /proc. In the outer one a worker finds a stranger under its own PID, or nobody, and the guard's files."""
    os.unshare(os.CLONE_NEWNS)
    if ctypes.CDLL(None, use_errno=True).mount(b"proc", b"/proc", b"proc", 2 | 4 | 8, None):  # MS_NOSUID, MS_NODEV, MS_NOEXEC
        raise OSError(ctypes.get_errno(), "mount /proc")


def launch(command):
    """Fork the worker. Returns its PID and a pipe that ends when it runs the command, or else says why it cannot."""
    outcome, tell = os.pipe()
    worker = os.fork()
    if worker == 0:
        try:
            for number in (signal.SIGPIPE, signal.SIGXFSZ):  # Python ignores them, a worker should not inherit that
                signal.signal(number, signal.SIG_DFL)
            os.closerange(3, tell)
            os.closerange(tell + 1, os.sysconf("SC_OPEN_MAX"))
            os.execv(command[0], command)
        except BaseException as error:
            os.write(tell, repr(error).encode()[:512])
        finally:
            os._exit(127)
    os.close(tell)
    return worker, outcome


def keep(limit, grace, command, lease, deadline):
    """The keeper. Everything in the namespace ends when this returns."""
    die_with_guard()
    for number in STOP_SIGNALS:  # as PID 1 it now gets none that the worker sends
        signal.signal(number, signal.SIG_DFL)
    own_proc()
    timer, reason = new_timer(), None
    if until(deadline, timer, lease) is None:
        return STOPPED
    deadline = newest(lease, deadline)
    if deadline is None:  # the guard died, perhaps before die_with_guard()
        return FAILED
    forked = now()
    if forked >= deadline:
        return STOPPED
    worker, outcome = launch(command)
    ended, end, files = os.pidfd_open(worker), forked + limit, [outcome, lease]

    def tell():
        """Say what became of the launch, and whether it failed."""
        files.remove(outcome)
        fault = os.read(outcome, 512)
        say("error", text=fault.decode()) if fault else say("launched", forked, command=command)
        return fault

    while True:
        news = until(min(deadline, end), timer, ended, *files)
        if news is None:
            reason = "limit" if now() >= end else "lease" if deadline else "guard"
            if reason == "guard" and select.select([ended], [], [], 0)[0]:
                reason = None  # the worker was faster, so nothing stopped it
            break
        if outcome in news:
            if tell():
                return FAILED
        elif ended in news:
            break
        elif lease in news:
            deadline = newest(lease, deadline)
            if deadline is None:
                return FAILED
    known = outcome in files and select.select([outcome], [], [], 0)[0]  # a signal could end this pipe as well
    if reason:
        at = now()
        os.kill(worker, signal.SIGTERM)
    if known:
        tell()
    if reason:
        if deadline:  # else the guard says why
            say("stopping", at, reason=reason)
        until(now() + grace, timer, ended)
    status, left = None, True
    try:
        while (done := os.waitpid(-1, os.WNOHANG))[0]:
            if done[0] == worker:
                status = os.waitstatus_to_exitcode(done[1])
    except ChildProcessError:
        left = False
    say("stopped", exit=status, forced=status is None, left=left)
    return (UNHEARD if lost else STOPPED) if reason else FAILED if status or left or lost else OK


def parse(line):
    try:
        return json.loads(line) if len(line) <= MAX_LINE else None
    except (ValueError, RecursionError):
        return None


def unsafe(row, before, armed, at):
    """Why this row has to stop the worker, or None. `before` is the time of the last row, `at` is when this one was read."""
    if not (type(row) is list and len(row) == 5 and type(row[0]) is int
            and all(type(value) in (int, float) and 1 <= value < 1000 for value in row[1:])):
        return "malformed"
    if not before < row[0] <= at:
        return "clock"
    if any(watts >= stop for watts, stop in zip(row[1:3], STOPS)) or row[1] + row[2] >= STOP_BOTH:
        return "power"
    if any(degrees >= stop for degrees, stop in zip(row[3:], STOPS[2:])):
        return "heat"
    if row[0] >= armed and (row[0] - max(before, armed) > GAP or at - row[0] > GAP):
        return "gap"
    return None


def main(limit, grace, command, events=2, telemetry=None):
    global sink, lost
    sink = opened(events)
    limit, grace = round(limit * SECOND), round(grace * SECOND)
    told, (wake, woken), (lease, held), timer = [], os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC), os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC), new_timer()
    for number in STOP_SIGNALS:
        signal.signal(number, lambda number, _: told.append(number))
    signal.set_wakeup_fd(woken, warn_on_full_buffer=False)  # ends a wait
    signal.pthread_sigmask(signal.SIG_SETMASK, [])
    armed = say("armed", limit=limit / SECOND, grace=grace / SECOND)
    user, group = os.getuid(), os.getgid()
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWPID)
    for name, text in (("setgroups", "deny"), ("uid_map", f"{user} {user} 1"), ("gid_map", f"{group} {group} 1")):
        with open(f"/proc/self/{name}", "w") as file:
            file.write(text)
    keeper = os.fork()
    if keeper == 0:
        code = FAILED
        try:
            os.close(held)
            if telemetry is not None:
                os.close(telemetry)
            code = keep(limit, grace, command, lease, armed + GAP)
        except BaseException as error:
            say("error", text=repr(error))
        finally:
            os._exit(code)
    os.close(lease)
    say("started")

    ended = os.pidfd_open(keeper)
    files = [wake, ended] + [telemetry] * (telemetry is not None)
    due = armed + GAP if telemetry is not None else 0  # the next row or the next beat
    end = armed + limit + GAP + max(GAP, grace + SLACK)  # by then the keeper should have acted on LIMIT, and finished GRACE
    cause, facts, status, over, before, rest, good, seen = None, {}, None, None, 0, b"", [], 0
    while not cause:
        news = until(min(due, end), timer, *files)
        if told or news and wake in news:
            cause = "signal"
        elif news is None and now() >= end:
            cause = "limit"
        elif news is None and telemetry is None:
            due = now() + BEAT
            extend(held, now() + GAP)
        elif news is None:
            cause = "gap"
        elif ended in news:
            status, over, end = os.waitstatus_to_exitcode(os.waitpid(keeper, 0)[1]), now(), math.inf
            files.remove(ended)
            if status != OK or telemetry is None:
                break  # else the telemetry has to last until the worker was gone
        elif telemetry in news:
            try:
                data = os.read(telemetry, 4096)
            except OSError:
                data = b""
            if not data:
                cause = "ended"
                break
            *lines, rest = (rest + data).split(b"\n")
            good, seen = [], now()
            for line in lines + [rest] * (len(rest) > MAX_LINE):
                row = parse(line)
                if cause := unsafe(row, before, armed, seen):
                    facts = ({"reading": row} if cause in ("power", "heat") else {"reason": cause, "row": row} if cause != "malformed"
                             else {"reason": cause, "text": line[:MAX_LINE].decode("ascii", "backslashreplace")})
                    break
                before = row[0]
                if before >= armed:  # an older row shows no supervision
                    good.append(row)
            if cause:
                break
            if good:
                due = before + GAP
                extend(held, due)
            while good:
                say("sample", row=good.pop(0))
            if over and before >= over:
                break
    if cause:
        at = now()  # before the only line that stops the worker, so that everything the stop leads to is later
        extend(held, 0)
        for row in good:  # those in front of the row that stops. They were judged, but extended nothing
            say("sample", seen, row=row)
        say("stopping", at, **facts or {"reason": cause})
    killed = None
    if status is None:
        if until(now() + grace + SLACK, timer, ended) is None:
            os.kill(keeper, signal.SIGKILL)
            killed = say("killing")
            if until(now() + SLACK, timer, ended) is None:
                say("stuck")
                return STUCK
        status = os.waitstatus_to_exitcode(os.waitpid(keeper, 0)[1])
        if status in (OK, FAILED):  # else a worker that ended by itself would look like one that was stopped
            say("error", text="the keeper ended without stopping the worker")
    if status == UNHEARD:  # what is missing could be a second reason for the stop
        status, lost = STOPPED, True
    if status < 0 and not killed:
        say("error", text=f"the keeper was ended by signal {-status}")
    if lost:
        say("error", text="events were lost")
    say("released")  # the kernel reports the keeper only after everything in its namespace is gone
    return STOPPED if cause else FAILED if status < 0 or lost and status == OK else status


def usable(fd, wrong):
    """Whether fd is not open for the wrong direction only, and has someone at its other end. A full pipe is fine: its reader may be slow.

    A source that has already ended is fine too. It stops the guard before the launch, with an event.
    """
    poll = select.poll()
    poll.register(fd, 0)
    alone = wrong == os.O_RDONLY and poll.poll(0)  # nobody will ever read these events
    return fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != wrong and not alone


def cli(args):
    files = {}
    try:
        while args and args[0] in ("--events-fd", "--telemetry-fd"):
            if args[0] in files:
                raise ValueError("one of two files would be ignored")
            files[args[0]], args = int(args[1]), args[2:]
        events, telemetry = files.get("--events-fd", 2), files.get("--telemetry-fd")
        limit, grace, command = float(args[0]), float(args[1]), args[2:]
        good = 0 < limit <= 86400 and round(limit * SECOND) > 0 and 0 <= grace <= 86400 and command[0].startswith("/")
        if telemetry is not None:
            good = good and "--events-fd" in files and grace <= MAX_GRACE
        own = list(files.values())
        for fd in own:  # each a file of its own that the worker does not have, so 2 is good only as the default
            others = [0, 1, 2, *own]
            others.remove(fd)
            good = good and fd > 2 and not any(os.path.samestat(os.fstat(fd), os.fstat(other)) for other in others)
            good = good and usable(fd, os.O_RDONLY if fd == events else os.O_WRONLY)
    except (IndexError, OSError, ValueError):
        good = False
    if not good:
        try:
            os.write(2, (__doc__ or "").encode())  # none with python -OO
        except OSError:  # stderr may be closed, full or only for reading, perhaps that is what was wrong
            pass
        return USAGE
    for fd in map(int, os.listdir("/proc/self/fd")):
        if fd > 2 and fd not in own:
            try:
                os.close(fd)  # one of them could keep the telemetry open after its source has died
            except OSError:
                pass
    return main(limit, grace, command, events, telemetry)


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
