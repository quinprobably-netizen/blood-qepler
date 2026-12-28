// The exchange kernel for the fake library: what it reads from the image, and a CPU that runs the code in it.
//
// This is a CPU simulation. It says nothing about a GPU, a real driver or timing. fake.patch puts it into the frozen
// fake_cuda.c, whose calls, handles, memory, faults and log it uses. The encodings follow NVIDIA's listing of the
// kernel. All 64 lanes of a block advance together. The kernel fails with a CUresult at an unknown instruction, a
// register that the image did not ask for, a register or shared cell that nobody wrote, a shared cell that another lane
// wrote since the last barrier, and any address outside an allocation. An instruction that fails stores nothing.
enum { LANES = 64, WARP = 32, CELLS = 12288, WORDS = 512, SHARED_LIMIT = 49152, ILLEGAL_INSTRUCTION = 715, LAUNCH_FAILED = 719 };

// `words` is 0 unless the last loaded image has two 8-byte parameters and shared memory.
static struct { unsigned words, registers, shared, version, places[2]; uint64_t code[WORDS]; } exchange;
// `area` is the kernel's parameter block at c[0][0x140].
static struct { uint32_t area[4]; uint64_t cells[2]; unsigned blocks; } sent;

static uint32_t word_at(const unsigned char *at) { uint32_t w; memcpy(&w, at, 4); return w; }

static void dump(const char *name, const void *from, size_t bytes) {
    const char *folder = getenv("FAKE_SWAP_DUMP");
    char path[256];
    if (!folder) return;
    snprintf(path, sizeof path, "%s/%s", folder, name);
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (fd < 0 || write(fd, from, bytes) != (ssize_t)bytes || close(fd)) _exit(97);
}

// Everything comes from the image, as in a driver. The binding has checked that its tables lie inside it.
static void exchange_load(const unsigned char *image) {
    const Elf64_Ehdr *header = (const void *)image;
    const Elf64_Shdr *sections = (const void *)(image + header->e_shoff);
    const char *names = (const char *)image + sections[header->e_shstrndx].sh_offset;
    unsigned seen = 0;  // One bit for each of the two parameters. More bits mean another kind of kernel.
    memset(&exchange, 0, sizeof exchange);
    exchange.version = header->e_flags & 0xff;
    for (unsigned i = 0; i < header->e_shnum; ++i) {
        const char *name = names + sections[i].sh_name;
        const unsigned char *at = image + sections[i].sh_offset, *stop = at + sections[i].sh_size;
        if (!strncmp(name, ".nv.shared.", 11) && sections[i].sh_size <= SHARED_LIMIT) exchange.shared = sections[i].sh_size;
        if (sections[i].sh_type == SHT_NOBITS) continue;  // It has a size, but no bytes in the file.
        if (!strncmp(name, ".text.", 6) && sections[i].sh_size <= sizeof exchange.code) {
            memcpy(exchange.code, at, sections[i].sh_size);
            exchange.words = sections[i].sh_size / 8;
            exchange.registers = sections[i].sh_info >> 24;
        }
        if (strncmp(name, ".nv.info.", 9)) continue;
        while (stop - at >= 4) {
            uint32_t tag = word_at(at);  // Format, attribute, then a value or a length.
            unsigned bytes = (tag & 0xff) == 4 ? tag >> 16 : 0;
            if (bytes > stop - at - 4) { seen = ~0u; break; }  // Cut off.
            if ((tag & 0xffff) == 0x1704 && bytes == 12) {
                unsigned nth = word_at(at + 8) & 0xffff, place = word_at(at + 8) >> 16;
                // Both of them once, 8 bytes each.
                if (nth < 2 && !(seen & 1u << nth) && place <= 8 && place % 8 == 0 && word_at(at + 12) >> 18 == 8) {
                    exchange.places[nth] = place;
                    seen |= 1u << nth;
                } else seen = ~0u;
            }
            at += 4 + bytes;
        }
    }
    if (seen != 3 || exchange.places[0] == exchange.places[1] || !exchange.shared) exchange.words = 0;
    size_t rows = header->e_shoff + 64 * header->e_shnum, segments = header->e_phoff + 56 * header->e_phnum;
    dump("image", image, rows > segments ? rows : segments);
}

// The binding's cu_abi.h does not have this one. abi.txt does.
CUresult cuFuncGetAttribute(int *value, int attribute, CUfunction function);
CUresult cuFuncGetAttribute(int *value, int attribute, CUfunction function) {
    CALL("cuFuncGetAttribute attribute=%d function=%#lx", attribute, (uint64_t)function);
    NEED_CONTEXT;
    NEED(has_function && (uint64_t)function == FUNCTION, INVALID_HANDLE);
    NEED(value && (attribute == 0 || attribute == 1 || attribute == 4 || attribute == 6), INVALID_VALUE);
    int usual = attribute == 0 ? 1024 : attribute == 1 ? (int)exchange.shared : attribute == 4 ? (int)exchange.registers : (int)exchange.version;
    *value = answer(function_says, attribute, usual);
    return end(OK);
}

static CUresult exchange_launch(CUfunction function, const unsigned grid[3], const unsigned block[3], unsigned shared,
                                CUstream stream, void **params, void **extra) {
    uint64_t cells[2] = {0};
    int given = params && params[0] && params[1];
    for (int i = 0; given && i < 2; ++i) memcpy(&cells[i], params[i], 8);
    CALL("cuLaunchKernel function=%#lx grid=%u,%u,%u block=%u,%u,%u shared=%u stream=%#lx extra=%#lx input=%#lx output=%#lx",
         (uint64_t)function, grid[0], grid[1], grid[2], block[0], block[1], block[2], shared, (uint64_t)stream,
         (uint64_t)extra, cells[0], cells[1]);
    NEED_CONTEXT;
    NEED(has_function && (uint64_t)function == FUNCTION, INVALID_HANDLE);
    // Stricter than a driver, which would take other blocks, rows of blocks, a stream and a second kernel.
    NEED(given && !stream && !extra && !pending, INVALID_VALUE);
    NEED(grid[0] && grid[0] <= (unsigned)answer(device_says, 5, GRID_LIMIT) && grid[1] == 1 && grid[2] == 1, INVALID_VALUE);
    NEED(block[0] == LANES && block[1] == 1 && block[2] == 1 && shared <= SHARED_LIMIT - exchange.shared, INVALID_VALUE);
    for (int i = 0; i < 2; ++i) memcpy((char *)sent.area + exchange.places[i], &cells[i], 8);
    memcpy(sent.cells, cells, sizeof cells);
    sent.blocks = grid[0];
    pending = 1;
    ++launches;
    return end(OK);
}

// --- The code

enum op { MOVE, LANE, BLOCK, NUMBER, XOR, TIMES, SHIFT, LOW, HIGH, LOAD, STORE, PUT, GET, SHUFFLE, BARRIER, EXIT, FORMS };
#define TO (UINT64_C(0xff) << 2)     // The result, or what a store stores.
#define A (UINT64_C(0xff) << 10)
#define C (UINT64_C(0xff) << 42)
// The fixed bits, the registers and the width of the number at bit 23.
static const struct { uint64_t fixed, registers; unsigned width; } forms[FORMS] = {
    [MOVE] = {0x64c03c00001c0002, TO, 13},         // MOV R, c[0][4 * n]
    [LANE] = {0x86400000109c0002, TO, 0},          // S2R R, SR_TID.X
    [BLOCK] = {0x86400000129c0002, TO, 0},         // S2R R, SR_CTAID.X
    [NUMBER] = {0x74000000001fc002, TO, 32},       // MOV32I R, n
    [XOR] = {0x22000000001c0000, TO | A, 32},      // LOP32I.XOR R, A, n
    [TIMES] = {0xa1080000001c0001, TO | A | C, 18},  // IMAD R, A, n, C
    [SHIFT] = {0xc2400000001c0001, TO | A, 5},     // SHL R, A, n
    [LOW] = {0x60c40800001c0002, TO | A, 13},      // ISCADD R.CC, A, c[0][4 * n], 2
    [HIGH] = {0x93180000001c0002, TO | A | C, 13},  // IMAD.HI.X R, A, C, c[0][4 * n]
    [LOAD] = {0xc4800000001c0000, TO | A, 0},      // LD.E R, [A]
    [STORE] = {0xe4800000001c0000, TO | A, 0},     // ST.E [A], R
    [PUT] = {0x7ae00000001c0002, TO | A, 0},       // STS [A], R
    [GET] = {0x7a600000001c0002, TO | A, 0},       // LDS R, [A]
    [SHUFFLE] = {0x78b803e7801c0002, TO | A, 5},   // SHFL.BFLY PT, R, A, n, 0x1f
    [BARRIER] = {0x8540dc00001c0002, 0, 0},
    [EXIT] = {0x18000000001c003c, 0, 0},
};
static struct { uint32_t value[LANES][256]; unsigned char known[LANES][256]; } registers;
static struct { uint32_t value; int by, phase; } cells[CELLS];  // Phase 0: never written.

// Reads a register. Nobody may read one that its lane has not written.
static uint32_t get(int lane, unsigned n, int *bad) { *bad |= !registers.known[lane][n]; return registers.value[lane][n]; }

// The words of bank 0 that hold something here: the end of the stack, and the parameters.
static uint32_t constant(uint32_t n, int *bad) {
    if (n == 0x44 / 4) return 0xdeadbee0;
    if (n >= 0x140 / 4 && n < 0x150 / 4) return sent.area[n - 0x140 / 4];
    *bad = 1;
    return 0;
}

static CUresult run_block(uint32_t block) {
    uint64_t carry[LANES] = {0};
    int carried[LANES] = {0}, phase = 1;
    memset(&registers, 0, sizeof registers);
    memset(cells, 0, sizeof cells);
    for (unsigned pc = 0; pc < exchange.words; ++pc) {
        uint64_t w = exchange.code[pc];
        if (pc % 8 == 0) {
            if (w >> 58 != 2 || w & 3) return ILLEGAL_INSTRUCTION;  // No control word.
            continue;
        }
        int op = 0;
        for (; op < FORMS; ++op) {
            uint64_t number = ((UINT64_C(1) << forms[op].width) - 1) << 23;
            if ((w & ~(forms[op].registers | number)) == forms[op].fixed) break;
        }
        if (op == FORMS) return ILLEGAL_INSTRUCTION;
        if (op == EXIT) return OK;
        if (op == BARRIER) { ++phase; continue; }
        unsigned to = w >> 2 & 255, a = w >> 10 & 255, c = w >> 42 & 255;
        uint32_t n = w >> 23 & ((UINT64_C(1) << forms[op].width) - 1), out[LANES];
        int writes = op != STORE && op != PUT, bad = 0;
        // Every register that the instruction names has to be one of the image's, at most 255, before any lane looks at it.
        // An address takes two. Number 255 itself reads as zero on a card. This kernel does not use it.
        uint64_t named = forms[op].registers;
        unsigned pair = op == LOAD || op == STORE;
        if ((named & TO && to >= exchange.registers) || (named & A && a + pair >= exchange.registers) ||
            (named & C && c >= exchange.registers)) return LAUNCH_FAILED;
        unsigned char *target[LANES] = {0};
        for (int lane = 0; lane < LANES; ++lane) {
            uint32_t v = 0;
            if (op == MOVE) v = constant(n, &bad);
            else if (op == LANE) v = lane;
            else if (op == BLOCK) v = block;
            else if (op == NUMBER) v = n;
            else if (op == XOR) v = get(lane, a, &bad) ^ n;
            else if (op == TIMES) v = get(lane, a, &bad) * n + get(lane, c, &bad);
            else if (op == SHIFT) v = get(lane, a, &bad) << n;
            else if (op == LOW) {
                uint64_t sum = (uint64_t)(get(lane, a, &bad) << 2) + constant(n, &bad);
                v = sum, carry[lane] = sum >> 32, carried[lane] = 1;
            } else if (op == HIGH) {
                int64_t product = (int64_t)(int32_t)get(lane, a, &bad) * (int32_t)get(lane, c, &bad);
                bad |= !carried[lane];
                v = (uint64_t)product >> 32, v += constant(n, &bad) + (uint32_t)carry[lane];
            } else if (op == LOAD || op == STORE) {
                uint64_t at = (uint64_t)get(lane, a + 1, &bad) << 32 | get(lane, a, &bad);
                unsigned char *host = resolve(at, 4);
                if (bad) return LAUNCH_FAILED;
                if (at % 4 || !host) return ILLEGAL_ADDRESS;
                if (op == LOAD) memcpy(&v, host, 4);
                else v = get(lane, to, &bad), target[lane] = host;
            } else if (op == PUT || op == GET) {
                uint32_t at = get(lane, a, &bad), put = op == PUT ? get(lane, to, &bad) : 0;
                if (bad) return LAUNCH_FAILED;
                if (at % 4 || at >= exchange.shared || at / 4 >= CELLS) return ILLEGAL_ADDRESS;
                int raced = cells[at / 4].phase == phase && cells[at / 4].by != lane;
                if (raced || (op == GET && !cells[at / 4].phase)) return LAUNCH_FAILED;
                if (op == GET) v = cells[at / 4].value;
                else cells[at / 4].value = put, cells[at / 4].by = lane, cells[at / 4].phase = phase;
            } else v = get((lane & ~(WARP - 1)) | ((lane ^ n) & (WARP - 1)), a, &bad);  // SHUFFLE
            out[lane] = v;
        }
        if (bad) return LAUNCH_FAILED;
        // Written once every lane has read and passed, as a shuffle needs.
        for (int lane = 0; lane < LANES; ++lane) {
            if (op == STORE) memcpy(target[lane], &out[lane], 4);
            if (writes) registers.value[lane][to] = out[lane], registers.known[lane][to] = 1;
        }
    }
    return LAUNCH_FAILED;  // No exit.
}
#undef TO
#undef A
#undef C

static CUresult exchange_run(void) {
    size_t bytes = 4 * (size_t)LANES * sent.blocks;
    const unsigned char *input = resolve(sent.cells[0], bytes);
    if (input) dump("input", input, bytes);
    for (unsigned block = 0; block < sent.blocks; ++block) {
        CUresult code = run_block(block);
        if (code) return code;
    }
    const unsigned char *output = resolve(sent.cells[1], bytes);
    if (output) dump("output", output, bytes);
    ++kernels;
    return OK;
}
