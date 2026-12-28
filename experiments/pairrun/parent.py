#!/usr/bin/env python3
"""Run one pointwise request on two simulated dies, one process each, and publish one result or none.

    parent.py ENTRY LIMIT OUT

ENTRY is one of the four pointwise kernels, LIMIT the seconds until the result has to be complete, OUT an empty
directory. Runs only inside the sandbox of pairrun.sh, which supplies /build and /lab. There is
no GPU and no NVIDIA library here: "die" means a process with a fake libcuda.so.1.

Blood decides where to cut, stages and runs each half, and joins them. This file starts the processes, watches the
clock and the pipes, and decides whether a result may be seen:

    the oracle knows the answer -> both PREPARE -> both READY -> distinct PCI addresses, right bytes staged
    -> for each die: still no fault, no stop, in time, and every die without GO still able to use it -> GO
    -> both DONE and exited with 0 -> join -> every bit equal to the CPU oracle -> no process left, no stop, in time -> one new file

Anything else ends both processes and publishes nothing. OUT/record.json says what happened either way. There is one
clock, CLOCK_BOOTTIME in nanoseconds, and one deadline on it, here and in the workers. What happened first decides the
verdict, and nothing does once the result is there. Exit status: 0 published, 1 refused, 2 stopped or late, 3 a process
cannot be killed, 64 nothing was started.

A request takes over whatever its processes leave behind, and ends it. So it needs a process that has nothing else to
lose: this program is one. `Run` refuses any other, and `apart` starts one for a caller that has a life of its own.
"""
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
import traceback
from pathlib import Path

BUILD, LAB = Path("/build"), Path("/lab")
sys.path.insert(0, str(LAB / "frozen/validation"))
from pointwise import ENTRIES, expected  # noqa: E402  the oracle: no driver, no emitter, no Blood

SECOND = 10**9
GRACE = 3 * SECOND // 10  # for a process to clean up after a fault, before it is killed
SLACK = SECOND  # for the kernel to finish a kill
TICK = 5 * SECOND // 1000  # between two looks at processes that say nothing when they end
MAX_LINE = 1 << 16
GUARDS = 6 * 256  # bytes around the three buffers of a die
STATUS = {"published": 0, "refused": 1, "stopped": 2, "late": 2, "stuck": 3}
RESULT, RECORD = "joined.f32", "record.json"
SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
LIBRARIES = ("libc.so.6", "libm.so.6")
# Every line of a worker, exactly as wire.blood writes it
SHAPES = {
    "READY": {"pci": str, "digest": str, "checked": int, "simulated": bool, "at": int},
    "DONE": {"from": int, "lanes": int, "out": str, "at": int},
    "TROUBLE": {"step": str, "cause": str, "at": int},
    "FAULT": {"cleanup": list, "quarantined": bool, "at": int},
}
HALF = {"die": int, "entry": str, "total": int, "from": int, "lanes": int, "scale": int, "q": str, "x": str}  # of the planner


def now():
    """Unlike CLOCK_MONOTONIC, this clock counts while the machine sleeps."""
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def box(program, *binds, env=()):
    """A root of its own with the C library, the program and what is named: no device nodes, no network, no other
    library, and nothing of the parent's. It has its own PID namespace, so killing the box ends all of it."""
    command = ["/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
               "--new-session", "--cap-drop", "ALL", "--clearenv", "--proc", "/proc",
               "--ro-bind", "/usr/lib/ld-linux-x86-64.so.2", "/lib64/ld-linux-x86-64.so.2",
               "--setenv", "LD_LIBRARY_PATH", "/libs"]
    for name in LIBRARIES:
        command += ["--ro-bind", f"/usr/lib/{name}", f"/libs/{name}"]
    command += ["--ro-bind", str(program), "/program", *map(str, binds)]
    for name, value in env:
        command += ["--setenv", name, value]
    return command + ["--remount-ro", "/", "/program"]


def worker(die, trace, fake=BUILD / "fake/libcuda.so.1", image=None, entry=None, env=()):
    """The command for one die. The log of driver calls lands in `trace`. Nothing here decides anything by it."""
    return box(BUILD / "worker", "--ro-bind", fake, "/libs/libcuda.so.1",
               "--ro-bind", image or BUILD / f"images/{entry}.cubin", "/image", "--bind", trace, "/trace",
               env=[*env, ("FAKE_CUDA_LOG", "/trace/calls")]) + ["/image"]


def children():
    """Of this thread, with those it took over."""
    with open("/proc/thread-self/children") as file:
        return {int(pid) for pid in file.read().split()}


def childless():
    """The kernel's own answer. The list in /proc may miss one while others end."""
    try:
        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        return False
    except ChildProcessError:
        return True


def threads():
    return len(os.listdir("/proc/self/task"))


def die_with_parent():
    """SIGKILL for this process as soon as the one that started it ends."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, ctypes.c_ulong(signal.SIGKILL), 0, 0, 0):
        raise OSError(ctypes.get_errno(), "prctl")


def subreaper(on=None):
    """Whether this process is handed what is orphaned below it. Changes that if told to, and returns what it was."""
    libc, was = ctypes.CDLL(None, use_errno=True), ctypes.c_int()
    if libc.prctl(37, ctypes.byref(was), 0, 0, 0) or on is not None and libc.prctl(36, ctypes.c_ulong(on), 0, 0, 0):
        raise OSError(ctypes.get_errno(), "prctl")
    return was.value


def state(fd, events=select.POLLIN, patience=0):
    """What poll says about a descriptor now, or as soon as there is something to say. The end of the other side it
    mentions unasked. `patience` is in seconds."""
    poll = select.poll()
    poll.register(fd, events)
    return dict(poll.poll(1000 * patience)).get(fd, 0)


def unread(pipe):
    """The bytes that are in a pipe. Both of its ends know."""
    return int.from_bytes(fcntl.ioctl(pipe, termios.FIONREAD, bytes(4)), sys.byteorder)


class Halt(Exception):
    """Ends the request. `verdict` is a key of STATUS."""

    def __init__(self, verdict, **first):
        super().__init__(verdict)
        self.verdict, self.first = verdict, first


class Folder:
    """A directory by its descriptor. It stays the same one if it is moved, or if another one gets its name."""

    def __init__(self, path, fd=None):
        self.path = os.path.abspath(path)
        self.fd = os.open("." if fd is not None else path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=fd)
        self.placed = set()  # names that have appeared here
        self.untidy = []  # what went wrong when it no longer mattered to the file

    def __enter__(self):
        return self

    def __exit__(self, *_):
        fd, self.fd = self.fd, None
        if fd is not None:
            os.close(fd)

    def moved(self):
        try:
            return not os.path.samestat(os.stat(self.path), os.fstat(self.fd))
        except OSError:
            return True

    def has(self, name, fd=None):
        """Whether there is anything of that name, or if `fd` is given, whether it is that file."""
        try:
            there = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return fd is None or os.path.samestat(there, os.fstat(fd))

    def put(self, name, data, last_look=lambda: None):
        """Make a whole file appear at once. link() never replaces one. `placed` says whether it did appear, even if
        something ends this between the link and the next statement. What fails after that goes to `untidy`."""
        part = f".{name}.{os.urandom(8).hex()}.part"
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o666, dir_fd=self.fd)
        try:
            with open(fd, "wb", closefd=False) as file:
                file.write(data)
            os.fsync(fd)
            last_look()
            os.link(part, name, src_dir_fd=self.fd, dst_dir_fd=self.fd, follow_symlinks=False)
            self.placed.add(name)
        finally:
            with contextlib.suppress(OSError):
                if self.has(name, fd):
                    self.placed.add(name)
            os.close(fd)
            self.tidy(os.unlink, part, dir_fd=self.fd)
        self.tidy(os.fsync, self.fd)  # so that the name survives a power cut too

    def tidy(self, step, *args, **kwargs):
        try:
            step(*args, **kwargs)
        except OSError as error:
            self.untidy.append(f"{step.__name__}: {error}")


class Lookout:
    """Dates what the parent sees for itself, the end of a process and a stop. A thread of its own waits for them, so the
    date is right even if the parent was busy or asleep. Only if all of this process was, it is too late. What is watched
    stays open until `close`, so that no number stands for two things."""

    def __init__(self, held):
        """`held` takes everything down again, the thread first."""
        self.seen = {}
        self.epoll = held.enter_context(select.epoll())
        self.bell = os.eventfd(0, os.EFD_CLOEXEC | os.EFD_NONBLOCK)
        held.callback(os.close, self.bell)
        self.watch(self.bell)
        self.thread = threading.Thread(target=self.look, daemon=True)
        before = signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())  # the thread keeps this, so it never gets a signal
        try:
            self.thread.start()
            held.callback(self.end)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, before)

    def look(self):
        while self.bell not in self.seen:
            for fd, _ in self.epoll.poll():
                self.since(fd)

    def watch(self, fd):
        try:
            self.epoll.register(fd, select.EPOLLIN | select.EPOLLONESHOT)
        except PermissionError:  # an ordinary file can always be read
            self.since(fd)

    def since(self, fd):
        """When this was first seen to be ready, which is now if nobody has noticed yet."""
        return self.seen.setdefault(fd, now())

    def end(self):
        os.eventfd_write(self.bell, 1)
        self.thread.join()


class Child:
    """One process in its box, and its pipes. Nothing here waits for it."""

    def __init__(self, command):
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, env={}, bufsize=0)
        try:
            self.ended_fd = os.pidfd_open(self.process.pid)
        except BaseException:
            with self.process:  # closes the pipes and waits
                self.process.kill()
            raise
        self.stdin, self.stderr = self.process.stdin.fileno(), self.process.stderr.fileno()
        self.text = {self.process.stdout.fileno(): b"", self.stderr: b""}
        for fd in (self.stdin, *self.text):
            os.set_blocking(fd, False)
        self.open = set(self.text)
        self.unsent = b""
        self.code, self.ended, self.signalled = None, None, False

    def gone(self):
        """The process has been waited for and nothing holds its pipes any more, so its namespace is empty."""
        return self.code is not None and not self.open

    def killed(self):
        """By us. One that ended by itself just before has the status to show for it."""
        return self.signalled and self.code in (None, -signal.SIGKILL)

    def files(self):
        return self.open | ({self.ended_fd} if self.code is None else set())

    def write(self, line):
        """As much as fits now, and the rest whenever there is room."""
        self.unsent += json.dumps(line).encode() + b"\n"
        self.flush()

    def flush(self):
        try:
            self.unsent = self.unsent[os.write(self.stdin, self.unsent):]
        except BlockingIOError:
            pass
        except OSError:  # nobody reads, and the end of the process says more than this
            self.unsent = b""

    def hang_up(self):
        self.unsent, self.stdin = b"", None
        self.process.stdin.close()

    def read(self, fd):
        """One bounded read, so that a process that never stops writing cannot hold up the clock or the other one.
        Returns the complete lines, which matter for stdout only. One that is too long or cut off is never a line, even if
        what came makes sense, and an empty one stands for it."""
        try:
            data = os.read(fd, MAX_LINE)
        except BlockingIOError:
            return []
        if not data:
            self.open.discard(fd)
        if fd == self.stderr:
            self.text[fd] = (self.text[fd] + data)[:MAX_LINE]
            return []
        *lines, rest = (self.text[fd] + data).split(b"\n")
        if rest and (len(rest) > MAX_LINE or not data):
            rest = b""
            lines.append(b"")
        self.text[fd] = rest
        return [line if len(line) <= MAX_LINE else b"" for line in lines]

    def last_words(self, fd):
        """All that the process itself can have written, now that it has ended. Others may hold the pipe and write on."""
        lines = []
        for _ in range(unread(fd) // MAX_LINE + 2):
            if fd in self.open:
                lines += self.read(fd)
        return lines

    def errors(self):
        return self.text[self.stderr].decode("ascii", "backslashreplace")

    def kill(self):
        """The box and with it all of its namespace."""
        if self.code is None:
            signal.pidfd_send_signal(self.ended_fd, signal.SIGKILL)
            self.signalled = True

    def close(self):
        """However often, each number is closed once. Right after that it may be somebody else's."""
        self.hang_up()
        self.open.clear()
        self.process.stdout.close()
        self.process.stderr.close()
        fd, self.ended_fd = self.ended_fd, None
        if fd is not None:
            os.close(fd)


class Side(Child):
    """One worker process and what it has said."""

    def __init__(self, half, command):
        self.half, self.die = half, half["die"]
        self.said = now()  # its latest word cannot be older
        super().__init__(command)
        self.ready = self.done = self.cleanup = None
        self.ordered = False  # it has GO, and so may have launched
        self.troubled = False
        self.liar = False  # it broke the protocol, so nothing more of it is read

    def hungry(self):
        """Not all of the request has been taken yet."""
        return bool(self.unsent) or self.stdin is not None and unread(self.stdin) > 0

    def unfit(self):
        """Why this one could not use a GO, or nothing. A parent sees the process that it started and the pipes. What
        happens inside of a box shows here only once the box has ended."""
        out = self.process.stdout.fileno()
        if self.code is not None or state(self.ended_fd) or self.stdin is None or state(self.stdin, select.POLLOUT) & (select.POLLERR | select.POLLNVAL):
            return "gone before GO"
        if self.hungry():
            return "GO would come before the end of the request"
        if out not in self.open or self.text[out] or state(out):  # a line that has only begun counts too
            return "READY was not its last word before GO"
        return None

    def order(self, kind, run):
        """GO or ABORT, now or never. The line is shorter than PIPE_BUF, so it goes whole or not at all."""
        if self.unsent or self.stdin is None:
            return False
        line, at = json.dumps({"kind": kind, "run": run, "die": self.die}).encode() + b"\n", now()
        self.ordered = kind == "GO"  # said first, so that no GO is out without it, whatever ends this function
        try:
            sent = os.write(self.stdin, line) == len(line)
        except OSError:
            sent = False
        if kind == "GO":
            self.ordered = sent
        if self.ordered:
            self.said = at  # whatever it says from now on, it says after GO
        return sent


class Run:
    """One request, once. `stop` is a file that becomes readable when the caller wants to stop, or several with what each
    of them means. It is only looked at, never read or closed. `out` is a path or a Folder. `tap` sees every event.

    It ends every process that turns up below this one, so it refuses to start next to another thread or child. `apart`
    is for a caller that has those. Between the start and the end of `go` this process adopts orphans, and SIGTERM, SIGINT
    and SIGHUP wait while it cleans up. After that everything is as it was."""

    def __init__(self, request, limit, out, commands, stop=None, tap=None, planner=None):
        self.request, self.limit, self.out, self.commands, self.tap = request, limit, out, commands, tap
        self.stop = stop if isinstance(stop, dict) else {} if stop is None else {stop: "told to stop"}
        self.program = planner  # the command of another planner than Blood's
        self.run = os.urandom(16).hex()  # no earlier line or result can carry this
        self.events, self.sides, self.planners, self.faults, self.wishes = [], [], [], [], []
        self.phase, self.blank, self.result, self.error, self.record = "Check", b"", None, None, None
        self.ending = self.used = False

    def claim(self, held):
        """Take what a request needs. `held` gives it all back in the opposite order, whatever happens."""
        if self.used:
            raise RuntimeError("a request runs once")
        end = now() + SECOND // 10
        while threads() > 1 and now() < end:
            time.sleep(0.001)  # one that has been joined can take a moment to go
        if threads() > 1 or not childless():
            raise RuntimeError("this process has another thread or a child, which a request could take for its own. Use apart()")
        if signal.getsignal(signal.SIGCHLD) is not signal.SIG_DFL:
            raise RuntimeError("somebody else hears of the end of a child here")
        self.used = True
        held.callback(signal.pthread_sigmask, signal.SIG_SETMASK, signal.pthread_sigmask(signal.SIG_BLOCK, ()))
        held.callback(subreaper, subreaper(True))
        self.folder = self.out if isinstance(self.out, Folder) else held.enter_context(Folder(self.out))
        self.timer = os.timerfd_create(time.CLOCK_BOOTTIME, flags=os.TFD_NONBLOCK | os.TFD_CLOEXEC)
        held.callback(os.close, self.timer)
        held.callback(lambda: [child.close() for child in self.crew()])
        stops, self.stop = self.stop, {}
        for fd, why in stops.items():
            mine = os.dup(fd)
            held.callback(os.close, mine)
            self.stop[mine] = why
        self.lookout = Lookout(held)
        for fd in self.stop:
            self.lookout.watch(fd)
        held.callback(lambda: self.record or self.finish())
        self.until = now() + self.limit
        self.note("armed", limit=self.limit)

    def note(self, event, **facts):
        self.events.append({"event": event, "t": now(), **facts})
        if self.tap:
            try:
                self.tap(self.events[-1])
            except (BaseException if self.ending else Exception) as error:  # whoever listens has no say in what happens
                self.tap = None
                self.events.append({"event": "nobody listens", "t": now(), "why": repr(error)[:200]})

    def crew(self):
        return [*self.sides, *self.planners]

    # --- What the workers say

    def blame(self, die, step, cause, at=None):
        self.faults.append({"die": die, "step": step, "cause": cause, "t": now() if at is None else at})

    def hear(self, side, raw):
        """Take one line of a worker. What does not fit this run, this die and this moment is a fault, and nothing
        after it is believed."""
        def refuse(why):
            self.blame(side.die, "Protocol", why)
            side.liar = True
        if side.liar:
            return
        try:
            line = json.loads(raw.decode("ascii"), object_pairs_hook=once)
            kind = line.pop("kind")
            run, die = line.pop("run"), line.pop("die")
            if not fits(line, SHAPES[kind]):
                return refuse(f"malformed {kind}")
        except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
            return refuse("malformed line")
        if run != self.run:
            return refuse(f"{kind} of another run")
        if type(die) is not int or die != side.die:
            return refuse(f"{kind} of another die")
        if side.done or side.cleanup:
            return refuse(f"{kind} after {'DONE' if side.done else 'FAULT'}")
        if side.troubled and kind != "FAULT":
            return refuse(f"{kind} after TROUBLE")
        if side.ready and kind == "READY":
            return refuse("READY twice")
        # The first fault is found by these times. This clock is ours too, so a time has to lie between now and the line
        # before, or the GO if that came later.
        if not side.said <= line["at"] <= now():
            return refuse(f"{kind} with an impossible time")
        side.said = line["at"]
        if kind == "READY":
            if not line["simulated"]:
                return refuse("not the fake library")
            if not is_address(line["pci"]):
                return refuse("READY without a PCI address")
            if line["checked"] != 9 * side.half["lanes"] + GUARDS:
                return refuse("READY, but not everything was read back")
            if side.hungry():
                return refuse("READY before the end of the request")
            side.ready = line
            self.note("ready", die=die, pci=line["pci"], digest=line["digest"], checked=line["checked"], said=line["at"])
        elif kind == "DONE":
            if not side.ordered:
                return refuse("DONE before GO")
            if (line["from"], line["lanes"]) != (side.half["from"], side.half["lanes"]):
                return refuse("DONE for other lanes")
            side.done = line
            self.note("discarded" if self.ending else "done", die=die, said=line["at"])
        elif kind == "TROUBLE":
            side.troubled = True
            self.blame(die, line["step"], line["cause"], line["at"])
        else:
            if not all(type(step) is str for step in line["cleanup"]):
                return refuse("malformed FAULT")
            side.cleanup = {"cleanup": line["cleanup"], "quarantined": line["quarantined"]}  # worth knowing in any case
            if not side.troubled:
                refuse("FAULT before TROUBLE")

    def pump(self, deadline, watch=True):
        """Wait for news until the deadline and take all of it in. Returns False once the deadline has passed. With
        `watch`, a fault, a stop and the request's own deadline end the request."""
        poll = select.poll()
        os.timerfd_settime_ns(self.timer, flags=os.TFD_TIMER_ABSTIME, initial=max(deadline, 1))
        poll.register(self.timer, select.POLLIN)
        for fd in self.stop if watch else ():
            poll.register(fd, select.POLLIN)
        for child in self.crew():
            for fd in child.files():
                poll.register(fd, select.POLLIN)
            if child.unsent:
                poll.register(child.stdin, select.POLLOUT)
        news = {fd for fd, _ in poll.poll()}
        for child in self.crew():
            if child.unsent and child.stdin in news:
                child.flush()
            listen = child.read
            if child.code is None and child.ended_fd in news:
                child.ended, child.code = self.lookout.since(child.ended_fd), child.process.wait()
                news |= child.open
                listen = child.last_words
                if child not in self.planners:
                    self.note("exit", die=child.die, status=child.code, seen=child.ended)
            for fd in news & child.open:
                for raw in listen(fd):
                    if child in self.planners:
                        child.answer.append(raw)
                    else:
                        self.hear(child, raw)
        # Everything that an ended worker said has been heard now, even if somebody else still holds its pipes.
        for side in self.sides:
            if side.code is not None and not side.killed() and (side.code or not side.done) and not any(f["die"] == side.die for f in self.faults):
                self.blame(side.die, "Exit", f"status {side.code} {'after' if side.done else 'without'} DONE", side.ended)
        if watch:
            self.may()
        return now() < deadline

    def waiting(self):
        return [side.die for side in self.sides if not (side.ready if self.phase == "Prepare" else side.done and side.gone())]

    def causes(self, step, waiting):
        """All that speaks against a result by now, the earliest first. The deadline is known exactly and a worker dates its
        own faults. A stop or an exit counts from when it was first seen, and what the parent finds wrong, from then."""
        found = [("refused", fault) for fault in self.faults]
        for why, at in [*self.wishes, *((why, self.lookout.since(fd)) for fd, why in self.stop.items() if state(fd))]:
            found.append(("stopped", {"die": None, "step": step, "cause": why, "t": at, "waiting": waiting}))
        if now() >= self.until:  # wins a tie, since from then on it is too late
            found.insert(0, ("late", {"die": None, "step": step, "cause": "deadline", "t": self.until, "waiting": waiting}))
        return sorted(found, key=lambda cause: cause[1]["t"])

    def may(self):
        """Comes last before anything that cannot be taken back."""
        for verdict, first in self.causes(self.phase, self.waiting())[:1]:
            raise Halt(verdict, **first)

    def need(self, condition, step, cause, die=None, at=None):
        if not condition:
            self.blame(die, step, cause, at)
            raise Halt("refused", **self.faults[-1])

    def lost(self, side):
        """The date for what is wrong with a worker before its GO: when its end was first seen, or now if it still runs."""
        return self.lookout.since(side.ended_fd) if state(side.ended_fd) else now()

    # --- The request

    def start(self, kind, *args):
        """A new process, known to `crew` and dated by the lookout from its first moment."""
        child = kind(*args)
        (self.planners if kind is Child else self.sides).append(child)
        self.lookout.watch(child.ended_fd)
        return child

    def plan(self, verb, question, lines, shape):
        """Ask the Blood planner. It has no driver library. While it thinks, the stop and the clock count as always."""
        self.may()
        planner = self.start(Child, [*(self.program or box(BUILD / "plan")), verb])
        planner.answer = []
        planner.write(question)
        while not planner.gone():
            self.pump(self.until)
            self.need(len(planner.answer) <= lines, self.phase, "the planner says too much")
        self.need(planner.code == 0, self.phase, planner.errors().strip()[:200])
        try:
            answer = [json.loads(raw.decode("ascii"), object_pairs_hook=once) for raw in planner.answer]
        except (ValueError, RecursionError):
            answer = []
        self.need(len(answer) == lines and all(type(line) is dict and fits(line, shape) for line in answer), self.phase, "a malformed plan")
        return answer

    def staged(self, half):
        """What lies on a die before its launch, taken from the request and not from what the planner sent on."""
        q, x = bytes.fromhex(self.request["q"]), bytes.fromhex(self.request["x"])
        start, end = half["from"], half["from"] + half["lanes"]
        return q[start:end], x[4 * start:4 * end], self.blank[4 * start:4 * end]

    def work(self):
        self.need(not self.folder.has(RESULT), "Check", "there is a result already")
        self.phase = "Split"
        halves = self.plan("split", self.request, 2, HALF)
        total = len(self.request["q"]) // 2
        self.need([half["die"] for half in halves] == [0, 1] and halves[0]["from"] == 0
                  and halves[1]["from"] == halves[0]["lanes"] and sum(half["lanes"] for half in halves) == total,
                  "Split", "the halves do not cover the request")
        self.note("split", lanes=[half["lanes"] for half in halves])

        # What cannot be checked afterwards is not run at all.
        self.phase = "Reference"
        try:
            want = reference(self.request)
        except ValueError as error:
            self.need(False, "Reference", f"the oracle cannot check this: {error}")
        self.blank = unlike(want)

        self.phase = "Prepare"
        for half in halves:
            self.may()
            self.start(Side, half, self.commands[half["die"]])
            self.note("started", die=half["die"])
        for side in self.sides:
            side.write({"kind": "PREPARE", "run": self.run, "until": self.until, "blank": self.staged(side.half)[2].hex(), "half": side.half})
        self.note("prepare")
        while not all(side.ready for side in self.sides):
            self.pump(self.until)

        self.phase = "Barrier"
        for side in self.sides:
            right = hashlib.sha256(b"".join(self.staged(side.half))).hexdigest()
            self.need(side.ready["digest"] == right, "Barrier", "other bytes are staged", side.die)
        first, second = (side.ready["pci"] for side in self.sides)
        self.need(first != second, "Barrier", f"both ordinals are the die at {first}")
        self.pump(now())
        self.note("go")
        for side in self.sides:
            # The last look, at both. Two writes are not one: what happens to die 1 between its last look and its own GO
            # leaves die 0 with a GO alone. The record says so.
            self.pump(now())
            for other in self.sides:
                why = None if other.ordered else other.unfit()
                self.need(not why, "Barrier", why, other.die, self.lost(other))
            self.need(side.order("GO", self.run), "Barrier", "gone before GO", side.die, self.lost(side))
            self.note("ordered", die=side.die)

        self.phase = "Run"
        while not all(side.done and side.gone() for side in self.sides):
            self.pump(self.until)  # an exit status other than 0 is a fault

        self.phase = "Join"
        done = [{"kind": "DONE", "run": self.run, "die": side.die, **side.done} for side in self.sides]
        try:
            joined = bytes.fromhex(self.plan("join", {"run": self.run, "plan": halves, "done": done}, 1, {"out": str})[0]["out"])
        except ValueError:
            self.need(False, "Join", "the planner's result is not hex")
        self.phase = "Oracle"
        verdict = compare(want, joined)
        self.note("compared", **verdict, bytes=len(want), replaced=sum(old != new for old, new in zip(self.blank, joined)))
        self.need(not verdict["wrong_bits"], "Oracle", f"{verdict['wrong_bits']} wrong bits, first in lane {verdict['first_wrong_lane']}")
        self.phase = "Publish"
        self.clear()
        self.publish(joined)

    def clear(self):
        """Nothing of this request may still run when its result appears."""
        end = now() + SLACK
        while left := self.sweep():
            if now() >= end:
                raise Halt("stuck", die=None, step=self.phase, cause=f"{left} processes cannot be killed", t=now(), waiting=[])
            self.pump(min(end, now() + TICK))

    def publish(self, data):
        """The only place a result leaves. The last look at the stop and the clock comes after the write, which can take
        longer than everything before it. From the link on the verdict stands."""
        try:
            self.folder.put(RESULT, data, self.may)
        except FileExistsError:
            self.need(False, "Publish", "there is a result already")
        finally:
            if RESULT in self.folder.placed:
                self.result = {"file": RESULT, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        self.note("published", **self.result)

    # --- The end

    def wind_down(self):
        """End every process. A worker that has not started its kernel is told to stop. After GO nobody can take a
        launch back, so that one gets GRACE to finish. Whoever is still there then is killed with all of its namespace."""
        self.ending = True
        for side in self.sides:
            if side.code is None and not side.ordered:
                side.order("ABORT", self.run)
            side.hang_up()
        end = now() + GRACE
        while not all(side.gone() for side in self.sides) and self.pump(end, watch=False):
            pass
        self.finish()

    def finish(self):
        """Kill what is left, a planner too, and give the kernel SLACK to be done with it."""
        for child in self.crew():
            if child.code is None and not child.signalled:
                child.kill()
                if child not in self.planners:
                    self.note("killed", die=child.die)
        end = now() + SLACK
        while (self.sweep() or not all(child.gone() for child in self.crew())) and now() < end:
            self.pump(min(end, now() + TICK), watch=False)

    def sweep(self):
        """End what killed boxes left behind, and count what is still there. A bwrap that is killed while it starts
        leaves the first process of its namespace waiting for it for ever, --die-with-parent or not. The kernel hands
        that process to us. `claim` saw to it that nobody else's can be among them."""
        ours = {child.process.pid for child in self.crew() if child.code is None}
        for pid in children() - ours:
            os.kill(pid, signal.SIGKILL)  # nobody else gets its number before we have waited for it
            os.waitpid(pid, os.WNOHANG)
        return len(children() - ours) or int(not ours and not childless())

    def go(self):
        """Do it all. Returns the record. Only what is not an Exception, such as KeyboardInterrupt, passes through, after the
        same cleaning up. The record is in `record` then."""
        with contextlib.ExitStack() as held:
            try:
                self.claim(held)
            except OSError as error:
                raise RuntimeError(f"no request can start here: {error}") from error
            halt = cancelled = None
            try:
                self.work()
            except Halt as error:
                halt = error
            except Exception as error:  # a program that is not there, a full disk, or a mistake in this file
                self.error = traceback.format_exc()
                self.blame(None, self.phase, f"{type(error).__name__}: {error}"[:200])
                halt = Halt("refused", **self.faults[-1])
            except BaseException as error:
                cancelled = error
                self.wishes.append((type(error).__name__, now()))
                halt = Halt("stopped", die=None, step=self.phase, cause=type(error).__name__)
            signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
            step, waiting = self.phase, self.waiting()
            if halt:
                self.note("halt", verdict=halt.verdict, **{key: halt.first[key] for key in ("die", "step", "cause")})
            self.wind_down()
            self.record = self.settle(halt, step, waiting)
        if cancelled:
            raise cancelled
        return self.record

    def settle(self, halt, step, waiting):
        """The verdict, now that everybody has been heard to the end. What happened first counts, and not what was read or
        noticed first. A result that has appeared stands."""
        stuck = [getattr(child, "die", "planner") for child in self.crew() if not child.gone()]
        strays = self.sweep()
        verdict, first = "published", None
        if not self.result:
            verdict, first = (self.causes(step, waiting) or [(halt.verdict, halt.first)])[0]
            if halt.verdict == "stuck":
                verdict, first = halt.verdict, halt.first
            if stuck or strays:
                verdict = "stuck"
        self.note("over", verdict=verdict, stuck=stuck, strays=strays)
        return {
            "simulated": True, "driver": "fake libcuda.so.1, no GPU", "run": self.run, "entry": self.request["entry"],
            "until": self.until, "verdict": verdict, "first": first, "result": self.result,
            "later": sorted((fault for fault in self.faults if fault is not first), key=lambda fault: fault["t"]),
            "go": ("none", "partial", "both")[sum(side.ordered for side in self.sides)],
            "dies": [{"die": side.die, "from": side.half["from"], "lanes": side.half["lanes"], "ready": side.ready and
                      {key: side.ready[key] for key in ("pci", "digest", "checked")}, "go": side.ordered,
                      "done": bool(side.done), "exit": side.code, "killed": side.killed(), "cleanup": side.cleanup,
                      "stderr": side.errors()[:500]}
                     for side in self.sides],
            "moved": self.folder.moved(), "untidy": self.folder.untidy, "error": self.error, "events": self.events,
        }


def apart(request, limit, out, commands, stop=None, planner=None):
    """`Run` for a caller that has children, threads or anything else to lose. A new process does it all, writes
    OUT/record.json and ends. It is the first of a PID namespace of its own, so however it ends, the kernel ends
    everything below it. The caller only waits for the one process that holds this namespace: none of its own is looked
    at, and it adopts nobody. If the caller ends, or an exception ends this function, KeyboardInterrupt too, the request
    is stopped and cleaned up. Returns the record."""
    with contextlib.ExitStack() as held:
        def high(fd):
            """The same file under a number that is not 0, 1 or 2. Those are taken in the new process."""
            fd = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 3)
            held.callback(os.close, fd)
            return fd
        stop = None if stop is None else high(stop)
        folder = held.enter_context(Folder(out))
        place = high(folder.fd)
        job, said = (held.enter_context(open(os.memfd_create(name), "w+b")) for name in ("job", "record"))
        alive, lifeline = os.pipe2(os.O_CLOEXEC)  # nobody ever writes. Its end is the message
        held.callback(os.close, alive)
        lifeline = held.enter_context(open(lifeline, "wb", buffering=0))
        alive = high(alive)
        job.write(json.dumps({
            "request": request, "limit": limit, "path": folder.path, "folder": place, "alive": alive, "stop": stop,
            "commands": [[*map(str, command)] for command in commands], "planner": planner and [*map(str, planner)]}).encode())
        job.seek(0)
        space = ["/usr/bin/bwrap", "--dev-bind", "/", "/", "--unshare-pid", "--as-pid-1", "--proc", "/proc", "--"]
        # bwrap keeps this mask, so that a signal to all of a service reaches `serve`, which can clean up, and not bwrap.
        before = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        held.callback(signal.pthread_sigmask, signal.SIG_SETMASK, before)
        with subprocess.Popen([*space, sys.executable, "-IBS", os.path.abspath(__file__), "-"], stdin=job, stdout=said, env={}, start_new_session=True,
                              pass_fds=[fd for fd in (place, alive, stop) if fd is not None]) as process:
            try:
                signal.pthread_sigmask(signal.SIG_SETMASK, before)
                ended = os.pidfd_open(process.pid)
                held.callback(os.close, ended)
                # Not `wait`, which holds a KeyboardInterrupt back for a while. The request would go on until then.
                state(ended, patience=limit / SECOND + 10)
            finally:
                lifeline.close()
                try:
                    process.wait((GRACE + 3 * SLACK) / SECOND)
                except subprocess.TimeoutExpired:
                    process.kill()  # `serve` dies with it, and so everything else
        said.seek(0)
        try:
            return json.loads(said.read())
        except ValueError:
            raise RuntimeError(f"the request's process ended with status {process.returncode} and without a record") from None


def once(pairs):
    """For json.loads: an object that names a key twice says two things."""
    line = dict(pairs)
    if len(line) != len(pairs):
        raise ValueError
    return line


def fits(line, shape):
    return set(line) == set(shape) and all(type(line[key]) is shape[key] for key in shape)


def is_address(text):
    """DOMAIN:BUS:DEVICE as wire.blood writes it. There is one way to write each, so equal dies have equal texts."""
    parts = re.fullmatch(r"(0|[1-9][0-9]{0,9}):(0|[1-9][0-9]{0,2}):(0|[1-9][0-9]?)", text, re.ASCII)
    return bool(parts) and int(parts[1]) < 1 << 31 and int(parts[2]) < 256 and int(parts[3]) < 32


def reference(request):
    """What the CPU oracle says. It is given the request as it came, and has seen neither the halves nor a worker."""
    scale, = struct.unpack("<f", struct.pack("<I", request["scale"]))
    return expected(request["entry"], bytes.fromhex(request["q"]), scale, bytes.fromhex(request["x"]))


def unlike(want):
    """What the output holds before the launch. Each byte differs from the right one in two to six bits, and so does its
    opposite, over which a worker copies the output back. So nothing that the kernel or a copy leaves out can look right, or
    like a single wrong bit. That is all it tells a worker about the answer. It is new for every request."""
    noise = bytes(n for n in range(256) if 1 < n.bit_count() < 7)
    return bytes(right ^ noise[at % len(noise)] for right, at in zip(want, os.urandom(len(want))))


def compare(want, joined):
    """Every bit of every FP32 value. +0 and -0 differ here, and so do two NaNs."""
    lanes = len(want) // 4
    if len(joined) != len(want):
        return {"lanes": lanes, "bits": 0, "wrong_bits": 32 * lanes, "first_wrong_lane": 0}
    wrong = int.from_bytes(joined, "little") ^ int.from_bytes(want, "little")
    first = ((wrong & -wrong).bit_length() - 1) // 32 if wrong else None
    return {"lanes": lanes, "bits": 32 * lanes, "wrong_bits": wrong.bit_count(), "first_wrong_lane": first}


def frozen(entry):
    """The frozen 513-lane request for one of the four kernels."""
    return {"entry": entry, **json.loads((LAB / "request.json").read_text())}


def heed():
    """A file that becomes readable with the first SIGTERM, SIGINT or SIGHUP, at once and without an exception anywhere. For
    a program that ends soon, since nothing takes this back. What was ignored before still is."""
    stop, told = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    signal.set_wakeup_fd(told, warn_on_full_buffer=False)
    for number in SIGNALS:
        if signal.getsignal(number) is not signal.SIG_IGN:
            signal.signal(number, lambda *_: None)
    return stop


def say(stream, text):
    """To whoever still reads. If the stream was closed when this program started, its number may be another file by now."""
    if stream is not None:
        with contextlib.suppress(OSError):
            os.write(stream.fileno(), text.encode())


def conclude(folder, record):
    """Write the record, whole and once. By now the verdict stands, and a full disk cannot change the exit status."""
    try:
        folder.put(RECORD, (json.dumps(record, indent=1) + "\n").encode())
    except OSError as error:
        say(sys.stderr, f"{record['verdict']}, but without a new {RECORD}: {error}\n")
    return STATUS[record["verdict"]]


def serve():
    """The other side of `apart`, as PID 1 of its namespace. bwrap's --die-with-parent would also tie bwrap to the caller,
    and a caller that ends is to leave a record."""
    die_with_parent()
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)  # an ignored signal is inherited, and so is a blocked one
    signal.pthread_sigmask(signal.SIG_SETMASK, ())
    job = json.loads(sys.stdin.buffer.read())
    stop = {heed(): "told to stop", job["alive"]: "the caller is gone"} | ({} if job["stop"] is None else {job["stop"]: "told to stop"})
    for fd in (*stop, job["folder"]):
        os.set_inheritable(fd, False)
    with Folder(job["path"], job["folder"]) as folder:
        record = Run(job["request"], job["limit"], folder, job["commands"], stop, planner=job["planner"]).go()
        status = conclude(folder, record)
    with open(sys.stdout.fileno(), "wb", closefd=False) as said:
        said.write(json.dumps(record).encode())
    return status


def main(args):
    if args == ["-"]:
        return serve()
    with contextlib.ExitStack() as held:
        try:
            entry, limit, out = args
            limit = round(float(limit) * SECOND)
            folder = held.enter_context(Folder(out))
            if entry not in ENTRIES or not 0 < limit <= 60 * SECOND or os.listdir(folder.fd):
                raise ValueError
        except (ValueError, OverflowError, OSError):
            print(__doc__, file=sys.stderr)
            return 64
        stop, commands = heed(), []
        for die in (0, 1):
            os.mkdir(f"die{die}", dir_fd=folder.fd)
            commands.append(worker(die, Path(out, f"die{die}"), entry=entry, env=[(k, v) for k, v in os.environ.items() if k.startswith("FAKE_CUDA_")]))
        try:
            record = Run(frozen(entry), limit, folder, commands, stop).go()
        except RuntimeError as error:
            say(sys.stderr, f"nothing was started: {error}\n")
            return 64
        status = conclude(folder, record)
        first = record["first"]
        say(sys.stdout, f"{record['verdict']} {entry} simulated" + (f": {first['step']}, {first['cause']}, die {first['die']}" if first else f" {record['result']['sha256']}") + "\n")
        return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
