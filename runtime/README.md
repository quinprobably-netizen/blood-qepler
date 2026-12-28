# Launching one sm_37 graph

Checks one request, runs it through the Driver API and returns output only after every resource is released. Nothing in this folder links libcuda or contacts a GPU, and the only driver in it is a fake. The adapter in [driver](../driver/README.md) connects it to the library.

- [The planner](launch.blood) turns device and allocation metadata into one launch. A plan cannot keep an address alive, so the session checks it again against what is live.
- [The session](session.blood) owns the request. It is a state machine that never calls the driver: it hands out the next `Call` as a value and takes the `Reply`. `run` is the loop that performs those calls.
- [The fake](fake.blood) keeps its own memory, checks every argument against what it handed out, fails chosen calls before or after doing their work and can misbehave while reporting success. It runs the kernel before it reports a late sync error, so a session that ignores the error would find plausible numbers. It objects to any release while a kernel may run.
- [The recorder test](abi/record_tests.blood) passes addresses above 4 GiB and a negative scale to [a small C bridge](abi/bridge.c) with four stable cells. A [driver-shaped double](abi/recorder.c) checks them.
- [The kill rehearsal](kill/check.sh) sends SIGKILL to a worker at each driver call.

## What a caller gets

`run(case) -> Vec<f32> needs { Driver } fails { Fault }`. A `Fault` holds the first error, then every cleanup error in order, each with its step. A failure stops all work. Each owned object gets one release attempt, newest first, and none gets a second. After a fault with `quarantined` set, `run` refuses further requests in that process.

Other packages use `run`. `Session` and `Turn` are for this package: Blood 0.0.19 lets no other package match a linear enum that carries something. `Fake.new` works everywhere.

## When nobody can tell

A status says that something went wrong. It does not say what the driver did before that, and it may belong to an earlier call. So the session assumes the worse case.

| What happened | What the session does | Quarantined |
|---|---|---|
| The launch fails | One synchronize. If it succeeds the kernel is over and everything is released | only for a fatal status |
| The launch gets a reply of the wrong kind | The same | yes |
| The synchronize fails or gets a reply of the wrong kind, on the way in or after such a launch | **Nothing is released.** Each object is listed in `cleanup` as withheld, and the end of the process has to free it | yes |
| Creating the context, loading the module or allocating fails | What is owned is released. The driver may have made something it did not name | yes |
| The same with `NOT_CALLED` | What is owned is released. The layer never asked the driver | no |
| An allocation wraps around or overlaps another | It is released once like the others. The allocator cannot be trusted any more | yes |
| A release fails or gets a reply of the wrong kind | The others still get their attempt | yes |
| Anything else fails | What is owned is released | only for a fatal status |

CUDA 11.4 requires the process to restart after statuses 700, 702, 714 through 719 and 911. At any step, these codes quarantine the process after cleanup. A later successful synchronization or release cannot clear that decision. A second request then fails before its first driver call.

Out-parameters after an error play no part in this. The driver may have made something and written nothing, or the reverse.

Running out of device memory therefore ends the process's work too. That costs little while a process serves one request. A server that keeps running would need a better answer.

A copy to the device counts as over when its call returns. NVIDIA's 11.4 header marks `cuMemcpyHtoD` as synchronous and says no more.

`Case.manifest` must come from the frozen manifest. The session compares the image with it but cannot tell where the caller got it.

## For the real driver

Write `layer Driver.Cuda: Driver` over an `extern service`. The compiler makes it cover every `Call`.

- One symbol per call, named beside each case in [session.blood](session.blood). Never retry. Return nonzero statuses as `DriverError`. Drop out-parameters after an error.
- `NOT_CALLED` (-1) means that the layer made no driver call. If the library itself answers with a negative number, pass on something else, for example 999.
- Return handles as given, null included. Return exactly the bytes asked for.
- `Launch` needs four separate cells that outlive the call, as in the [bridge](abi/bridge.c).
- `FindFunction.entry` has no terminating zero. `cuModuleLoadData` takes no length, so pass the whole image.
- `quarantine` must latch for the life of the process, whichever layer was provided. From then on `call` makes no driver call and fails with `NOT_CALLED`. `run` latches when a request is over. Do not latch inside `call`: the session still has releases to make.
- Take attribute numbers and ABI widths from the 11.4 headers. None are recorded here.

## Checks

Each uses a disposable copy below `~/.cache/tmp` and an isolated network.

| Command | Checks |
|---|---|
| `bash runtime/check.sh` | Planner and session on the VM, the loop in `run` natively, `blood check` and `blood lint`. |
| `bash runtime/abi/check.sh` | The native argument recorder. |
| `bash runtime/kill/check.sh --record` | What the supervisor's record makes of 29 made-up endings. Builds nothing. |
| `bash runtime/kill/check.sh` | A cold worker build, then 25 kills. |

On our K80 a separate live build (not included in this tree) ran all four pointwise images on one die through this session logic, and each gave 513 of 513 right values. Everything built in this release only talks to the fake library and cannot run on a real GPU; no other request and no fault has been tried on a card.
