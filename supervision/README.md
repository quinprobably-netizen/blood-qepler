# Supervision

A guard that owns one worker and stops it on telemetry, time or its own death, and a drill that shows this on this machine. The workers are dummies and every sensor value is made up. Nothing here starts a launcher, loads a driver or contacts a card, and no result is an approval.

- [guard.py](guard.py) owns one command from before its launch until every process it started is gone. It knows nothing about sessions, drivers or [the runtime](../runtime/README.md), and not where its telemetry comes from.
- [synthetic.py](synthetic.py) writes made-up rows for two dies as a process of its own. When its plan runs out the stream ends, which stops the worker.
- [drill.py](drill.py) starts guards with dummy workers, sends the signals and records what the kernel shows. It trusts neither the guard nor the worker for a result.
- [run.sh](run.sh) gives the drill an empty sandbox: own PID, network, mount, IPC and user namespaces, a private /dev, and only /usr and this folder, read-only. The drill is PID 1 there and refuses to start if anything is missing.

## Run

```sh
supervision/run.sh > events.jsonl            # about 20 s. Exit 0 if every case ended as expected
supervision/run.sh "telemetry: trip"         # some cases only. The verdict then says complete: false
supervision/check.sh guard [CONTROL...]      # controls of the guard, about 30 s
supervision/check.sh drill [TEST...]         # tests of the drill: verdict, isolation, cleanup, launch race
supervision/check.sh drill Judge             # only the verdict, on records written by hand. No drill, under a second
```

## Calling the guard

```sh
guard.py --events-fd 3 --telemetry-fd 4 LIMIT GRACE /absolute/command ARGUMENT... 3>events.jsonl 4< <(source)
```

Needs Linux 5.3 and Python 3.13. `LIMIT` and `GRACE` are seconds. With telemetry, `GRACE` is at most 0.2. The old call `guard.py LIMIT GRACE COMMAND` still works, without telemetry.

- **Each option takes a file of its own,** open for the right direction, and only once. 0, 1 and 2 are never such a file: stderr takes the events only if `--events-fd` is left out, and an explicit `--events-fd 2` is refused. So are events that nobody can read any more. All of that is exit 64, before anything starts.
- **`--events-fd`** takes the guard's JSON lines. The worker does not get this file, so its stderr stays complete and it can forge nothing. Telemetry requires it. Without it the events share stderr with the worker, which can then break or forge lines: never use that for evidence.
- **`--telemetry-fd`** is a pipe with one row per line: `[CLOCK_BOOTTIME ns, watts 0, watts 1, °C 0, °C 1]`. Nobody but the source may hold its write end, or its death goes unseen until the 500 ms are over.
- **Read the events while the guard runs, or send them to a file.** An event that cannot be written at once is lost. Then the guard never exits 0, and its last `error` says so if that can still be written. A write to a file can wait for its disk, so put the file where that is short. A stop is sent before anything about it is written.

| Exit | Meaning |
|---|---|
| 0 | The worker succeeded, left no process, and every event was written |
| 1 | One of these is false |
| 2 | Stopped, or not started because no good row came, or no good row covers the end |
| 3 | It cannot be killed |
| 64 | The arguments make no sense. Nothing was started. The usage goes to stderr if that can take it, never to stdout |

### What stops the worker

`stopping` has either `reading`, the row that reached a limit, or a `reason`:

| | Cause |
|---|---|
| `reading` | A row at or above 97 W on die 0, 111 W on die 1, 207 W together or 70 °C |
| `malformed` | Not five numbers, or a value below 1 or from 1000, or a line over 256 bytes |
| `clock` | A row that is not newer than the last one, or from the future |
| `gap` | Over 500 ms between two rows, or the newest is older than that |
| `ended` | The stream ended |
| `lease` | The keeper has not heard from the guard in time |
| `signal`, `limit` | SIGTERM or SIGINT to the guard. `LIMIT` is over |

The watts and degrees in `reading` are examples, chosen for one card and its cooling. Set your own before you run a card: `STOPS` and `STOP_BOTH` in [guard.py](guard.py), and the copy in [caller.py](caller.py) that the tests hold it to. The tests are written around these values. [Running a K80](../docs/book/running.md) says how to choose.

The worker starts only after a good row that is newer than `armed`. **The age of a row counts from its own time,** so delivery and the pause until the next row have to fit into the 500 ms together.

### When a clean end becomes valid

`stopped` with `exit: 0` is not the verdict yet.

1. After `stopped` the guard waits for the closing row, a good one that is not older than the moment when it saw the keeper gone.
2. Until then every cause above still counts, except `lease` and `limit`. The guard exits 2, and `stopping` comes after `stopped`, sometimes with an `error`. The worker's result is then complete and invalid.
3. The read that brings the closing row is the last one, and every whole row in it is judged. Then come `released` and exit 0. What the source sends later, its end, or a SIGTERM to the guard changes nothing any more.

So a caller that needs rows from before `armed` until after `released` has to keep its own copy of the stream. The `sample` events never reach that far. Without telemetry there is no closing row, and the guard exits right after `stopped`.

### Output

The worker writes to the guard's own stdout and stderr. The guard does not read, delay or withhold any of it.

| The guard promises | It does not promise |
|---|---|
| Exit 0 only if the worker ended by itself with 0 and left no process, no event was lost and, with telemetry, a good row covers the end | That the output is right or complete. It never sees it |
| After `released` nobody in the namespace is left to write | That there is no output after a stop. The worker can write until it is dead, `GRACE` included, and can leave half a result |
| It writes nothing to stdout itself, and with `--events-fd` nothing to stderr, except the usage at exit 64 or a Python traceback | Anything after its own death. There is no `released` then |

**So the caller withholds.** Send stdout to a private file or pipe, and pass it on only after exit 0 and the caller's own checks. Discard it after any other status, a signal included. If the guard was killed, wait until no process is left before you read that file.

### A worker that is a sandbox itself

**Give `bwrap` the option `--as-pid-1`.** Without it `bwrap` keeps a process of its own as PID 1 of the inner sandbox, which may still be ending when `bwrap` has already exited 0. The guard then finds a process that was left, says `left: true` and exits 1. That happened in about half of the clean runs of a dummy, and in none with the option. The guard does not wait for such a process, because it looks the same as a helper that was left behind.

The command is then PID 1 in there. It has to reap its own children, and a signal from inside that it does not handle has no effect on it. SIGTERM from the keeper ends the outer `bwrap`, so a trip has `exit: -15` and `left: true`, and the rest ends with the keeper.

### Events

Each has `event` and `t`, `CLOCK_BOOTTIME` in ns. Order them by `t`: two processes write them. These six have the fields that a caller reads and no others ([caller.py](caller.py)):

| Event | Fields | From |
|---|---|---|
| `armed` | `limit`, `grace` | Guard. Nothing runs yet |
| `started` | | Guard. The keeper exists |
| `launched` | `command` | Keeper, once it has seen that the exec worked. `t` is just before the worker existed |
| `stopping` | `reading`, or `reason` with `row` or `text` | Guard. `t` is just before it told the keeper, so everything the stop leads to is later. The keeper too if its lease or `LIMIT` is over |
| `stopped` | `exit`, `forced`, `left` | Keeper. `exit` is null if the worker had to be killed, and -15 if SIGTERM ended it |
| `released` | | Guard. The kernel has removed everything in the namespace |

`sample` (`row`) is a good row on which the guard has acted. If the same read also brought the row that stops, `t` is when they were read. The rest mean that something went wrong: `error` (`text`), `killing` when the keeper did not do its part, `stuck` when it cannot be killed. A record without `released` is incomplete.

**A trip is only what has one reason and one order.** The guard never tidies up a record that has neither:

| Record | What happened |
|---|---|
| Two `stopping` | Both reasons were real, such as a row at a limit and a keeper that woke up after its lease. Nobody can say which one stopped the worker |
| `error`: the keeper ended without stopping the worker | The worker ended by itself around the time of the decision, or never ran |
| `error`: events were lost | One of the missing ones may be a second reason |
| `stopping` after `stopped` | The worker was gone before, see above |

A caller has to refuse each of these, as a trip and as a finished run. One gap is left: a worker can end by itself in the microseconds between the keeper's last look and its SIGTERM. Then `exit` is its own status. So only `exit: -15` without `forced` counts as a trip.

## How the guard holds the worker

A parent-death signal on the worker is not enough. It does not cover a helper process, and it is lost if the guard dies first. Both happened in the drill. So the worker gets its own PID namespace, whose first process, the keeper, carries that signal and then checks a pipe that closes when the guard dies. When the keeper ends, the kernel ends the rest.

That pipe is also a lease. Each good row moves its end to 500 ms after the time in that row. The keeper stops the worker when the lease is over, and an expired lease cannot be extended. So a frozen guard, a hung read and a machine that slept all end the same way. Without telemetry the guard's clock extends the lease every 125 ms.

| Event | Worker gone after at most |
|---|---|
| Guard killed | what the kernel needs. Measured 3 to 70 ms |
| Trip | `GRACE`, plus 0.25 s if the keeper is frozen |
| Guard frozen, stream silent | 500 ms after the last row, plus `GRACE` |
| `LIMIT` | `GRACE`. If the keeper is frozen, the guard steps in 1 s after `LIMIT`, or 0.75 s plus `GRACE` if that is later, and then waits `GRACE` plus 0.25 s |

The worst sum, an old row and a frozen keeper, is 0.95 s. A caller allows 1 s (`MAX_STOP` in [caller.py](caller.py)).

All times and timers run on `CLOCK_BOOTTIME`, which counts while the machine sleeps. The guard acts first and writes its event afterwards, without waiting for a reader. It takes no signals from the worker: the keeper is PID 1 there and handles none.

There is no restart. Once the keeper is gone, the kernel refuses the guard another process in that namespace and another namespace. A service manager is outside this: its unit needs `Restart=no`.

## The drill

| Case | Must happen |
|---|---|
| Normal exit, helper left behind, worker killed | Guard exits 0, 1 and 1. |
| Guard killed: while the worker runs, while it is being stopped, with telemetry, and at 24 moments of the launch | Worker and helper are gone within 500 ms. Both ignore SIGTERM. |
| Guard told to stop, time limit | SIGTERM, 0.2 s of grace, then the end. Guard exits 2. |
| Guard frozen, with and without telemetry | The lease runs out. Gone within 1 s. |
| Telemetry: trip, silent, source killed | Gone within 1 s. Guard exits 2. |
| Keeper frozen | The guard kills it. |
| Controls: orphan, orphaned helper, reload, deaf to telemetry | The drill must find exactly this fault, then kill and reap what is left. |

In every case the sandbox must be empty afterwards, and no process may start after the event. `judge()` computes the verdict from the recorded lines alone, and missing evidence counts as a problem. A worker that is gone in time is not enough: guard and keeper must each have written exactly the events of that case, in order, with exactly their fields, with its one cause and the right end of the worker. An `error`, a `killing`, another reason or a second one fails the case, except where it is what the case rehearses.

`judge()` knows nothing of how the guard decides. It takes the events from the tables above, and compares what they claim with the drill's own times and with the rows that the drill ordered:

| Claim | Has to agree with |
|---|---|
| `reading` | The row at a limit that `synthetic.py` wrote after the signal. Without that row there is no trip, whatever the `reason` |
| `sample` | A row that `synthetic.py` wrote after `armed` and before the event, told by the guard |
| The rows together | At most 500 ms apart, from before `launched` until the signal, and then until the `reading`, the end of the stream or, for exit 0, a row after `stopped` |
| `gap`, `limit` | The newest row is 500 ms old. `LIMIT` is over |
| Any stop after a signal | It is later than the signal |
| `stopped` or `killing` after a stop | `GRACE` is over, since these workers ignore SIGTERM |

A line of the record that lacks a field is `damaged record`, and a message on any other socket is `unknown output`.

| Fact | Evidence |
|---|---|
| The guard was killed | `action` with signal 9, the running processes at that moment, then `reaped` with status -9 |
| The worker stopped | `empty` without `survivors`: PID 1 has no child left, so no process is left |
| Nothing started again | `last_pid`, the kernel's newest PID in the namespace, is the same in `action` and `empty`. A refused attempt counts too |
| Who said a word | `pid` in `said` comes from the kernel, not from the sender. `on` is the socket: `events`, which the worker does not get, or `words` |
| The stop was the rehearsed one | Each `sample` and the `reading` are rows that `synthetic.py` writes, and the `reading` is from after the signal |
| The guard's times are true | Each lies between the start of the case and the moment its message arrived, and none of guard, keeper and drill goes back in time |

`ms` runs from just before the signal until the drill saw an empty sandbox, so it is an upper bound, and it has to be within the time above without any allowance. If only a pause of the drill itself made a case late, that is `stalled` and no pass. Such a case is repeated up to twice, and every attempt stays in the record. A pause before the signal is not told apart: if the guard has finished by then, the case fails with `nothing to stop`.

`evidence` in the verdict holds the guard's own events and rows for the trip and for the death of a guard, with the times that the drill measured. It is marked `dummy processes` and `simulated`. It has no launcher, driver, log or release, so it can't stand for a run on a card.

## Limits

- **Dummies and made-up rows only.** Whether real sensors deliver a row every 500 ms, and a true one, is unknown.
- **The guard cannot tell a made-up row from a real one.** Whoever writes evidence has to say what the source was.
- **A real suspension was not tried.** Shown are a time namespace, the kernel's own report on the timers, and a keeper that wakes up after its lease.
- **A worker inside an uninterruptible driver call cannot be killed** until the call returns. Then the guard reports `stuck` and exits 3. No test covers that.
- **On a starved machine the guard stops a healthy worker.** Any pause over 500 ms counts as a loss, whoever caused it. A trip at such a moment can have two reasons and is then no evidence.
- **It holds a faulty worker, not a hostile one.** The worker runs as the same user and sees the same files.
- **The worker gets a /proc of its own,** because `bwrap` and others look themselves up there. Where the kernel refuses that mount, as in a container with a masked /proc, the keeper reports an `error` and nothing starts.
- **The real launcher is untested here,** including whether the NVIDIA 470 driver works for a worker in its own user and PID namespaces, where extra groups such as `video` become `nogroup`.
- **SIGTERM reaches the worker only,** not its helpers. They end with the keeper.
- Python must stay single-threaded in the guard: the kernel ties the death signal to the thread that started the keeper.
