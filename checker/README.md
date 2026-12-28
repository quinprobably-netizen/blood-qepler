# Offline checker for the sm_37 cubin writer

Checks a program that prints cubins for `out[tid] = x[tid] OP (scale * float(q[tid]))`. No GPU, driver, network
or Blood needed. Python 3 standard library, plus bubblewrap for the emitter and Podman to rebuild references.

    python3 -IB check.py emit EMIT                 the contract: four names, status, no output for unknown names
    python3 -IB check.py file CUBIN NAME VARIANT   one file with any kernel name, without a reference
    python3 -IB check.py names SOURCE_DIR          the same through a Python port. sm37 has changed since, so it refuses
    python3 -IB check.py selftest                  damages good files and programs, about 10 seconds
    ./native.sh SOURCE_DIR                         builds an unchanged copy of the Blood program and checks it

`emit` runs the program without network and with an empty `/dev`. `standin.sh` prints ptxas' own files, so a pass
with it only shows that the checker runs.

## Three layers

- **Layout**: ELF header, sections, segments, symbols, register count, exit offset, relocation action table, and
  the parameter block worked out from the signature (32 bytes at `c[0][0x140]`, offsets 0, 8, 16, 24).
- **Meaning**: decodes all 19 instruction forms and runs the code in a small interpreter for 11 thread numbers and two
  sets of addresses, chosen so that a lost carry shows. It needs no reference, so it still works when our register
  choices differ from ptxas. The decoder's listing equals `cuobjdump`'s for all four references.
- **Bytes**: equal to ptxas 11.4.3. The references rebuild to the hashes in `evidence/sm37/reference.sha256`.

## What the self-test shows

40 deliberate mistakes in each of the four files are caught by the rule meant for them, without the reference:
operands, control words, relocation table, parameters, symbols, cut files. Each of the 59 checks was seen to fail at
least once. Seven bad programs are refused.

Of 69,888 single flipped bits, layout and meaning catch 64,870. The other 5,018 are only caught by the bytes:
4,360 in names nobody reads, 656 in control words, and 2 that change nothing (a byte from 0 to 255 converts the
same as signed or unsigned 16 bit).

## What a pass does not show

- **That the card accepts or runs the file.** All four images of `sm37` ran on one die of a K80, and each gave 513 of 513 right values. No other file here was loaded by a driver.
- **That the schedule is safe.** Only the shape of a control word is checked: its marker bits, and that no live
  instruction has an empty field. The 656 missed flips are changed timings. envydis' `gk110.c` confirms the seven
  8-bit fields from bit 2, and gives no meaning for their values. Equal bytes inherit ptxas' schedule. Once
  we schedule differently, there is no offline proof here.
- **That real relocations work.** These kernels have none. What is checked is `.nv.rel.action`, a constant table.
  `beyond/global.ptx`, a kernel with one global array, gets a `.rel.text` section with two entries.
- **That there is an encoder.** Four fixed names can be answered from four stored files. A program that takes any name
  and both options closes that: `EMIT NAME signed|unsigned mul|add`, with the name picked by the checker.
- **Anything outside this family.** `beyond/swap.ptx` adds shared memory, a barrier and a shuffle. It needs a
  `.nv.shared` section and nine instruction forms that the decoder refuses as unknown.
