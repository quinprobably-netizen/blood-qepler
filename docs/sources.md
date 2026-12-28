# Sources

Facts about the hardware come from public material. Where several sources agree, we say which ones were compared. Where only one exists, we say that too.

| Source | Version | Used for | License |
|---|---|---|---|
| [Mesa](https://gitlab.freedesktop.org/mesa/mesa), Nouveau driver | 22.3.6, from Debian's source archive | Launch setup, command words, stack sizes, scheduling rules, limits | MIT |
| [envytools](https://github.com/envytools/envytools) | The descriptions shipped in Mesa, and `gk110.c` of envydis | Field positions, meaning of the control word's fields | MIT |
| nouveau, the kernel driver | Linux 7.4-rc7, `drivers/gpu/drm/nouveau` | The fence after a launch, with field names from its copy of NVIDIA's `cl906f.h` | MIT |
| NVIDIA's class header `cla0c0qmd.h` | [open-gpu-doc](https://github.com/NVIDIA/open-gpu-doc) | Positions and widths of the launch descriptor's fields | MIT |
| CUDA toolkit 11.4.3, `ptxas` V11.4.152 and `cuobjdump` | NVIDIA's container image | Reference images and listings of our own PTX | NVIDIA's, **not included here** |
| `cuda.h` and `cuda_occupancy.h` of CUDA 11.4 | The same image | Driver API signatures, attribute numbers, how registers of a block are counted | NVIDIA's, **not included here** |

Included are outputs of `ptxas` for PTX that we wrote ourselves: listings, images and their hashes. They're what the byte comparisons need.

## How far each source reaches

- **Mesa never names the GK210.** Its Kepler compute code is written for the GK104 to GK110 family. We take the GK210 to be close to GK110. A card has to confirm that.
- **NVIDIA's header gives positions, not behaviour.** It says where a field sits. It doesn't say what a launch needs.
- **`ptxas` shows what NVIDIA did, not why.** A wait of 13 cycles in a listing may be required, careful or an accident of its scheduler.
- **Our references aren't fully independent.** Mesa and envytools share authors and history. Two checks that both read NVIDIA's header would share its mistakes.

A few numbers come from memory and are marked as such where they're used: 16 barriers per block, 13 units per die, and the upper limits that the exchange worker accepts for `sm_37`.
