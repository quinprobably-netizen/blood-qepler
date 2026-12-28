# One global array, two relocations

`emit KERNEL ARRAY WORD...` writes a complete sm_37 (GK210) cubin for a kernel that copies an initialised global `u32`
array to `out`. It equals ptxas 11.4.3 byte for byte for all 17 fixtures. A separate review found no difference in 1,151 other inputs. **Nothing here ran on a card. How the driver
resolves these records at load time is unproven.** `resolve.py` only shows what the bytes compute if a loader does what
NVIDIA's names for the two types say.

**Supported.** One array of 1, 2, 4, 8, 16, 32, 64, 128 or 256 words with any contents. Each length was compared with ptxas.
Names have 1 to 1,024 letters, digits, `_` and `$` and don't start with a digit. `_` or `$` alone and `WARP_SZ` are refused,
as in ptxas. Names that start with `%` are legal PTX but refused, because registers use them. As in the example, the index
is `tid.x & (n-1)` for the load **and** the store. So `out[0]` to `out[n-1]` receive the array once `n` threads run, and later
elements stay untouched. One word has its own, shorter schedule.

**The two types.** Each record is a REL entry against the array's symbol. It points at a `MOV32I` whose immediate, bits 23 to
54, is zero in the file.

| Type | NVIDIA's name | Immediate becomes |
|---|---|---|
| `0xd` | `R_CUDA_ABS32_LO_23`, `32@lo(table)` | address bits 0 to 31 |
| `0xe` | `R_CUDA_ABS32_HI_23`, `32@hi(table)` | address bits 32 to 63 |

`cuobjdump -elf` and `nvdisasm` print these names for the reference, see
[relocation-types.txt](fixtures/relocation-types.txt). The code agrees. The `0xd` value goes into the addition that sets the
carry, the `0xe` value into the one that uses it. With one word there is no index, so no addition either. The `.nv.rel.action` table in the file lists neither type.

**Refused**, each before any byte exists: another type, a symbol other than the array, an addend outside the array, a place
that is no `MOV32I`, a `MOV32I` that already holds a constant, two records on one place, and anything but exactly one low and
one high half. An addend *inside* the array is refused too. In our probes ptxas put such an offset in the code and not in these
records, so its encoding here is unknown. A `Program` cannot express more arrays, pointers in data or another index.

**Check.** Run `check.sh` (development tests, release emitter) or `check.sh --release` from any copy of this folder, with Blood 0.0.19, clang
and Python. It runs the Blood tests, compares all fixtures and resolves them below 4 GiB, above it and, with more than one word,
across a carry into the high half. Then come the damaged files of [damages.py](damages.py), each with the message it has to give:

- 134 from version one, and 39 cases that an earlier version accepted (38 of 39).
- 308 with one wrong field: every section header, symbol, program header and attribute, in two cubins.
- 55 new ones. Most are right in everything else, so that only the rule they are made for can refuse them.
- every single bit of two cubins flipped. What passes has to be exactly what the next paragraph names.

`controls.py` takes 31 checks out of the emitter, one by one, and the test made for each has to fail. It does the same with all 84
rules of `resolve.py` and 46 parts of rules. There only the damages made for that rule may lose their message, and a Python error
doesn't count. Without 36 of the 84 a damaged file is accepted. The others have a second rule behind them.

**How `resolve.py` knows.** It works out each field from the PTX source, the rest of the file or the format, and compares with
no good file. For example `REGCOUNT` has to fit the registers in the code, and every section has to start where the one before
it ends. It is a checker for this family only and refuses other right cubins. Two of its rules are ptxas' habit
and not a need of the format: the order of the two records, and the order of the attributes.

**What it doesn't look at.** It prints this list itself.

- *How long the waits in control words are.* Every instruction up to `EXIT` needs one and there is none after it, but whether it is
  long enough requires a separate latency analysis.
- *Words 0, 1 and 26 of `.nv.rel.action`.* They are the same in every file of ptxas 11.4.3 and nothing says what they mean.
  The 24 entries between them are checked.

For one file: `python3 -IB resolve.py run CUBIN PTX ADDRESS...`. [make.py](fixtures/make.py) writes the fixture sources.
