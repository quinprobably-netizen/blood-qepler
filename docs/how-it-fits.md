# How it fits together

The usual way to run code on a K80 has four steps, all of them NVIDIA's:

```text
CUDA C++  →  nvcc  →  PTX  →  ptxas  →  image  →  libcuda  →  kernel driver  →  card
```

This project replaces them from the left. The table shows how far that goes.

| Step | Here | Still NVIDIA's |
|---|---|---|
| Source to instructions | [experiments/compiler](../experiments/compiler) | |
| Registers and order | The same package | |
| Loops | [Control flow](../experiments/controlflow) proves instruction sequences against typed programs | |
| Control words | Verified sequences use observed control words | No new schedules in this build |
| Image | [sm37](../sm37), [experiments/swap](../experiments/swap), [experiments/q8](../experiments/q8) | |
| Launch | [runtime](../runtime), [driver](../driver) | `libcuda.so.1` of the 470 branch |
| Submission without libcuda | [experiments/dispatch](../experiments/dispatch), [experiments/submission](../experiments/submission), as a model | The kernel driver |

## One request

Take the smallest kernel: `out[i] = (q[i] × scale) × x[i]`, where `q` holds signed bytes and the rest are 32-bit floats. This is the step that turns a quantized weight back into a number and uses it.

1. **Describe it.** A `Program` names the entry, how the byte is read and which two operations follow. Nothing else can be said, so nothing else can go wrong here.
2. **Lower it.** The program becomes 15 instructions with fixed registers. Each operand is checked for its role. The whole sequence is then compared with the one whose control words were observed.
3. **Pack it.** Each instruction becomes a 64-bit word. A field refuses a value that is too wide for it. Three control words go in between.
4. **Wrap it.** The code goes into an ELF file with the tables the driver reads: register count, parameter layout, exit offsets.
5. **Check it.** A separate checker decodes the file, runs the code for several thread numbers in a small interpreter, and compares every byte with NVIDIA's file.
6. **Plan the launch.** The launcher compares the image with a manifest, checks device limits, buffer sizes, alignment and overlap, and refuses anything unclear before the first driver call.
7. **Run it.** Context, module, function, buffers with guard areas, copies, launch, synchronize, read back, compare the guards, release.
8. **Publish or not.** The caller gets the output only if every step succeeded and everything was released. Otherwise it gets the first fault and a list of what could not be cleaned up.

Steps 1 to 5 are compared with NVIDIA's own files. Steps 6 to 8 ran on a card with this kernel and the three others like it, and otherwise only against a fake library.

## Who trusts whom

Packages that depend on each other don't take each other's word:

- **The compiler doesn't trust its allocator.** Two checkers with different methods look at the result. One compares live ranges, the other walks the code and remembers what each register holds.
- **The image writer doesn't trust the compiler.** It takes only the words, decodes them again and works out registers and offsets itself.
- **The launcher doesn't trust the image.** It reads entry, registers and shared memory from the file and compares them with the plan.
- **The launcher doesn't trust the driver.** Buffers start as the opposite of what has to be in them, so a copy that silently did nothing shows. Results are read twice.
- **The guard doesn't trust the worker.** It's a separate process that stops the worker on time, temperature or power, and when it dies itself, the kernel ends the worker too.

This costs code and time. It's there because a wrong answer from an old card looks just like a right one.

## The two gates

Two types exist to keep a draft from being mistaken for finished code.

- **`seal`** attaches control words to a sequence only if every instruction word equals a sequence that NVIDIA's assembler wrote. Everything else is `TimingUnproven`.
- The proof covers instruction words. It does not certify the timing of a newly scheduled program.

## Two dies

A K80 is two GPUs on one board with 12 GB each. They share nothing but the bus. A request is cut into two halves that never need each other's data, and each half runs in a process of its own. Both prepare completely, say so, and only then get the signal to launch. The result appears only if both halves succeed before one common deadline.

[experiments/pairrun](../experiments/pairrun) does this for the pointwise kernels and [experiments/pairq8](../experiments/pairq8) for the Q8 sums. [experiments/dual](../experiments/dual) is an earlier variant with one thread and two contexts.

## Below libcuda

[experiments/dispatch](../experiments/dispatch) writes the 256-byte launch descriptor that the card itself reads. [experiments/submission](../experiments/submission) adds the setup commands, the memory plan, a fence and the bookkeeping that decides when memory may be used again. It then plays all of it against a simulated card that gets only bytes.

What's missing for real use is a channel from the kernel driver, a doorbell and mapped memory. A list of fifteen assumptions that only hardware can confirm is in its [README](../experiments/submission/README.md).
