# Running a Tesla K80 safely

Operating rules for running sustained or experimental compute on a dual-die Tesla K80 (GK210, `sm_37`), drawn from card measurements and hardware tests.

---

## Hardware realities of a K80 board

A stock Tesla K80 differs from consumer GPUs in four ways that directly affect safety:

1. **No onboard fan (passive card).** A stock K80 ships with a passive heatsink built for server chassis with high-static-pressure front-to-back airflow. It has no GPU fan of its own and reports `[N/A]` for fan RPM in `nvidia-smi` on a bare passive install; you must supply and monitor chassis or duct cooling separately.
2. **Two dies behind one PCIe 3.0 switch.** Each die has its own 12 GiB GDDR5 (~11.17 GiB usable with ECC enabled) and appears as a separate CUDA device, yet they share one board, one cooling path, and one PCIe switch. They do not fail independently: a bus drop or driver fault on one die can take down both dies together.
3. **Per-die thermal and power asymmetry.** Even under symmetric work across both dies, the two dies on a board often differ in both power and temperature. On our card, **with a workload loaded but idle, at P0 (562 / 2,505 MHz)**, die 0 drew 58–59 W at 54–58 °C while die 1 drew 72–73 W at 44–47 °C (measured on the card; a bare card in P8 idle draws far less). Why our two dies differed is a **guess** (airflow direction plausibly explains temperature, while silicon/board variance may drive the power gap; neither cause was measured). Never assume symmetric readings across dies.
4. **Software power caps reset on reboot.** Limits set with `nvidia-smi -pl` revert to the board default (150 W/die) after every restart unless persistence mode (`nvidia-smi -pm 1`) and a boot service re-apply them.

---

## Power and heat limits (ours vs how to choose yours)

**Our numbers below are a conservative choice for one machine with its own cooling and PSU — not a universal recommendation.** Another K80 with different ducting, ambient air, or silicon may need lower limits or safely support higher ones, and the hotter die can be swapped.

| Tier (one-host example) | Die 0 | Die 1 | Combined / Other | Why chosen on our host |
|---|---:|---:|---|---|
| Hardware power cap (`nvidia-smi -pl`) | 103 W | 117 W | Firmware-enforced in µs; resets on reboot | Conservative ceiling below the 150 W/die board rating |
| Hard guard cutoff (immediate kill) | 97 W | 111 W | 207 W total, 70 °C, 500 ms sensor gap | Stops runs with 6 W of headroom under our hardware caps |
| Soft stop / pacing margin | 92 W | 106 W | 67 °C; keep ≥ 4 W under cutoff | Absorbs prompt variance and sensor lag |
| Quiet check before a launch (standalone tests) | < 70 W | < 85 W | ≤ 62 °C, 0% util, unchanged ECC | Confirms the card is idle before experimental launches |

### How to work out limits for your own machine

1. **Confirm cooling first.** Verify front-to-back airflow across both dies before running sustained loads. Do not copy 103 / 117 W blindly onto a poorly cooled chassis (VRMs and memory can overheat even when GPU die temperature looks low).
2. **Step load up while logging.** Run short, progressively heavier loads while polling per-die temperature, watts, clocks, clock-throttle reasons, and `dmesg` for Xid or PCIe AER errors. Note which die hits heat or power first on *your* board.
3. **Set hardware caps at your sustainable ceiling.** Pick per-die `nvidia-smi -pl` values where both dies stay thermally flat without throttling or PSU sag, and install a boot unit (`nvidia-smi -pm 1` + `-pl`) so caps survive restarts.
4. **Place hard and soft stops below the cap.** Put the watchdog's hard cutoff ~5–6 W below your hardware cap (plus a temperature ceiling below thermal throttling and a 500 ms telemetry-gap limit), and set your pacing target another ~4–5 W below the hard cutoff to absorb sensor lag and workload spikes.

### The 0.1 s sensor blind spot

Power telemetry from `nvidia-smi` responds with a time constant of **~0.1 s** and is polled roughly every **110–130 ms** (measured on the card). Calculated from that time constant, a 10 ms burst of +40 W shows up as at most **+3.5 W** (counted). Two consequences follow:

1. A low sensor reading never proves that a short kernel or brief burst was cool.
2. After a real cutoff trip, power continues to register briefly before falling: in real trips, power fell **0.24–0.38 s** after the trip, with one post-trip sample still reading 112.11 W (measured).

Do not use abort-receipt timestamps as stop latency — receipts are written after reaping the worker (1.86–2.0 s after the last sample, measured).

---

## Pacing and rests between chunks

Unpaced sustained compute on our K80 averaged 94 / 109 W and peaked at 98 / 113–114.2 W (measured), crossing our 92 / 106 W soft limit. Inserting short rests between fixed-length GPU chunks kept peaks inside budget:

| Pacing policy (measured on our card) | Prefill plateau (die 0 / die 1) | Peak (die 0 / die 1) | Margin to 97 / 111 W | Notes |
|---|---:|---:|---:|---|
| Base: rest 1/2 after every segment | 83.3 / 98.8 W | 84.7 / 100.8 W | 12.3 / 10.2 W | Took 1.52–1.64× as long as unpaced prefill; hurts decode (~340 bursts/s) |
| 8 ms chunks, rest 1/2 | 83.6 / 99.0 W | 86.3 / 101.6 W | 10.7 / 9.4 W | Took 23% less time in long decode than base (~90 bursts/s) |
| 8 ms chunks, rest 1/3 | 86.7 / 102.3 W | 89.1 / 104.5 W | 7.9 / 6.6 W | Fastest measured policy keeping ≥ 4 W margin |
| 8 ms chunks, rest 1/4 (predicted, not used) | — | ~105.6–106.6 W (die 1) | ≤ 4.4 W | Too tight for hotter inputs for 6% less time |

Practical pacing rules:

- **Each die needs its own rest.** Alternating work between the two dies does not reduce either die's duty cycle or replace rests.
- **Watch chunk boundaries and rest caps.** A hard cap on single-rest length (such as 30 ms) drops the effective rest ratio below 1/2 whenever a chunk runs past 60 ms. Always log actual drain/chunk counts; a rest inserted after a multi-segment chunk costs proportionally more than a single-segment forecast.
- **Prefill is hotter than decode.** Unpaced decode peaked at 91.1 / 106.4 W (measured), below unpaced prefill, so decode can tolerate shorter rests than prefill.
- **Power settle vs thermal settle.** On our board, electrical draw returned to its loaded idle baseline in ~0.32 s after a burst of work (while 10 quiet readings took ~1.5 s), whereas heatsink and VRM temperatures take seconds to minutes to settle; leave ≥ 8 s cooldown between heavy test runs.
- **Check kernel power, not just time.** A kernel that raises power 15–18% above idle gains nothing under a fixed power cap because extra rest erases the speedup.
- **Unpaced gaps.** Pacing between compute chunks does not cover loading or large copies; monitor them under the same watchdog.

---

## What a lost die looks like (bus-drop observations)

We observed **three** dual-die bus drops on a K80, showing that the board can drop off PCIe both under heavy load and far below every power or heat limit:

- **Under heavy load:** Both dies fell off the bus during a sustained heavy workload (no per-die sensor trace preserved).
- **Unexplained, far below all limits:** During unpaced compute, the on-board PCIe switch and both dies fell off the bus at **74 / 88 W** and **51 / 45 °C** with **zero ECC errors**. **Cause is unknown.** No power or thermal cutoff can prevent an unexplained drop below every limit.
- **A mechanical cause:** Both dies dropped **8.2 s into cooldown after sustained runs** (nothing running, idle at 58.7 / 72.4 W and 56 / 44 °C), logging **Xid 79** (`GPU has fallen off the bus`) on die 1 followed 2.6 s later by die 0. Check that the card is seated and fixed firmly.

When a die is lost:

- `nvidia-smi` exits with status **255** (or prints `[GPU is lost]`), and the kernel driver locks out the device with `NV_ERR_GPU_IS_LOST`.
- A worker inside a driver call can wedge in uninterruptible kernel `D`-state, ignoring `SIGKILL` (unreapable within 12 s in the Xid 79 drop).
- Any restore script that calls `nvidia-smi` to inspect owners crashes unless it handles exit 255 / `[GPU is lost]` as its own terminal state.
- In our incidents, recovery required a full host reboot (we did not test a userspace PCIe bus reset).

---

## Guards, leases, and containment

Run experimental or heavy K80 workloads only under layered guards:

1. **Separate watchdog process.** Poll `nvidia-smi` (~100–130 ms interval) for temperature, power, clocks, P-state, GPU utilization, memory usage, and ECC counters (monitor external chassis/duct fan RPM separately, since a stock K80 has no onboard fan). Abort on any limit breach or telemetry gap > 500 ms.
2. **RAM-backed leases and stop files.** Keep heartbeat leases (e.g., 1.8 s TTL) and stop files in RAM (`$XDG_RUNTIME_DIR` or tmpfs). Never put them on a busy local disk, where write stalls (measured up to 2.9 s in append probes and 3.6 s in harness records under load) trigger false telemetry timeouts and expired leases.
3. **Second kill path independent of guard death.** If the watchdog dies, nothing stops the worker until its own timeout (up to 180 s). Launch the worker through a leash that sets `PR_SET_PDEATHSIG(SIGKILL)` and enforces an independent hard wall-clock timer. Because `alarm()` sends catchable `SIGALRM` (which driver libraries may mask), back it with an external `SIGKILL` deadline.
4. **Per-launch guard isolation.** Place each launch's guard binaries and lease in its own directory so a trailing heartbeat loop from launch N cannot unlink launch N+1's lease.
5. **Write abort receipts before blocking on `wait()`.** If a worker wedges in `D`-state, `wait()` blocks indefinitely; always write `abort.json` first. Also avoid holding mutexes across reader-thread `join()` when fewer than two pre-exec sensor pairs arrive or a pre-exec limit hits (which deadlocks the watchdog before launch).
6. **Baseline ECC per session.** Older K80 dies frequently carry historical single/double-bit ECC counts and retired pages. Compare post-run ECC counters against a fresh pre-session reading rather than assuming zero.
7. **Run sessions as user services and lock the card.** Start card sessions via a detached user service (`systemd-run --user`) so terminal or session restarts do not orphan live runs, and hold an exclusive host lock so two sessions cannot overlap on the same die.
8. **Isolate offline tests completely.** Run all tests, fault drills, and mutation suites inside a network-isolated namespace (`bwrap --unshare-net`) with SSH agents unset and host NVIDIA libraries masked, so a broken check can never contact a real card.
9. **Process-level driver quarantine.** Inside a `libcuda` launcher, after CUDA statuses `700, 702, 714–719, 911`, any failed `cuCtxSynchronize`, or an uncertain launch/allocation, do not free GPU memory or reuse the context — latch the process as quarantined and exit so the kernel driver tears down the context.
10. **Bound inputs and check the margin after every run.** For inputs you did not make yourself, accept only an explicit list of fields, bound their size before launching, and check the ≥ 4 W margin after every run.

---

## What to do after a fault

1. **Stop immediately.** Launch no further kernels and send nothing more to the card.
2. **Capture evidence before any cleanup.** Fetch the kernel log (`dmesg`/kmsg), `samples.jsonl`, and `abort.json` first. Never delete the session directory until logs are safely stored and inspected.
3. **Do not auto-reload.** Never restart workloads automatically after a guard trip, hang, or GPU fault. Leave the card unloaded until the cause is established.
4. **Classify the fault:**
   - **Pre-launch watchdog stall (no kernel started):** Confirm zero launches in the log, terminate any leftover watchdog/polling processes scoped to the session directory, and remove the directory.
   - **Guard trip or wrong output (card still responds):** Inspect telemetry, power/heat peaks, and kernel logs for Xid messages or new ECC errors.
   - **Lost GPU (`Xid 79`, `nvidia-smi` exit 255, or `D`-state worker):** Make zero further driver calls. Save the kernel log and reboot the host.
5. **Verify before resuming.** After resolving the cause (or rebooting), confirm both dies are visible in `nvidia-smi`, power caps are re-applied (remember `-pl` resets on reboot), ECC counters have not grown, and temperatures and watts are normal before you load anything again by hand, and run a known check first.
