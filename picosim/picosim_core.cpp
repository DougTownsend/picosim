/**
 * picosim_core.cpp — ARMv6-M (Cortex-M0+) CPU core in C++
 *
 * Exposes a CPUCore class to Python via pybind11.
 * Memory is the RP2040's: ROM at 0x00000000, XIP flash at 0x10000000
 * (picosim's OS, then the program's code and constants) and SRAM at
 * 0x20000000-0x20041FFF (its data and stack, also seen bank by bank at
 * 0x21000000-0x2103FFFF) live in C++; every other address is
 * dispatched to Python callbacks for GPIO etc.
 * SVC syscalls are also dispatched to a Python callback.
 */

#include <pybind11/pybind11.h>
#include <pybind11/functional.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <map>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <stdexcept>
#include <string>
#include <vector>

namespace py = pybind11;

// ── cycle-level trace records ────────────────────────────────────────────────

enum ChangeKind { CH_REG = 0, CH_FLAG = 1, CH_DP = 2, CH_MEM = 3, CH_IO = 4 };

struct Change {
    int         kind;
    std::string name;
    uint32_t    old_v, new_v;
    uint32_t    addr;
    int         width;
};

struct CycleInfo {
    std::string state, phase, desc;
    std::vector<std::string> signals;
    bool        has_bus = false;
    uint32_t    bus = 0;
    int         branch = -1;       // -1 n/a, 0 not taken, 1 taken
    uint32_t    insn_addr = 0;
    int         index = 0;         // cycle number within the instruction
    int         total = -1;        // cycles in this instruction (-1 until decoded)
    bool        last = false;      // final cycle of the instruction
    std::vector<Change> changes;
};

struct MemWrite { uint32_t addr; int width; uint32_t old_v; bool io; uint32_t val; };

// ── the memory map ───────────────────────────────────────────────────────────
// The RP2040's memories, at their real addresses.  Stores into ROM or flash
// stop the program (see write_fault); everything else is an I/O register,
// handled in Python (an address no peripheral claims is a bus fault there).
static const uint32_t ROM_BASE   = 0x00000000u, ROM_SIZE   = 0x4000u;    // 16 KB boot ROM (empty here)
static const uint32_t FLASH_BASE = 0x10000000u, FLASH_SIZE = 0x200000u;  // 2 MB XIP flash: the OS, the program
static const uint32_t SRAM_BASE  = 0x20000000u, SRAM_SIZE  = 0x42000u;   // 264 KB: data and the stack
static const uint8_t  FLASH_ERASED = 0xFF;      // flash past the program reads as erased

// SRAM0-3, the four 64 KB banks, are word-striped at 0x20000000-0x2003FFFF
// (RP2040 datasheet 2.6.2, Table 9): striped address A is bank (A >> 2) & 3,
// word (A - 0x20000000) >> 4 of that bank.  The same banks are also seen
// one after another, without striping, at 0x21000000 + bank * 0x10000 (the
// SDK's SRAM0_BASE-SRAM3_BASE).  Measured on a Pico (hwfacts/memory_map.json,
// "sram"): tags written there read back through the striped window by that
// rule; 0x21040000 (past SRAM3) faults.  SRAM4 and SRAM5 (0x20040000,
// 0x20041000) are not striped and have no second view.  picosim keeps one
// copy of SRAM, in striped order, and maps the non-striped view onto it.
static const uint32_t SRAM_NS_BASE = 0x21000000u, SRAM_NS_SIZE = 0x40000u;

enum MemKind { MK_IO = 0, MK_ROM = 1, MK_FLASH = 2, MK_SRAM = 3, MK_SRAM_NS = 4 };

static int mem_kind(uint32_t addr) {
    if (addr - ROM_BASE < ROM_SIZE) return MK_ROM;
    if (addr - FLASH_BASE < FLASH_SIZE) return MK_FLASH;
    if (addr - SRAM_BASE < SRAM_SIZE) return MK_SRAM;
    if (addr - SRAM_NS_BASE < SRAM_NS_SIZE) return MK_SRAM_NS;
    return MK_IO;
}

// Where a byte of the non-striped view is in the striped SRAM: bank b's
// word w (0x21000000 + b * 0x10000 + w * 4) is striped word w * 4 + b.
static inline uint32_t ns_sram_offset(uint32_t addr) {
    uint32_t o = addr - SRAM_NS_BASE;
    return ((o & 0xFFFCu) << 2) | ((o >> 14) & 0xCu) | (o & 3u);
}

// Exceptions that stop the program, by what the stop means (picosim/cpu.py
// stop_reason): HardwareFault, where the Pico would take a HardFault too;
// TeachingStop, where the Pico would go on but picosim stops to show the
// mistake (a store into ROM or flash).  Python sees both as RuntimeError.
struct HardwareFault : std::runtime_error { using std::runtime_error::runtime_error; };
struct TeachingStop  : std::runtime_error { using std::runtime_error::runtime_error; };

// ── performance profiling ────────────────────────────────────────────────────
// Data accesses (not instruction fetches) are classified by where they go on
// the RP2040: memory (ROM, flash or SRAM, zero wait states), the SIO block on
// the single-cycle IOPORT (0xD0000000-0xDFFFFFFF), the APB peripherals
// (0x40000000-0x4FFFFFFF, which have bus wait states) or other AHB space.
enum Region { RG_RAM = 0, RG_SIO = 1, RG_APB = 2, RG_AHB = 3 };

static int region_of(uint32_t addr) {
    if (mem_kind(addr) != MK_IO) return RG_RAM;
    if ((addr & 0xF0000000u) == 0xD0000000u) return RG_SIO;
    if ((addr & 0xF0000000u) == 0x40000000u) return RG_APB;
    return RG_AHB;
}

// Code is profiled in 0x8000 halfword slots: the first 64 KB of flash, where
// the OS and the program are.  Code anywhere else (SRAM, ROM, deeper in
// flash) has NO_SLOT: it is profiled by address in a map instead (slower,
// and rare: code a program copies to SRAM, a replayed hardware case), and
// it has no heat-map trace code.
static const uint32_t CODE_SLOTS = 0x8000u, NO_SLOT = 0xFFFFFFFFu;

static uint32_t code_slot(uint32_t addr) {
    uint32_t off = addr - FLASH_BASE;
    return off < CODE_SLOTS * 2 ? off >> 1 : NO_SLOT;
}

static uint32_t slot_addr(uint32_t slot) { return FLASH_BASE + slot * 2; }

// One completed instruction.
struct InsnRec {
    uint64_t seq;            // instruction number (CPUCore::steps when it completed)
    uint32_t addr;
    uint16_t hw1, hw2;
    bool     branched;       // the PC did not move on to the next instruction
    bool     cond_taken;     // a B<cond> whose condition was true
    uint8_t  reads[4];       // data reads per Region
    uint8_t  writes[4];      // data writes per Region
};

// Totals for every execution of the instruction at one address.
struct AddrProf {
    uint64_t execs = 0, branched = 0, taken = 0;
    uint64_t reads[4] = {0, 0, 0, 0}, writes[4] = {0, 0, 0, 0};
    uint16_t hw1 = 0, hw2 = 0;
};

static std::string hex32(uint32_t v) {
    char b[16]; std::snprintf(b, sizeof b, "0x%08X", v); return b;
}
static std::string hex16(uint32_t v) {
    char b[16]; std::snprintf(b, sizeof b, "0x%04X", v & 0xFFFF); return b;
}
// Short hex for messages: 0x3004, 0x40014000.
static std::string hexs(uint32_t v) {
    char b[16]; std::snprintf(b, sizeof b, "0x%X", v); return b;
}
static const char* REGN[16] = {"R0","R1","R2","R3","R4","R5","R6","R7",
                               "R8","R9","R10","R11","R12","SP","LR","PC"};

// ── helpers ──────────────────────────────────────────────────────────────────

static inline uint32_t u32(int64_t v) { return (uint32_t)(v & 0xFFFFFFFF); }

static inline int32_t s32(uint32_t v) { return (int32_t)v; }

static inline int32_t sign_extend(uint32_t v, int bits) {
    uint32_t sign = 1u << (bits - 1);
    return (v & sign) ? (int32_t)(v | (~0u << bits)) : (int32_t)v;
}

// ── CPUCore ──────────────────────────────────────────────────────────────────

class CPUCore {
public:
    // ── state ────────────────────────────────────────────────────────────────
    uint8_t  rom[ROM_SIZE];      // the OS (read-only to the program)
    uint8_t  sram[SRAM_SIZE];    // data and the stack
    std::vector<uint8_t> flash;  // the program, as loaded; the rest of flash reads FLASH_ERASED
    uint32_t regs[16];       // R0–R15 (R13=SP, R14=LR, R15=PC)
    int N, Z, C, V;          // APSR flags
    bool     halted;
    uint64_t steps;
    bool     trace;
    uint32_t _insn_addr;     // address of executing instruction (for PC reads)
    // strict: fault like the real Cortex-M0+ on unaligned data accesses and
    // on BX/BLX/POP to an address with bit 0 clear (both are HardFaults on
    // the Pico).  Scratch cores that only measure cycles turn it off.
    bool     strict = true;
    // rom_store_stop: an instruction's store into ROM stops picosim with a
    // teaching message (a real Pico ignores it, which hides the mistake).
    // Off, the store is dropped as on the chip and counted: Level 5's replay
    // turns it off to compare the rest of what such an instruction does.
    bool     rom_store_stop = true;
    uint64_t rom_stores_dropped = 0;
    // System registers that live outside the datapath (MRS / MSR / CPS).
    uint32_t PRIMASK = 0, CONTROL = 0, PSP = 0;
    // A BX/BLX/POP/LDM to an address with bit 0 clear: as on the RP2040
    // (Level 5, B4) the branch completes and the stop (the chip's INVSTATE
    // HardFault) comes when the target would run.  Dropped if the PC is
    // moved before then.
    bool        invstate_pending = false;
    uint32_t    invstate_pc = 0;
    std::string invstate_msg;

    // Python callbacks
    // peripheral_read(addr, nbytes) -> int
    std::function<uint32_t(uint32_t, int)> peripheral_read;
    // peripheral_write(addr, val, nbytes) -> None
    std::function<void(uint32_t, uint32_t, int)> peripheral_write;
    // svc_handler(num, regs[0..15]) -> None  (modifies regs in-place via array)
    std::function<void(int)> svc_handler;

    CPUCore() {
        std::memset(rom, 0, sizeof(rom));
        std::memset(sram, 0, sizeof(sram));
        std::memset(regs, 0, sizeof(regs));
        N = Z = C = V = 0;
        halted = false;
        steps = 0;
        trace = false;
        _insn_addr = 0;
    }

    // ── datapath state (cycle-level model, Chapter 7 teaching datapath) ──────
    uint32_t MAR = 0, MDR = 0, IR = 0, IR2 = 0, ALU_A = 0, ALU_B = 0, TMP = 0;
    uint64_t cycles = 0;
    std::vector<MemWrite>* mem_log = nullptr;

    // profiling (see InsnRec / AddrProf)
    static const size_t RECENT = 512;
    bool     count_data = false;      // data accesses are being counted
    bool     fetching = false;        // an instruction fetch is reading memory
    InsnRec  cur_rec{};               // the instruction in progress
    std::vector<InsnRec> recent = std::vector<InsnRec>(RECENT);
    uint64_t recent_n = 0;            // records written so far
    std::vector<AddrProf> prof = std::vector<AddrProf>(CODE_SLOTS);
    std::map<uint32_t, AddrProf> prof_other;   // code with NO_SLOT, by address

    // Instruction trace for the heat map's timeline (picosim/heat.py): one
    // uint16 per completed instruction, code_slot(address) << 1 | taken
    // (NO_TRACE for code with no slot).
    // Off until itrace_enable(cap); entries past the cap are not kept.
    std::vector<uint16_t> itrace;
    size_t   itrace_cap = 0;
    static const uint16_t NO_TRACE = 0xFFFF;   // never in the heat table: ends a timeline walk
    uint64_t itrace_dropped = 0;
    // heat_set_table(): for each trace code, the component indices used in
    // each of its clock cycles (an index repeats when used twice)
    std::vector<std::vector<std::vector<uint16_t>>> heat_cycles =
        std::vector<std::vector<std::vector<uint16_t>>>(0x10000);
    size_t   heat_ncomp = 0;

    void note_access(uint32_t addr, bool write) {
        if (!count_data) return;
        uint8_t* c = write ? cur_rec.writes : cur_rec.reads;
        int r = region_of(addr);
        if (c[r] < 255) c[r]++;
    }

    // ── live RP2040 cycle count (timing.py's m0plus machine) ─────────────────
    // m0_set_table() (from timing.install) hands over one code per 16-bit
    // encoding and the 32-bit rows: code = rule << 8 | n, rule 0 = no time
    // (SVC, BKPT), 1 = n cycles, 2 = load/store (2, 1 to the SIO, plus the
    // measured APB extras), 3 = multiply, 4 = B<cond> (1, 2 if taken).
    // finish_rec() adds each completed instruction's cycles to m0_cycles.
    bool     m0_ready = false;
    uint64_t m0_cycles = 0;           // RP2040 cycles of the completed instructions
    uint64_t m0_untimed = 0;          // completed instructions with no time (SVC, BKPT)
    int      m0_last = -1;            // the last instruction's cycles (-1: untimed)
    std::vector<uint16_t> m0_narrow;
    std::vector<std::vector<uint32_t>> m0_wide;
    int      m0_apb_load_extra = 0, m0_apb_store_extra = 0, m0_mul = 1;

    uint16_t m0_code(uint16_t hw1, uint16_t hw2, bool wide) const {
        if (!wide) return m0_narrow[hw1];
        for (const auto& w : m0_wide)
            if ((hw1 & w[0]) == w[1] && (hw2 & w[2]) == w[3]) return (uint16_t)w[4];
        return 0;
    }

    // The cycles of the instruction in cur_rec, or -1 when it has no time.
    int m0_insn_cycles(uint16_t hw1, uint16_t hw2, bool wide) const {
        uint16_t code = m0_code(hw1, hw2, wide);
        int n = code & 0xFF;
        switch (code >> 8) {
            case 1: return n;
            case 2: return 2 - (cur_rec.reads[RG_SIO] + cur_rec.writes[RG_SIO])
                          + m0_apb_load_extra * cur_rec.reads[RG_APB]
                          + m0_apb_store_extra * cur_rec.writes[RG_APB];
            case 3: return m0_mul;
            case 4: return 1 + (cur_rec.cond_taken ? 1 : 0);
            default: return -1;
        }
    }

    void begin_rec() {
        cur_rec = InsnRec{};
        cur_rec.addr = _insn_addr;
    }

    // Called once an instruction has completed (both execution paths).
    void finish_rec(uint16_t hw1, uint16_t hw2, bool wide) {
        cur_rec.seq = steps;
        cur_rec.hw1 = hw1;
        cur_rec.hw2 = wide ? hw2 : 0;
        cur_rec.branched = regs[15] != _insn_addr + (wide ? 4u : 2u);
        if (m0_ready) {
            m0_last = m0_insn_cycles(hw1, hw2, wide);
            if (m0_last < 0) m0_untimed++;
            else m0_cycles += (uint64_t)m0_last;
        }
        recent[recent_n % RECENT] = cur_rec;
        recent_n++;
        uint32_t slot = code_slot(_insn_addr);
        AddrProf& a = slot != NO_SLOT ? prof[slot] : prof_other[_insn_addr];
        a.execs++;
        a.branched += cur_rec.branched;
        a.taken += cur_rec.cond_taken;
        a.hw1 = cur_rec.hw1; a.hw2 = cur_rec.hw2;
        for (int i = 0; i < 4; ++i) { a.reads[i] += cur_rec.reads[i]; a.writes[i] += cur_rec.writes[i]; }
        if (itrace_cap) {
            if (itrace.size() < itrace_cap)
                itrace.push_back(slot == NO_SLOT ? NO_TRACE
                                 : (uint16_t)((slot << 1) | (cur_rec.cond_taken ? 1 : 0)));
            else
                itrace_dropped++;
        }
    }

    // Component use per bucket of `bucket` clock cycles over cycles
    // [start, end) of the traced run: a flat vector, bucket-major, of
    // heat_ncomp counts per bucket.  Cycles are numbered from the first
    // traced instruction; a trace code with no table entry ends the walk.
    std::vector<uint32_t> heat_timeline(uint64_t start, uint64_t end, uint64_t bucket) const {
        if (bucket == 0) bucket = 1;
        uint64_t nb = end > start ? (end - start + bucket - 1) / bucket : 0;
        std::vector<uint32_t> out(nb * heat_ncomp, 0);
        uint64_t t = 0;
        for (uint16_t code : itrace) {
            const auto& cyc = heat_cycles[code];
            if (cyc.empty()) break;
            uint64_t len = cyc.size();
            if (t + len <= start) { t += len; continue; }
            if (t >= end) break;
            for (uint64_t k = 0; k < len; ++k, ++t) {
                if (t < start || t >= end) continue;
                uint32_t* row = &out[((t - start) / bucket) * heat_ncomp];
                for (uint16_t ci : cyc[k]) if (ci < heat_ncomp) row[ci]++;
            }
        }
        return out;
    }

    // Total clock cycles the trace covers (codes with a table entry).
    uint64_t heat_trace_cycles() const {
        uint64_t t = 0;
        for (uint16_t code : itrace) {
            const auto& cyc = heat_cycles[code];
            if (cyc.empty()) break;
            t += cyc.size();
        }
        return t;
    }

    void reset_profile() {
        recent_n = 0;
        for (auto& a : prof) a = AddrProf{};
        prof_other.clear();
    }

    // ── register helpers ─────────────────────────────────────────────────────

    uint32_t get_pc() const { return regs[15]; }
    void     set_pc(uint32_t v) { regs[15] = v & 0xFFFFFFFF; }
    uint32_t get_sp() const { return regs[13]; }
    void     set_sp(uint32_t v) { regs[13] = v; }
    uint32_t get_lr() const { return regs[14]; }
    void     set_lr(uint32_t v) { regs[14] = v; }

    // Reading R15 as an operand gives the instruction's address + 4 (ARMv6-M
    // PC read value).  After fetch the PC register has advanced by 2 or 4;
    // _insn_addr holds the instruction's own address.  LDR (literal), ADR and
    // ADD Rd, PC, #imm round this down to a word boundary themselves (Align).
    uint32_t reg_read(int n) const {
        if (n == 15) return _insn_addr + 4;
        return regs[n];
    }

    void reg_write(int n, uint32_t v) {
        if (n == 15)
            regs[15] = v & 0xFFFFFFFEu;
        else
            regs[n] = v;
    }

    // ── memory access ────────────────────────────────────────────────────────

    bool is_peripheral(uint32_t addr) const { return mem_kind(addr) == MK_IO; }

    // One byte of ROM, flash or SRAM (0 for any other address: only an
    // unaligned access by a non-strict core can run off the end of one).
    uint8_t mem_get(uint32_t a) const {
        switch (mem_kind(a)) {
        case MK_ROM:   return rom[a - ROM_BASE];
        case MK_SRAM:  return sram[a - SRAM_BASE];
        case MK_SRAM_NS: return sram[ns_sram_offset(a)];
        case MK_FLASH: { uint32_t o = a - FLASH_BASE; return o < flash.size() ? flash[o] : FLASH_ERASED; }
        default:       return 0;
        }
    }
    // Store one byte (the loader and the debugger can write ROM and flash).
    void mem_set(uint32_t a, uint8_t v) {
        switch (mem_kind(a)) {
        case MK_ROM:  rom[a - ROM_BASE] = v; break;
        case MK_SRAM: sram[a - SRAM_BASE] = v; break;
        case MK_SRAM_NS: sram[ns_sram_offset(a)] = v; break;
        case MK_FLASH: {
            uint32_t o = a - FLASH_BASE;
            if (o >= flash.size()) flash.resize(o + 1, FLASH_ERASED);
            flash[o] = v;
            break;
        }
        default: break;
        }
    }

    // [addr, addr + n) lies inside one of ROM, flash, SRAM or SRAM's non-striped view.
    static bool in_one_memory(uint32_t addr, uint64_t n) {
        int k = mem_kind(addr);
        if (k == MK_IO || !n) return k != MK_IO;
        uint64_t base = k == MK_ROM ? ROM_BASE : k == MK_FLASH ? FLASH_BASE : k == MK_SRAM ? SRAM_BASE : SRAM_NS_BASE;
        uint64_t size = k == MK_ROM ? ROM_SIZE : k == MK_FLASH ? FLASH_SIZE : k == MK_SRAM ? SRAM_SIZE : SRAM_NS_SIZE;
        return (uint64_t)addr + n <= base + size;
    }

    // Memory is little-endian.
    uint32_t ram_get(uint32_t addr, int width) const {
        uint32_t v = 0;
        for (int i = 0; i < width; ++i) v |= (uint32_t)mem_get(addr + i) << (8 * i);
        return v;
    }
    void ram_put(uint32_t addr, int width, uint32_t v) {
        for (int i = 0; i < width; ++i) mem_set(addr + i, (uint8_t)(v >> (8 * i)));
    }

    // An instruction's store into ROM or flash.  Neither can be written by a
    // store on the RP2040: the ROM ignores it (measured on a Pico), and a
    // store into the flash window does not reach the flash chip.  picosim
    // stops there, so the program's mistake is seen where it happens.
    // Returns true if the store is to be dropped (ROM, rom_store_stop off).
    bool write_fault(uint32_t addr) {
        if (!count_data) return false;                 // the loader or the debugger
        int k = mem_kind(addr);
        if (k != MK_ROM && k != MK_FLASH) return false;
        if (k == MK_ROM && !rom_store_stop) { ++rom_stores_dropped; return true; }
        std::string where = k == MK_ROM
            ? "the Pico's boot ROM (0x00000000-0x00003FFF). It is read-only: the Pico ignores "
              "the store, so the value would silently not change"
            : "flash (0x10000000 and up), where the program's code and constants are. A store "
              "cannot write the Pico's flash, so the value would not be kept";
        throw TeachingStop(
            "Write to read-only memory: the instruction at " + hexs(_insn_addr) + " stores to " +
            hex32(addr) + ", in " + where + ". Put variables the program changes in .data "
            "(or .bss), which picosim places in SRAM at 0x20000000, as the Pico SDK does.");
    }

    // ARMv6-M has no unaligned accesses: an instruction's halfword or word
    // access to an address that is not a multiple of its size is a HardFault.
    void check_align(uint32_t addr, int width, bool write) const {
        if (!strict || !count_data || !(addr & (uint32_t)(width - 1))) return;
        const char* what = width == 4 ? "word (4 bytes)" : "halfword (2 bytes)";
        throw HardwareFault(
            "Unaligned access by the instruction at " + hexs(_insn_addr) + ": it " +
            (write ? "stores a " : "loads a ") + what + (write ? " to " : " from ") + hexs(addr) +
            ", which is not a multiple of " + std::to_string(width) + ". The Cortex-M0+ only does "
            "aligned accesses, so the Pico would stop with a HardFault here. Use LDRB/STRB for "
            "single bytes, or keep word data on a 4-byte boundary (.align 2).");
    }

    uint8_t  read8 (uint32_t addr) {
        note_access(addr, false);
        if (is_peripheral(addr)) {
            if (peripheral_read) return (uint8_t)peripheral_read(addr, 1);
            return 0;
        }
        return mem_get(addr);
    }

    uint16_t read16(uint32_t addr) {
        check_align(addr, 2, false);
        note_access(addr, false);
        if (is_peripheral(addr)) {
            if (peripheral_read) return (uint16_t)peripheral_read(addr, 2);
            return 0;
        }
        return (uint16_t)ram_get(addr, 2);
    }

    uint32_t read32(uint32_t addr) {
        check_align(addr, 4, false);
        note_access(addr, false);
        if (is_peripheral(addr)) {
            if (peripheral_read) return peripheral_read(addr, 4);
            return 0;
        }
        return ram_get(addr, 4);
    }

    // Checks and records a store; true if it is to be dropped (see write_fault).
    bool log_write(uint32_t addr, int width, uint32_t val) {
        if (width > 1) check_align(addr, width, true);
        bool drop = write_fault(addr);
        note_access(addr, true);
        if (mem_log) {
            if (is_peripheral(addr)) mem_log->push_back({addr, width, 0, true, val});
            else mem_log->push_back({addr, width, ram_get(addr, width), false, val});
        }
        return drop;
    }

    void write8 (uint32_t addr, uint32_t val) {
        if (log_write(addr, 1, val & 0xFF)) return;
        if (is_peripheral(addr)) {
            if (peripheral_write) peripheral_write(addr, val & 0xFF, 1);
            return;
        }
        mem_set(addr, (uint8_t)(val & 0xFF));
    }

    void write16(uint32_t addr, uint32_t val) {
        if (log_write(addr, 2, val & 0xFFFF)) return;
        if (is_peripheral(addr)) {
            if (peripheral_write) peripheral_write(addr, val & 0xFFFF, 2);
            return;
        }
        ram_put(addr, 2, val & 0xFFFF);
    }

    void write32(uint32_t addr, uint32_t val) {
        if (log_write(addr, 4, val)) return;
        if (is_peripheral(addr)) {
            if (peripheral_write) peripheral_write(addr, val, 4);
            return;
        }
        ram_put(addr, 4, val);
    }

    // BXWritePC: a BX, BLX or POP {PC} target must have bit 0 set (Thumb).
    // Bit 0 clear asks for ARM state, which the Cortex-M0+ does not have.
    // Measured on the RP2040 (Level 5, B4): the branch completes (PC = the
    // target, LR set for BLX) and the HardFault (INVSTATE) is taken at the
    // target, so picosim stops there, naming the branch that went there.
    // `popped`: the target came off the stack (POP {..., PC}).  A return
    // address saved by push {..., lr} always has bit 0 set (BL and BLX set
    // it), so an even value there almost always means the pop took back a
    // different word than the push saved: push and pop don't match.
    void bx_write_pc(uint32_t target, const std::string& how, bool popped = false) {
        regs[15] = target & 0xFFFFFFFEu;
        if (strict && !(target & 1)) {
            invstate_pending = true;
            invstate_pc = regs[15];
            std::string head = how + " at " + hexs(_insn_addr) + " jumped to " + hexs(target) +
                " with bit 0 clear. The Cortex-M0+ only runs Thumb code: like the Pico, picosim "
                "made the jump and stops here, where the Pico takes a HardFault (INVSTATE). ";
            invstate_msg = popped
                ? head + "The value came off the stack, but it is not a return address (those "
                  "have bit 0 set), so most likely push and pop don't match: the pop takes back "
                  "different registers than the push saved (for example push {r7, lr} but "
                  "pop {pc}). List the same registers in both, with pc in the pop where the push "
                  "has lr: push {r7, lr} ... pop {r7, pc}."
                : head + "A code address you jump to through a register needs bit 0 set: put "
                  ".thumb_func (or .type name, %function) before the label, so that "
                  "ldr Rn, =name gives name + 1.";
        }
    }

    // BX PC / BLX PC: the RP2040 faults AT the instruction (B4: all 16 cases;
    // no branch to PC+4, unlike a BX to another even address).
    std::string bx_pc_msg(bool link) const {
        return std::string(link ? "BLX" : "BX") + " PC at " + hexs(_insn_addr) +
               ": the PC as a branch register (UNPREDICTABLE on the Cortex-M0+). The Pico takes a "
               "HardFault at this instruction, so picosim stops here. To jump to a label, use "
               "b label (or bl label to call it).";
    }

    // The stop a bad branch left for the next instruction (see bx_write_pc).
    // Stays armed while the PC sits there, so stepping again stops again.
    void invstate_stop() {
        if (invstate_pending && regs[15] == invstate_pc) {
            _insn_addr = regs[15];
            throw HardwareFault(invstate_msg);
        }
        invstate_pending = false;
    }

    std::string undefined_msg(uint32_t enc, bool wide) const {
        char b[16]; std::snprintf(b, sizeof b, wide ? "0x%08X" : "0x%04X", enc);
        std::string head = std::string("Undefined instruction ") + b + " at " + hexs(_insn_addr);
        // 0xFFFF in flash is erased flash: nothing was loaded there, so the
        // program ran past its last instruction (a function with no return).
        uint32_t first = wide ? enc >> 16 : enc;
        if (first == 0xFFFF && mem_kind(_insn_addr) == MK_FLASH)
            return head + ": this is empty (erased) flash, past the end of the program. main ran "
                   "off its end (no pop {…, pc} / bx lr at the end?). A function has to end by "
                   "returning: with pop {r7, pc} if it began with push {r7, lr}, or with bx lr. "
                   "The Pico would stop here with a HardFault too.";
        return head + ": this is not a Cortex-M0+ (ARMv6-M) instruction, so the Pico would stop with a "
               "HardFault. If it is data, keep it out of the path the program runs through.";
    }

    // ── flags ────────────────────────────────────────────────────────────────

    void update_nz(uint32_t r) {
        N = (r >> 31) & 1;
        Z = (r == 0) ? 1 : 0;
    }

    // ARM AddWithCarry(): every add, subtract and compare sets its flags from
    // this.  Subtraction is a + ~b + 1 (SUB, CMP) or a + ~b + C (SBC), so C is
    // the carry out of that sum ("no borrow").  V is set when both operands
    // have the same sign and the result's sign differs.
    uint32_t add_with_carry(uint32_t a, uint32_t b, int carry_in) {
        uint64_t sum = (uint64_t)a + b + (uint32_t)carry_in;
        uint32_t r = (uint32_t)sum;
        N = (r >> 31) & 1;
        Z = (r == 0) ? 1 : 0;
        C = (sum >> 32) & 1;
        V = (((a ^ r) & (b ^ r)) >> 31) & 1;
        return r;
    }

    void update_nzcv_add(uint32_t a, uint32_t b, uint64_t) { add_with_carry(a, b, 0); }
    void update_nzcv_sub(uint32_t a, uint32_t b, uint32_t)  { add_with_carry(a, ~b, 1); }

    // ── condition codes ──────────────────────────────────────────────────────

    bool check_cond(int cond) const {
        switch (cond & 0xF) {
        case 0x0: return Z;
        case 0x1: return !Z;
        case 0x2: return C;
        case 0x3: return !C;
        case 0x4: return N;
        case 0x5: return !N;
        case 0x6: return V;
        case 0x7: return !V;
        case 0x8: return C && !Z;
        case 0x9: return !C || Z;
        case 0xA: return N == V;
        case 0xB: return N != V;
        case 0xC: return !Z && (N == V);
        case 0xD: return Z || (N != V);
        default:  return true;  // AL
        }
    }

    // ── barrel shifter ───────────────────────────────────────────────────────

    struct ShiftResult { uint32_t val; int carry; };

    ShiftResult lsl(uint32_t val, int n) const {
        if (n == 0) return {val, C};
        if (n >= 32) { int c = (n == 32) ? (int)((val >> (32 - n)) & 1) : 0; return {0, c}; }
        int c = (val >> (32 - n)) & 1;
        return {val << n, c};
    }

    ShiftResult lsr(uint32_t val, int n) const {
        if (n == 0) return {val, C};
        if (n >= 32) { int c = (n == 32) ? (int)((val >> 31) & 1) : 0; return {0, c}; }
        int c = (val >> (n - 1)) & 1;
        return {val >> n, c};
    }

    ShiftResult asr(uint32_t val, int n) const {
        if (n == 0) return {val, C};
        if (n >= 32) { int c = (val >> 31) & 1; return {c ? 0xFFFFFFFF : 0u, c}; }
        int c = (val >> (n - 1)) & 1;
        return {u32(s32(val) >> n), c};
    }

    ShiftResult ror(uint32_t val, int n) const {
        n &= 31;
        if (n == 0) return {val, (int)((val >> 31) & 1)};
        uint32_t result = (val >> n) | (val << (32 - n));
        return {result, (int)((result >> 31) & 1)};
    }

    // ── Thumb modified immediate ─────────────────────────────────────────────

    struct ImmResult { uint32_t imm; int carry; };

    ImmResult thumb_expand_imm_c(uint32_t imm12) const {
        if (((imm12 >> 10) & 3) == 0) {
            int op = (imm12 >> 8) & 3;
            uint32_t val = imm12 & 0xFF;
            switch (op) {
            case 0: return {val, C};
            case 1: return {(val << 16) | val, C};
            case 2: return {(val << 24) | (val << 8), C};
            case 3: return {(val << 24) | (val << 16) | (val << 8) | val, C};
            }
        }
        uint32_t unrot = 0x80u | (imm12 & 0x7F);
        int n = (imm12 >> 7) & 0x1F;
        auto [result, c] = ror(unrot, n);
        return {result, c};
    }

    // ── fetch ────────────────────────────────────────────────────────────────

    uint16_t fetch16() {
        fetching = true;
        uint16_t hw;
        try { hw = read16(regs[15]); } catch (...) { fetching = false; throw; }
        fetching = false;
        regs[15] += 2;
        return hw;
    }

    static bool is_32bit_thumb(uint16_t hw) {
        return (hw >> 11) == 0x1D || (hw >> 11) == 0x1E || (hw >> 11) == 0x1F;
    }

    // ── step ─────────────────────────────────────────────────────────────────

    void step() {
        if (halted) return;
        if (in_insn) {   // finish a partially clocked instruction
            while (in_insn && !halted) step_cycle();
            return;
        }
        invstate_stop();
        steps++;
        _insn_addr = regs[15];
        begin_rec();

        uint16_t hw1 = fetch16();
        IR = hw1;
        if (is_32bit_thumb(hw1)) {
            uint16_t hw2 = fetch16();
            IR2 = hw2;
            uint32_t word = ((uint32_t)hw1 << 16) | hw2;
            if (strict && !is_v6m32(hw1, hw2)) { regs[15] = _insn_addr; throw HardwareFault(undefined_msg(word, true)); }
            cycles += insn_cycle_count(hw1, hw2);
            count_data = true;
            try { exec32(_insn_addr, word); } catch (...) { count_data = false; regs[15] = _insn_addr; throw; }
            count_data = false;
            finish_rec(hw1, hw2, true);
        } else {
            cycles += insn_cycle_count(hw1, 0);
            count_data = true;
            try { exec16(_insn_addr, hw1); } catch (...) { count_data = false; regs[15] = _insn_addr; throw; }
            count_data = false;
            finish_rec(hw1, 0, false);
        }
    }

    void check_halt() {
        if (regs[15] == 0xFFFFFFFEu) halted = true;
    }

    // ── run loop (releases GIL) ───────────────────────────────────────────────

    uint64_t run(int64_t max_steps = -1) {
        uint64_t count = 0;
        py::gil_scoped_release release;
        while (!halted) {
            step();
            check_halt();
            count++;
            if (max_steps >= 0 && (int64_t)count >= max_steps) break;
        }
        return count;
    }

    // The GUI's Run at full speed (review panel E2): like run(), but it
    // stops (a) at an address in `stops` (breakpoints, a Step over's return
    // address) once it has run at least one instruction, and (b) just before
    // an SVC #3 (getchar), so the server decides whether a key is waiting.
    // `stops` must be sorted.  Faults throw, as step() does.
    uint64_t run_until(int64_t max_steps, const std::vector<uint32_t>& stops) {
        uint64_t count = 0;
        py::gil_scoped_release release;
        while (!halted && (int64_t)count < max_steps) {
            const uint32_t pc = regs[15];
            if (count && std::binary_search(stops.begin(), stops.end(), pc)) break;
            if (mem_kind(pc) != MK_IO && mem_kind(pc + 1) != MK_IO &&
                (mem_get(pc) | (uint16_t)mem_get(pc + 1) << 8) == 0xDF03) break;
            step();
            check_halt();
            count++;
        }
        return count;
    }

    // ═════════════════════════════════════════════════════════════════════════
    //  16-bit Thumb instruction execution
    // ═════════════════════════════════════════════════════════════════════════

    void exec16(uint32_t addr, uint16_t hw) {
        int top5 = (hw >> 11) & 0x1F;
        int top4 = (hw >> 12) & 0xF;
        int top6 = (hw >> 10) & 0x3F;
        int top7 = (hw >>  9) & 0x7F;
        int top8 = (hw >>  8) & 0xFF;

        // ── Shift by immediate ─────────────────────────────────────────────
        if (top5 <= 2) {
            int op  = (hw >> 11) & 3;
            int imm = (hw >>  6) & 0x1F;
            int rm  = (hw >>  3) & 7;
            int rd  =  hw        & 7;
            if (op == 0) {       // LSL
                auto [r, c] = lsl(regs[rm], imm);
                if (imm) C = c;
                reg_write(rd, r); update_nz(r);
            } else if (op == 1) { // LSR
                int n = imm ? imm : 32;
                auto [r, c] = lsr(regs[rm], n);
                C = c; reg_write(rd, r); update_nz(r);
            } else {              // ASR
                int n = imm ? imm : 32;
                auto [r, c] = asr(regs[rm], n);
                C = c; reg_write(rd, r); update_nz(r);
            }
            return;
        }

        // ── ADD/SUB register/imm3 ──────────────────────────────────────────
        if (top5 == 3) {
            int op        = (hw >> 9) & 3;
            int rn_or_imm = (hw >> 6) & 7;
            int rn = (hw >> 3) & 7;
            int rd =  hw       & 7;
            uint32_t a = regs[rn];
            if (op == 0) {       // ADD Rd, Rn, Rm
                uint64_t r = (uint64_t)a + regs[rn_or_imm];
                update_nzcv_add(a, regs[rn_or_imm], r); reg_write(rd, (uint32_t)r);
            } else if (op == 1) { // SUB Rd, Rn, Rm
                uint32_t b = regs[rn_or_imm];
                uint32_t r = a - b; update_nzcv_sub(a, b, r); reg_write(rd, r);
            } else if (op == 2) { // ADD Rd, Rn, #imm3
                uint32_t b = (uint32_t)rn_or_imm;
                uint64_t r = (uint64_t)a + b;
                update_nzcv_add(a, b, r); reg_write(rd, (uint32_t)r);
            } else {              // SUB Rd, Rn, #imm3
                uint32_t b = (uint32_t)rn_or_imm;
                uint32_t r = a - b; update_nzcv_sub(a, b, r); reg_write(rd, r);
            }
            return;
        }

        // ── MOV/CMP/ADD/SUB Rd, #imm8 ────────────────────────────────────
        if (top5 >= 4 && top5 <= 7) {
            int op  = (hw >> 11) & 3;
            int rdn = (hw >>  8) & 7;
            uint32_t imm = hw & 0xFF;
            if (op == 0) {       // MOV
                reg_write(rdn, imm); update_nz(imm);
            } else if (op == 1) { // CMP
                uint32_t a = regs[rdn]; update_nzcv_sub(a, imm, a - imm);
            } else if (op == 2) { // ADD
                uint32_t a = regs[rdn];
                uint64_t r = (uint64_t)a + imm;
                update_nzcv_add(a, imm, r); reg_write(rdn, (uint32_t)r);
            } else {              // SUB
                uint32_t a = regs[rdn];
                uint32_t r = a - imm; update_nzcv_sub(a, imm, r); reg_write(rdn, r);
            }
            return;
        }

        // ── Data-processing ───────────────────────────────────────────────
        if (top6 == 0b010000) {
            int op  = (hw >> 6) & 0xF;
            int rm  = (hw >> 3) & 7;
            int rdn =  hw       & 7;
            uint32_t a = regs[rdn], b = regs[rm];
            switch (op) {
            case 0x0: { uint32_t r = a & b; update_nz(r); reg_write(rdn, r); break; }  // AND
            case 0x1: { uint32_t r = a ^ b; update_nz(r); reg_write(rdn, r); break; }  // EOR
            case 0x2: {  // LSL reg
                int n = b & 0xFF;
                auto [r, c] = lsl(a, n);
                if (n) C = c;
                update_nz(r); reg_write(rdn, r); break;
            }
            case 0x3: {  // LSR reg
                int n = b & 0xFF;
                auto [r, c] = lsr(a, n);
                if (n) C = c;
                update_nz(r); reg_write(rdn, r); break;
            }
            case 0x4: {  // ASR reg
                int n = b & 0xFF;
                auto [r, c] = asr(a, n);
                if (n) C = c;
                update_nz(r); reg_write(rdn, r); break;
            }
            case 0x5: {  // ADC
                uint32_t r = add_with_carry(a, b, C); reg_write(rdn, r); break;
            }
            case 0x6: {  // SBC
                uint32_t r = add_with_carry(a, ~b, C); reg_write(rdn, r); break;
            }
            case 0x7: {  // ROR
                int n = b & 0xFF;
                auto [r, c] = ror(a, n);
                if (n) C = c;
                update_nz(r); reg_write(rdn, r); break;
            }
            case 0x8: { uint32_t r = a & b; update_nz(r); break; }  // TST
            case 0x9: { uint32_t r = 0u - b; update_nzcv_sub(0, b, r); reg_write(rdn, r); break; } // NEG
            case 0xA: { uint32_t r = a - b; update_nzcv_sub(a, b, r); break; }  // CMP
            case 0xB: { uint64_t r = (uint64_t)a + b; update_nzcv_add(a, b, r); break; }  // CMN
            case 0xC: { uint32_t r = a | b; update_nz(r); reg_write(rdn, r); break; }  // ORR
            case 0xD: { uint32_t r = u32((uint64_t)a * b); update_nz(r); reg_write(rdn, r); break; } // MUL
            case 0xE: { uint32_t r = a & ~b; update_nz(r); reg_write(rdn, r); break; }  // BIC
            case 0xF: { uint32_t r = ~b; update_nz(r); reg_write(rdn, r); break; }  // MVN
            }
            return;
        }

        // ── Special data / BX ──────────────────────────────────────────────
        if (top6 == 0b010001) {
            int op  = (hw >> 8) & 3;
            int dn  = (hw >> 7) & 1;
            int rm  = (hw >> 3) & 0xF;
            int rdn = (dn << 3) | (hw & 7);
            if (op == 0) {       // ADD high reg
                reg_write(rdn, reg_read(rdn) + reg_read(rm));
            } else if (op == 1) { // CMP high reg
                uint32_t a = reg_read(rdn), b = reg_read(rm);
                update_nzcv_sub(a, b, a - b);
            } else if (op == 2) { // MOV high reg
                reg_write(rdn, reg_read(rm));
            } else {              // BX / BLX
                if (rm == 15 && strict) throw HardwareFault(bx_pc_msg(dn));
                uint32_t target = reg_read(rm);
                uint32_t ret = regs[15] | 1;   // BLX: pc already advanced
                bx_write_pc(target, std::string(dn ? "BLX " : "BX ") + REGN[rm] + " (= " + hexs(target) + ")");
                if (dn) set_lr(ret);
            }
            return;
        }

        // ── LDR literal ────────────────────────────────────────────────────
        if (top5 == 0b01001) {
            int rt  = (hw >> 8) & 7;
            uint32_t imm = (uint32_t)(hw & 0xFF) << 2;
            uint32_t base = reg_read(15) & ~3u;
            reg_write(rt, read32(base + imm));
            return;
        }

        // ── Load/store register offset ─────────────────────────────────────
        if (top4 == 0b0101) {
            int opA = (hw >> 9) & 7;
            int rm  = (hw >> 6) & 7;
            int rn  = (hw >> 3) & 7;
            int rt  =  hw       & 7;
            uint32_t addr2 = regs[rn] + regs[rm];
            switch (opA) {
            case 0: write32(addr2, regs[rt]); break;     // STR
            case 1: write16(addr2, regs[rt]); break;     // STRH
            case 2: write8 (addr2, regs[rt]); break;     // STRB
            case 3: reg_write(rt, u32((int32_t)(int8_t)read8(addr2))); break;  // LDRSB
            case 4: reg_write(rt, read32(addr2)); break; // LDR
            case 5: reg_write(rt, read16(addr2)); break; // LDRH
            case 6: reg_write(rt, read8 (addr2)); break; // LDRB
            case 7: { // LDRSH
                uint16_t v = read16(addr2);
                reg_write(rt, u32((int32_t)(int16_t)v));
                break;
            }
            }
            return;
        }

        // ── Load/store immediate offset ────────────────────────────────────
        if (top4 == 0b0110 || top4 == 0b0111 || top4 == 0b1000) {
            int op  = (hw >> 11) & 3;
            int imm = (hw >>  6) & 0x1F;
            int rn  = (hw >>  3) & 7;
            int rt  =  hw        & 7;
            if (top4 == 0b0110) {      // STR/LDR word
                uint32_t addr2 = regs[rn] + ((uint32_t)imm << 2);
                if (op & 1) reg_write(rt, read32(addr2));
                else        write32(addr2, regs[rt]);
            } else if (top4 == 0b0111) { // STRB/LDRB
                uint32_t addr2 = regs[rn] + (uint32_t)imm;
                if (op & 1) reg_write(rt, read8(addr2));
                else        write8(addr2, regs[rt]);
            } else {                    // STRH/LDRH
                uint32_t addr2 = regs[rn] + ((uint32_t)imm << 1);
                if (op & 1) reg_write(rt, read16(addr2));
                else        write16(addr2, regs[rt]);
            }
            return;
        }

        // ── SP-relative load/store ─────────────────────────────────────────
        if (top4 == 0b1001) {
            int l   = (hw >> 11) & 1;
            int rt  = (hw >>  8) & 7;
            uint32_t imm = (uint32_t)(hw & 0xFF) << 2;
            uint32_t addr2 = regs[13] + imm;
            if (l) reg_write(rt, read32(addr2));
            else   write32(addr2, regs[rt]);
            return;
        }

        // ── ADD PC/SP ──────────────────────────────────────────────────────
        if (top5 == 0b10100) {   // ADD Rd, PC, #imm8*4
            int rd  = (hw >> 8) & 7;
            uint32_t imm = (uint32_t)(hw & 0xFF) << 2;
            reg_write(rd, (reg_read(15) & ~3u) + imm);
            return;
        }
        if (top5 == 0b10101) {   // ADD Rd, SP, #imm8*4
            int rd  = (hw >> 8) & 7;
            uint32_t imm = (uint32_t)(hw & 0xFF) << 2;
            reg_write(rd, regs[13] + imm);
            return;
        }

        // ── Miscellaneous ──────────────────────────────────────────────────
        if (top8 == 0b10110000) {  // ADD/SUB SP, #imm7
            int sign = (hw >> 7) & 1;
            uint32_t imm = (uint32_t)(hw & 0x7F) << 2;
            if (sign) regs[13] -= imm;
            else      regs[13] += imm;
            return;
        }

        if (top8 == 0b10110010) {  // SXTH/SXTB/UXTH/UXTB
            int op = (hw >> 6) & 3;
            int rm = (hw >> 3) & 7;
            int rd =  hw       & 7;
            uint32_t v = regs[rm];
            switch (op) {
            case 0: reg_write(rd, u32((int32_t)(int16_t)(v & 0xFFFF))); break; // SXTH
            case 1: reg_write(rd, u32((int32_t)(int8_t) (v & 0xFF)));   break; // SXTB
            case 2: reg_write(rd, v & 0xFFFF); break;  // UXTH
            case 3: reg_write(rd, v & 0xFF);   break;  // UXTB
            }
            return;
        }

        if (top8 == 0b10111010) {  // REV/REV16/REVSH
            int op = (hw >> 6) & 3;
            int rm = (hw >> 3) & 7;
            int rd =  hw       & 7;
            uint32_t v = regs[rm];
            if (op == 0) {        // REV
                reg_write(rd, ((v & 0xFF) << 24) | (((v >> 8) & 0xFF) << 16) |
                              (((v >> 16) & 0xFF) << 8) | ((v >> 24) & 0xFF));
            } else if (op == 1) { // REV16
                reg_write(rd, (((v >> 8) & 0xFF) | ((v & 0xFF) << 8)) |
                              ((((v >> 24) & 0xFF) << 16) | (((v >> 16) & 0xFF) << 24)));
            } else if (op == 3) { // REVSH
                uint32_t r = (((v >> 8) & 0xFF) | ((v & 0xFF) << 8));
                reg_write(rd, u32((int32_t)(int16_t)(r & 0xFFFF)));
            } else {
                throw HardwareFault(undefined_msg(hw, false));
            }
            return;
        }

        // ── PUSH ──────────────────────────────────────────────────────────
        if (top7 == 0b1011010) {
            int lr_bit = (hw >> 8) & 1;
            int rlist  =  hw       & 0xFF;
            if (!lr_bit && !rlist) {   // PUSH {}: UNPREDICTABLE; the RP2040 stores LR at [SP], SP unchanged (B3)
                write32(regs[13], regs[14]);
                return;
            }
            // push highest register first
            if (lr_bit) { regs[13] -= 4; write32(regs[13], regs[14]); }
            for (int i = 7; i >= 0; --i) {
                if (rlist & (1 << i)) { regs[13] -= 4; write32(regs[13], regs[i]); }
            }
            return;
        }

        // ── POP ───────────────────────────────────────────────────────────
        if (top8 == 0b10111101) {  // POP {rlist, PC}
            int pc_bit = (hw >> 8) & 1;
            int rlist  =  hw       & 0xFF;
            for (int i = 0; i < 8; ++i) {
                if (rlist & (1 << i)) { reg_write(i, read32(regs[13])); regs[13] += 4; }
            }
            if (pc_bit) {
                uint32_t target = read32(regs[13]);
                bx_write_pc(target, "POP {PC}", true);
                regs[13] += 4;
            }
            return;
        }
        if (top8 == 0b10111100) {  // POP {rlist} (no PC)
            int rlist = hw & 0xFF;
            if (!rlist) {              // POP {}: UNPREDICTABLE; the RP2040 loads PC from [SP], SP unchanged (B1)
                bx_write_pc(read32(regs[13]), "POP {} (an empty register list, UNPREDICTABLE)");
                return;
            }
            for (int i = 0; i < 8; ++i) {
                if (rlist & (1 << i)) { reg_write(i, read32(regs[13])); regs[13] += 4; }
            }
            return;
        }

        // ── BKPT ──────────────────────────────────────────────────────────
        if (top8 == 0b10111110) {
            halted = true;
            return;
        }

        // ── Hints: NOP, YIELD, WFE, WFI, SEV ───────────────────────────────
        // picosim has no interrupts or events, so WFI and WFE simply go on.
        // BFxy with y != 0 is IT, which ARMv6-M does not have.
        if (top8 == 0b10111111 && !(hw & 0xF)) return;

        // ── CPSIE i / CPSID i: PRIMASK (no interrupts are simulated) ───────
        // The RP2040 ignores bits 3:0 (should be 0010): 0xB660-0xB67F all act (B1).
        if ((hw & 0xFFE0) == 0xB660) { PRIMASK = (hw >> 4) & 1; return; }

        // ── STM / LDM ─────────────────────────────────────────────────────
        if (top5 == 0b11000) {   // STMIA
            int rn    = (hw >> 8) & 7;
            int rlist =  hw       & 0xFF;
            if (!rlist) {              // STM Rn!,{}: UNPREDICTABLE; the RP2040 stores LR at [Rn] and
                write32(regs[rn], regs[14]);   // adds 4 to Rn (B1: Rn + 4; B3: the word stored = LR, 2 of 2)
                regs[rn] += 4;
                return;
            }
            uint32_t addr2 = regs[rn];
            for (int i = 0; i < 8; ++i) {
                if (rlist & (1 << i)) { write32(addr2, regs[i]); addr2 += 4; }
            }
            regs[rn] = addr2;
            return;
        }
        if (top5 == 0b11001) {   // LDMIA
            int rn    = (hw >> 8) & 7;
            int rlist =  hw       & 0xFF;
            if (!rlist) {              // LDM Rn!,{}: UNPREDICTABLE; the RP2040 loads PC from [Rn], Rn unchanged (B1)
                bx_write_pc(read32(regs[rn]), "LDM " + std::string(REGN[rn]) + "!, {} (an empty register list, UNPREDICTABLE)");
                return;
            }
            uint32_t addr2 = regs[rn];
            for (int i = 0; i < 8; ++i) {
                if (rlist & (1 << i)) { reg_write(i, read32(addr2)); addr2 += 4; }
            }
            if (!(rlist & (1 << rn))) regs[rn] = addr2;  // writeback if Rn not in list
            return;
        }

        // ── Conditional branch / SVC ──────────────────────────────────────
        if (top4 == 0b1101) {
            int cond = (hw >> 8) & 0xF;
            if (cond == 0xF) { exec_svc(hw & 0xFF); return; }
            if (cond == 0xE) throw HardwareFault(undefined_msg(hw, false));
            int32_t offset = sign_extend(hw & 0xFF, 8) * 2;
            if (check_cond(cond)) {
                cur_rec.cond_taken = true;
                set_pc(u32((int32_t)(regs[15] + 2) + offset));
            }
            return;
        }

        // ── Unconditional branch ──────────────────────────────────────────
        if (top5 == 0b11100) {
            int32_t offset = sign_extend(hw & 0x7FF, 11) * 2;
            set_pc(u32((int32_t)(regs[15] + 2) + offset));
            return;
        }

        (void)addr;
        throw HardwareFault(undefined_msg(hw, false));
    }

    // ═════════════════════════════════════════════════════════════════════════
    //  32-bit Thumb-2 instruction execution
    // ═════════════════════════════════════════════════════════════════════════

    void exec32(uint32_t addr, uint32_t word) {
        uint16_t hw1 = (word >> 16) & 0xFFFF;
        uint16_t hw2 =  word        & 0xFFFF;

        // ── DSB / DMB / ISB: picosim has no caches or buffers to wait for ──
        if (is_barrier(hw1, hw2)) return;
        if (is_mrs(hw1, hw2)) {
            int rd = (hw2 >> 8) & 0xF;
            mrs_write(rd, sysreg_read(hw2 & 0xFF));
            return;
        }
        if (is_msr(hw1, hw2)) {
            int rn = hw1 & 0xF;
            sysreg_write(hw2 & 0xFF, reg_read(rn));
            return;
        }

        // ── BL (T1) ──────────────────────────────────────────────────────
        if ((hw1 & 0xF800) == 0xF000 && (hw2 & 0xD000) == 0xD000) {
            uint32_t S  = (hw1 >> 10) & 1;
            uint32_t imm10 = hw1 & 0x3FF;
            uint32_t J1 = (hw2 >> 13) & 1;
            uint32_t J2 = (hw2 >> 11) & 1;
            uint32_t imm11 = hw2 & 0x7FF;
            uint32_t I1 = (~(J1 ^ S)) & 1;
            uint32_t I2 = (~(J2 ^ S)) & 1;
            int32_t offset = sign_extend(
                (S << 24) | (I1 << 23) | (I2 << 22) | (imm10 << 12) | (imm11 << 1), 25);
            set_lr(regs[15] | 1);
            set_pc(u32((int32_t)regs[15] + offset));
            return;
        }

        // ── BLX (T2) ─────────────────────────────────────────────────────
        if ((hw1 & 0xF800) == 0xF000 && (hw2 & 0xD000) == 0xC000) {
            uint32_t S  = (hw1 >> 10) & 1;
            uint32_t imm10H = hw1 & 0x3FF;
            uint32_t J1 = (hw2 >> 13) & 1;
            uint32_t J2 = (hw2 >> 11) & 1;
            uint32_t imm10L = (hw2 >> 1) & 0x3FF;
            uint32_t I1 = (~(J1 ^ S)) & 1;
            uint32_t I2 = (~(J2 ^ S)) & 1;
            int32_t offset = sign_extend(
                (S << 24) | (I1 << 23) | (I2 << 22) | (imm10H << 12) | (imm10L << 2), 25);
            set_lr(regs[15] | 1);
            set_pc((u32((int32_t)regs[15] + offset)) & ~3u);
            return;
        }

        // ── Load/store multiple (32-bit) ──────────────────────────────────
        if ((hw1 & 0xFE50) == 0xE810) {
            int l     = (hw1 >> 4) & 1;
            int w     = (hw1 >> 5) & 1;
            int rn    = hw1 & 0xF;
            int rlist = hw2;
            uint32_t addr2 = regs[rn];
            if (!l) {   // STM
                for (int i = 0; i < 16; ++i) {
                    if (rlist & (1 << i)) { write32(addr2, regs[i]); addr2 += 4; }
                }
                if (w) regs[rn] = addr2;
            } else {    // LDM
                for (int i = 0; i < 16; ++i) {
                    if (rlist & (1 << i)) { reg_write(i, read32(addr2)); addr2 += 4; }
                }
                if (w && !(rlist & (1 << rn))) regs[rn] = addr2;
            }
            return;
        }

        // ── Data processing (modified immediate) ──────────────────────────
        if ((hw1 & 0xFA00) == 0xF000 && !(hw2 & 0x8000)) {
            int op4 = (hw1 >> 5) & 0xF;
            int S   = (hw1 >> 4) & 1;
            int rn  = hw1 & 0xF;
            int rd  = (hw2 >> 8) & 0xF;
            uint32_t imm3_8 = (((uint32_t)(hw2 >> 12) & 7) << 8) | (hw2 & 0xFF);
            uint32_t imm12  = (((uint32_t)(hw1 >> 10) & 1) << 11) | imm3_8;
            auto [imm, c]   = thumb_expand_imm_c(imm12);
            uint32_t rn_val = (rn != 15) ? regs[rn] : 0;

            switch (op4) {
            case 0x0: {  // AND / TST
                uint32_t r = rn_val & imm;
                if (S) { update_nz(r); C = c; }
                if (rd != 15) reg_write(rd, r);
                break;
            }
            case 0x1: {  // BIC
                uint32_t r = rn_val & ~imm;
                if (S) { update_nz(r); C = c; }
                reg_write(rd, r); break;
            }
            case 0x2: {  // ORR / MOV
                uint32_t r = (rn != 15) ? (rn_val | imm) : imm;
                if (S) { update_nz(r); C = c; }
                reg_write(rd, r); break;
            }
            case 0x3: {  // ORN / MVN
                uint32_t r = (rn != 15) ? (rn_val | ~imm) : ~imm;
                if (S) { update_nz(r); C = c; }
                reg_write(rd, r); break;
            }
            case 0x4: {  // EOR / TEQ
                uint32_t r = rn_val ^ imm;
                if (S) { update_nz(r); C = c; }
                if (rd != 15) reg_write(rd, r);
                break;
            }
            case 0x8: {  // ADD / CMN
                uint64_t r = (uint64_t)rn_val + imm;
                if (S) update_nzcv_add(rn_val, imm, r);
                if (rd != 15) reg_write(rd, (uint32_t)r);
                break;
            }
            case 0xA: {  // ADC
                int cin = C;
                uint32_t r = (uint32_t)((uint64_t)rn_val + imm + cin);
                if (S) add_with_carry(rn_val, imm, cin);
                reg_write(rd, r); break;
            }
            case 0xB: {  // SBC
                int cin = C;
                uint32_t r = (uint32_t)((uint64_t)rn_val + ~imm + cin);
                if (S) add_with_carry(rn_val, ~imm, cin);
                reg_write(rd, r); break;
            }
            case 0xD: {  // SUB / CMP
                uint32_t r = rn_val - imm;
                if (S) update_nzcv_sub(rn_val, imm, r);
                if (rd != 15) reg_write(rd, r);
                break;
            }
            case 0xE: {  // RSB
                uint32_t r = imm - rn_val;
                if (S) update_nzcv_sub(imm, rn_val, r);
                reg_write(rd, r); break;
            }
            }
            return;
        }

        // ── Data processing (plain binary immediate) ───────────────────────
        if ((hw1 & 0xFB50) == 0xF200) {
            int op4  = (hw1 >> 5) & 0xF;
            int rn   = hw1 & 0xF;
            int rd   = (hw2 >> 8) & 0xF;
            uint32_t i    = (hw1 >> 10) & 1;
            uint32_t imm3 = (hw2 >> 12) & 7;
            uint32_t imm8 = hw2 & 0xFF;
            uint32_t imm  = (i << 11) | (imm3 << 8) | imm8;
            uint32_t rn_val = rn == 15 ? (reg_read(15) & ~3u) : reg_read(rn);
            switch (op4) {
            case 0x0:  // ADD #imm12 / ADR
                reg_write(rd, rn_val + imm); break;
            case 0x4: {  // MOVW
                uint32_t imm16 = ((uint32_t)(hw1 & 0xF) << 12) |
                                 (((uint32_t)(hw1 >> 10) & 1) << 11) |
                                 (((uint32_t)(hw2 >> 12) & 7) << 8) |
                                 (hw2 & 0xFF);
                reg_write(rd, imm16); break;
            }
            case 0x6:  // SUB #imm12
                reg_write(rd, rn_val - imm); break;
            case 0xA:  // ADR (SUB from PC)
                reg_write(rd, (regs[15] & ~3u) - imm); break;
            case 0xC: {  // MOVT
                uint32_t imm16 = ((uint32_t)(hw1 & 0xF) << 12) |
                                 (((uint32_t)(hw1 >> 10) & 1) << 11) |
                                 (((uint32_t)(hw2 >> 12) & 7) << 8) |
                                 (hw2 & 0xFF);
                reg_write(rd, (regs[rd] & 0xFFFF) | (imm16 << 16)); break;
            }
            }
            return;
        }

        // ── Load/store (32-bit encodings) ──────────────────────────────────
        if ((hw1 & 0xFE00) == 0xF800) {
            int size  = (hw1 >> 5) & 3;
            int l     = (hw1 >> 4) & 1;
            int rn    = hw1 & 0xF;
            int rt    = (hw2 >> 12) & 0xF;
            uint32_t imm12 = hw2 & 0xFFF;
            uint32_t base  = (rn != 15) ? regs[rn] : (regs[15] & ~3u);
            uint32_t addr2 = base + imm12;
            if (l) {
                if (size == 2) reg_write(rt, read32(addr2));
                else if (size == 1) reg_write(rt, read16(addr2));
                else reg_write(rt, read8(addr2));
            } else {
                if (size == 2) write32(addr2, regs[rt]);
                else if (size == 1) write16(addr2, regs[rt]);
                else write8(addr2, regs[rt]);
            }
            return;
        }

        (void)addr;
        throw HardwareFault(undefined_msg(word, true));
    }

    // ── system instructions (ARMv6-M's other 32-bit encodings) ─────────────
    // The RP2040's decode, measured (Level 5, B5, all 7,984 cases in
    // 0xF380-0xF3FF): it ignores the should-be bits the ARM ARM fixes
    // (UNPREDICTABLE when wrong) and runs the instruction:
    //   MRS  0xF3E0-0xF3FF (hw1 bits 4:0), MSR 0xF380-0xF39F (hw1 bit 4),
    //   barriers 0xF3B0-0xF3BF with hw2 bits 7:4 = 4/5/6 (hw2 bits 11:8),
    //   and hw2 bit 13 in all three.  Every other form faults.
    static bool is_barrier(uint16_t hw1, uint16_t hw2) {     // DSB, DMB, ISB
        int op = (hw2 >> 4) & 0xF;
        return (hw1 & 0xFFF0) == 0xF3B0 && (hw2 & 0xD000) == 0x8000 && op >= 4 && op <= 6;
    }
    static bool is_mrs(uint16_t hw1, uint16_t hw2) { return (hw1 & 0xFFE0) == 0xF3E0 && (hw2 & 0xD000) == 0x8000; }
    static bool is_msr(uint16_t hw1, uint16_t hw2) { return (hw1 & 0xFFE0) == 0xF380 && (hw2 & 0xD000) == 0x8000; }
    // The encodings GNU as writes (the should-be bits as the ARM ARM fixes them).
    static bool is_canonical_sys(uint16_t hw1, uint16_t hw2) {
        if (is_barrier(hw1, hw2)) return hw1 == 0xF3BF && (hw2 & 0xFF00) == 0x8F00;
        if (is_mrs(hw1, hw2)) return hw1 == 0xF3EF && !(hw2 & 0x2000);
        if (is_msr(hw1, hw2)) return !(hw1 & 0x10) && (hw2 & 0xFF00) == 0x8800;
        return true;
    }

    // SYSm as the RP2040 decodes it (B5): bits 7:5 set -> nothing (reads 0,
    // writes ignored); else bits 4:3 pick the group and only some low bits
    // count: 0-3 APSR, 4-7 IPSR/EPSR (0 in Thread mode), 8-15 MSP (bit 0
    // clear) or PSP (set), 16-19 PRIMASK, 20-23 CONTROL, 24-31 nothing.
    // (16-19 as PRIMASK is inferred: PRIMASK was 0 in every case.)
    static int sysm_alias(int sysm) {
        if (sysm & 0xE0) return -1;
        switch ((sysm >> 3) & 3) {
        case 0:  return (sysm & 4) ? 5 : 0;
        case 1:  return (sysm & 1) ? 9 : 8;
        case 2:  return (sysm & 4) ? 20 : 16;
        default: return -1;
        }
    }

    // The name for the datapath view: the register SYSm reaches on the RP2040.
    static std::string sysreg_name(int sysm) {
        std::string canon = sysreg_name0(sysm);
        if (canon != "?") return canon;
        int a = sysm_alias(sysm);
        return a < 0 ? "SYSm " + std::to_string(sysm) + " (no register)"
                     : std::string(sysreg_name0(a)) + " (SYSm " + std::to_string(sysm) + ")";
    }
    static const char* sysreg_name0(int sysm) {
        switch (sysm) {
        case 0: return "APSR"; case 1: return "IAPSR"; case 2: return "EAPSR"; case 3: return "XPSR";
        case 5: return "IPSR"; case 6: return "EPSR"; case 7: return "IEPSR";
        case 8: return "MSP"; case 9: return "PSP"; case 16: return "PRIMASK"; case 20: return "CONTROL";
        default: return "?";
        }
    }

    // MRS Rd: UNPREDICTABLE for SP and PC; the RP2040 (B5) writes SP (bits
    // 1:0 cleared) and ignores a write to PC (it falls through).
    void mrs_write(int rd, uint32_t v) {
        if (rd == 15) return;
        if (rd == 13) { regs[13] = v & ~3u; return; }
        regs[rd] = v;
    }

    // MRS: picosim runs in Thread mode (IPSR = 0); the EPSR T bit reads as 0.
    uint32_t sysreg_read(int sysm) const {
        sysm = sysm_alias(sysm);
        if (sysm < 0) return 0;
        if (sysm < 8) return (sysm & 4) ? 0u : ((uint32_t)N << 31 | (uint32_t)Z << 30 | (uint32_t)C << 29 | (uint32_t)V << 28);
        if (sysm == 8) return regs[13];
        if (sysm == 9) return PSP;
        if (sysm == 16) return PRIMASK & 1;
        if (sysm == 20) return CONTROL & 3;
        return 0;
    }

    void sysreg_write(int sysm, uint32_t v) {
        sysm = sysm_alias(sysm);
        if (sysm < 0) return;
        if (sysm < 8) {
            if (!(sysm & 4)) { N = v >> 31 & 1; Z = v >> 30 & 1; C = v >> 29 & 1; V = v >> 28 & 1; }
        } else if (sysm == 8) regs[13] = v & ~3u;
        else if (sysm == 9) PSP = v & ~3u;
        else if (sysm == 16) PRIMASK = v & 1;
        else if (sysm == 20) CONTROL = v & 3;
    }

    // ═════════════════════════════════════════════════════════════════════════
    //  Cycle-level execution (the multi-cycle teaching machine)
    //
    //  Every instruction is a sequence of clocked FSM states.  All instructions
    //  share FETCH_ADDR → FETCH_MEMORY → FETCH_IR (plus FETCH2_* for 32-bit
    //  encodings), then DECODE appends the instruction-specific states.  The
    //  sequences follow Chapter 7 of the course text; see docs/cycles.md.
    // ═════════════════════════════════════════════════════════════════════════

    enum Kind { K_ALU, K_ADR, K_LOAD, K_STORE, K_B, K_BCOND, K_BX, K_BLX,
                K_BL, K_PUSH, K_POP, K_LDM, K_STM, K_SVC, K_BKPT, K_UDF, K_UNDEF,
                K_NOP, K_MRS, K_MSR };

    // The 32-bit encodings ARMv6-M has: BL, DSB/DMB/ISB, MRS, MSR.  (The
    // core can also execute some Thumb-2, e.g. code assembled with
    // .cpu cortex-m4, but the Pico cannot, so strict mode rejects it.)
    static bool is_v6m32(uint16_t hw1, uint16_t hw2) {
        return ((hw1 & 0xF800) == 0xF000 && (hw2 & 0xD000) == 0xD000) ||
               is_barrier(hw1, hw2) || is_mrs(hw1, hw2) || is_msr(hw1, hw2);
    }

    struct Plan {
        Kind kind = K_UNDEF;
        int  nregs = 0;          // multi-register transfers
        bool writeback = false;  // multi-register base writeback
        bool pc_in_list = false;
    };

    struct Micro {
        std::string state, phase;
        std::function<void(CycleInfo&)> fn;
    };

    std::vector<Micro> uops;
    size_t   upc = 0;
    bool     in_insn = false;
    int      insn_total = -1;

    static int popcount(uint32_t v) { int n = 0; while (v) { n += v & 1; v >>= 1; } return n; }

    static Plan classify16(uint16_t hw) {
        Plan p;
        int top5 = (hw >> 11) & 0x1F, top4 = (hw >> 12) & 0xF;
        int top6 = (hw >> 10) & 0x3F, top7 = (hw >> 9) & 0x7F, top8 = (hw >> 8) & 0xFF;
        if (top5 <= 7 || top6 == 0b010000)                   { p.kind = K_ALU; return p; }
        if (top6 == 0b010001) { p.kind = (((hw >> 8) & 3) == 3) ? (((hw >> 7) & 1) ? K_BLX : K_BX) : K_ALU; return p; }
        if (top5 == 0b01001)                                 { p.kind = K_LOAD; return p; }
        if (top4 == 0b0101) { p.kind = (((hw >> 9) & 7) <= 2) ? K_STORE : K_LOAD; return p; }
        if (top4 == 0b0110 || top4 == 0b0111 || top4 == 0b1000 || top4 == 0b1001) {
            p.kind = ((hw >> 11) & 1) ? K_LOAD : K_STORE; return p;
        }
        if (top5 == 0b10100)                                 { p.kind = K_ADR; return p; }
        if (top8 == 0b10111010 && ((hw >> 6) & 3) == 2)      { return p; }   // undefined
        if (top5 == 0b10101 || top8 == 0b10110000 ||
            top8 == 0b10110010 || top8 == 0b10111010)        { p.kind = K_ALU; return p; }
        if ((top8 == 0b10111111 && !(hw & 0xF)) || (hw & 0xFFE0) == 0xB660) { p.kind = K_NOP; return p; }
        // Empty lists (UNPREDICTABLE) move one word as the RP2040 does, with
        // no writeback (PUSH {} stores LR, POP {} loads PC); see exec16.
        if (top7 == 0b1011010) {
            p.kind = K_PUSH; p.nregs = popcount(hw & 0x1FF); p.writeback = true;
            if (!p.nregs) { p.nregs = 1; p.writeback = false; }
            return p;
        }
        if (top8 == 0b10111101 || top8 == 0b10111100) {
            p.kind = K_POP; p.nregs = popcount(hw & 0x1FF); p.writeback = true;
            p.pc_in_list = top8 == 0b10111101;
            if (!p.nregs) { p.nregs = 1; p.writeback = false; p.pc_in_list = true; }
            return p;
        }
        if (top8 == 0b10111110)                              { p.kind = K_BKPT; return p; }
        if (top5 == 0b11000) {
            p.kind = K_STM; p.nregs = popcount(hw & 0xFF); p.writeback = true;
            if (!p.nregs) p.nregs = 1;                          // STM Rn!,{}: stores LR, Rn += 4
            return p;
        }
        if (top5 == 0b11001) {
            int rn = (hw >> 8) & 7;
            p.kind = K_LDM; p.nregs = popcount(hw & 0xFF); p.writeback = !((hw >> rn) & 1);
            if (!p.nregs) { p.nregs = 1; p.writeback = false; p.pc_in_list = true; }   // LDM {}: loads PC
            return p;
        }
        if (top4 == 0b1101) {
            int cond = (hw >> 8) & 0xF;
            p.kind = cond == 0xF ? K_SVC : cond == 0xE ? K_UDF : K_BCOND; return p;
        }
        if (top5 == 0b11100)                                 { p.kind = K_B; return p; }
        return p;
    }

    static Plan classify32(uint32_t word) {
        Plan p;
        uint16_t hw1 = (word >> 16) & 0xFFFF, hw2 = word & 0xFFFF;
        if ((hw1 & 0xF800) == 0xF000 && ((hw2 & 0xD000) == 0xD000 || (hw2 & 0xD000) == 0xC000)) {
            p.kind = K_BL; return p;
        }
        if (is_barrier(hw1, hw2)) { p.kind = K_NOP; return p; }
        if (is_mrs(hw1, hw2))     { p.kind = K_MRS; return p; }
        if (is_msr(hw1, hw2))     { p.kind = K_MSR; return p; }
        if ((hw1 & 0xFE50) == 0xE810) {
            int l = (hw1 >> 4) & 1, w = (hw1 >> 5) & 1, rn = hw1 & 0xF;
            p.kind = l ? K_LDM : K_STM; p.nregs = popcount(hw2);
            p.writeback = w && (!l || !((hw2 >> rn) & 1));
            p.pc_in_list = l && (hw2 & 0x8000);
            return p;
        }
        if ((hw1 & 0xFA00) == 0xF000 && !(hw2 & 0x8000)) { p.kind = K_ALU; return p; }
        if ((hw1 & 0xFB50) == 0xF200)                    { p.kind = K_ALU; return p; }
        if ((hw1 & 0xFE00) == 0xF800) { p.kind = ((hw1 >> 4) & 1) ? K_LOAD : K_STORE; return p; }
        return p;
    }

    // Number of states after fetch (DECODE onward) for a plan.
    static int exec_cycles(const Plan& p) {
        switch (p.kind) {
        case K_ALU: case K_ADR: case K_BX: case K_BL:  return 3;
        case K_LOAD: case K_STORE: case K_BLX:         return 4;
        case K_B: case K_BCOND: case K_SVC: case K_BKPT: case K_MRS: case K_MSR: return 2;
        case K_NOP: return 1;
        case K_PUSH: case K_POP: case K_LDM: case K_STM:
            return 2 + 2 * p.nregs + (p.writeback ? 1 : 0);
        default: return 1;
        }
    }

    // Total clock cycles for the instruction whose halfwords are hw1/hw2.
    // 16-bit counts depend only on the opcode, so they come from a table.
    static int insn_cycle_count(uint16_t hw1, uint16_t hw2) {
        static const std::vector<uint8_t> table16 = [] {
            std::vector<uint8_t> t(0x10000);
            for (uint32_t hw = 0; hw < 0x10000; ++hw)
                t[hw] = (uint8_t)(3 + exec_cycles(classify16((uint16_t)hw)));
            return t;
        }();
        if (is_32bit_thumb(hw1)) return 6 + exec_cycles(classify32(((uint32_t)hw1 << 16) | hw2));
        return table16[hw1];
    }

    // ── operand description for operate instructions ────────────────────────

    // op is the ALUK value.  Chapter 7's ALUK names the ALU function, not
    // the instruction: CMP is ALUK=SUB, CMN ADD and TST AND, with no LD.REG.
    // mn is the instruction's own name, for the text.
    struct AluInfo {
        std::string op, mn;
        int rd = -1, ra = -1, rb = -1;   // -1 = unused
        bool has_imm = false; uint32_t imm = 0;
        bool writes = true, flags = true;
    };

    AluInfo alu_info16(uint16_t hw) const {
        AluInfo a;
        int top5 = (hw >> 11) & 0x1F, top6 = (hw >> 10) & 0x3F, top8 = (hw >> 8) & 0xFF;
        if (top5 <= 2) {
            static const char* n[] = {"LSL", "LSR", "ASR"};
            int op = (hw >> 11) & 3, imm = (hw >> 6) & 0x1F;
            a.op = n[op]; a.rd = hw & 7; a.ra = (hw >> 3) & 7;
            a.has_imm = true; a.imm = (op && !imm) ? 32 : imm;
        } else if (top5 == 3) {
            int op = (hw >> 9) & 3;
            a.op = (op & 1) ? "SUB" : "ADD"; a.rd = hw & 7; a.ra = (hw >> 3) & 7;
            if (op < 2) a.rb = (hw >> 6) & 7; else { a.has_imm = true; a.imm = (hw >> 6) & 7; }
        } else if (top5 <= 7) {
            static const char* n[] = {"MOV", "CMP", "ADD", "SUB"};
            int op = (hw >> 11) & 3, rdn = (hw >> 8) & 7;
            a.op = n[op]; a.rd = rdn; a.ra = op ? rdn : -1;
            a.has_imm = true; a.imm = hw & 0xFF; a.writes = op != 1;
        } else if (top6 == 0b010000) {
            static const char* n[] = {"AND","EOR","LSL","LSR","ASR","ADC","SBC","ROR",
                                      "TST","NEG","CMP","CMN","ORR","MUL","BIC","MVN"};
            int op = (hw >> 6) & 0xF, rm = (hw >> 3) & 7, rdn = hw & 7;
            a.op = n[op]; a.rd = rdn; a.ra = rdn; a.rb = rm;
            if (op == 0x9 || op == 0xF) a.ra = -1;
            if (op == 0x8 || op == 0xA || op == 0xB) a.writes = false;
        } else if (top6 == 0b010001) {
            int op = (hw >> 8) & 3, rm = (hw >> 3) & 0xF, rdn = (((hw >> 7) & 1) << 3) | (hw & 7);
            a.op = op == 0 ? "ADD" : op == 1 ? "CMP" : "MOV";
            a.rd = rdn; a.ra = op == 2 ? -1 : rdn; a.rb = rm;
            a.writes = op != 1; a.flags = op == 1;
        } else if (top5 == 0b10101) {
            a.op = "ADD"; a.rd = (hw >> 8) & 7; a.ra = 13; a.has_imm = true;
            a.imm = (uint32_t)(hw & 0xFF) << 2; a.flags = false;
        } else if (top8 == 0b10110000 || top8 == 0b10111000) {
            a.op = ((hw >> 7) & 1) ? "SUB" : "ADD"; a.rd = 13; a.ra = 13; a.has_imm = true;
            a.imm = (uint32_t)(hw & 0x7F) << 2; a.flags = false;
        } else if (top8 == 0b10110010) {
            static const char* n[] = {"SXTH", "SXTB", "UXTH", "UXTB"};
            a.op = n[(hw >> 6) & 3]; a.rd = hw & 7; a.rb = (hw >> 3) & 7; a.flags = false;
        } else if (top8 == 0b10111010) {
            static const char* n[] = {"REV", "REV16", "REV?", "REVSH"};
            a.op = n[(hw >> 6) & 3]; a.rd = hw & 7; a.rb = (hw >> 3) & 7; a.flags = false;
        } else if (top5 == 0b10100) {
            a.op = "ADD"; a.rd = (hw >> 8) & 7; a.ra = 15; a.has_imm = true;
            a.imm = (uint32_t)(hw & 0xFF) << 2; a.flags = false;
        }
        return aluk_of(a);
    }

    // The instruction's name stays in mn; op becomes the ALU function.
    static AluInfo aluk_of(AluInfo a) {
        a.mn = a.op;
        if (a.op == "CMP") a.op = "SUB";
        else if (a.op == "CMN") a.op = "ADD";
        else if (a.op == "TST") a.op = "AND";
        return a;
    }

    // The flags an operation writes (LD.CC): add and subtract all four,
    // shifts N Z C (C is unchanged by a shift of 0), the rest N and Z.
    static std::string flags_written(const AluInfo& a, uint32_t shift_b) {
        const std::string& k = a.op;
        if (k == "ADD" || k == "SUB" || k == "ADC" || k == "SBC" || k == "NEG") return "NZCV";
        if (k == "LSL" || k == "LSR" || k == "ASR" || k == "ROR") {
            uint32_t amount = a.has_imm ? a.imm : (shift_b & 0xFF);
            return amount ? "NZC" : "NZ";
        }
        return "NZ";
    }

    AluInfo alu_info32(uint32_t word) const {
        AluInfo a;
        uint16_t hw1 = (word >> 16) & 0xFFFF, hw2 = word & 0xFFFF;
        int rn = hw1 & 0xF, rd = (hw2 >> 8) & 0xF, op4 = (hw1 >> 5) & 0xF;
        a.rd = rd; a.has_imm = true; a.flags = (hw1 >> 4) & 1;
        if ((hw1 & 0xFA00) == 0xF000) {   // modified immediate
            static const char* n[] = {"AND","BIC","ORR","ORN","EOR","?","?","?",
                                      "ADD","?","ADC","SBC","?","SUB","RSB","?"};
            uint32_t imm12 = (((uint32_t)(hw1 >> 10) & 1) << 11) |
                             (((uint32_t)(hw2 >> 12) & 7) << 8) | (hw2 & 0xFF);
            a.imm = thumb_expand_imm_c(imm12).imm; a.op = n[op4];
            if ((op4 == 2 || op4 == 3) && rn == 15) { a.op = op4 == 2 ? "MOV" : "MVN"; }
            else a.ra = rn;
            if ((op4 == 0 || op4 == 4 || op4 == 8 || op4 == 0xD) && rd == 15) a.writes = false;
        } else {                           // plain binary immediate
            a.flags = false; a.ra = rn;
            uint32_t imm16 = ((uint32_t)(hw1 & 0xF) << 12) | (((uint32_t)(hw1 >> 10) & 1) << 11) |
                             (((uint32_t)(hw2 >> 12) & 7) << 8) | (hw2 & 0xFF);
            a.imm = (((hw1 >> 10) & 1) << 11) | (((hw2 >> 12) & 7) << 8) | (hw2 & 0xFF);
            if (op4 == 0x4)      { a.op = "MOVW"; a.ra = -1; a.imm = imm16; }
            else if (op4 == 0xC) { a.op = "MOVT"; a.ra = rd; a.imm = imm16; }
            else a.op = (op4 == 0x6 || op4 == 0xA) ? "SUB" : "ADD";
        }
        return aluk_of(a);
    }

    // ── memory-access decode ─────────────────────────────────────────────────

    struct MemInfo {
        bool load = true; int width = 4; bool sign = false;
        int rt = 0, rn = -1, rm = -1; uint32_t imm = 0; bool lit = false;
        std::string off_src;   // what ADDR2MUX selects
    };

    static MemInfo mem_info16(uint16_t hw) {
        MemInfo m;
        int top5 = (hw >> 11) & 0x1F, top4 = (hw >> 12) & 0xF;
        if (top5 == 0b01001) {
            m.rt = (hw >> 8) & 7; m.lit = true; m.imm = (uint32_t)(hw & 0xFF) << 2;
            m.off_src = "ZEXT(IR[7:0])x4";
        } else if (top4 == 0b0101) {
            static const int  w[] = {4, 2, 1, 1, 4, 2, 1, 2};
            int opA = (hw >> 9) & 7;
            m.load = opA >= 3; m.width = w[opA]; m.sign = opA == 3 || opA == 7;
            m.rm = (hw >> 6) & 7; m.rn = (hw >> 3) & 7; m.rt = hw & 7; m.off_src = "SR2";
        } else if (top4 == 0b1001) {
            m.load = (hw >> 11) & 1; m.rt = (hw >> 8) & 7; m.rn = 13;
            m.imm = (uint32_t)(hw & 0xFF) << 2; m.off_src = "ZEXT(IR[7:0])x4";
        } else {
            int imm = (hw >> 6) & 0x1F;
            m.load = (hw >> 11) & 1; m.rn = (hw >> 3) & 7; m.rt = hw & 7;
            m.width = top4 == 0b0110 ? 4 : top4 == 0b0111 ? 1 : 2;
            m.imm = (uint32_t)imm * m.width;
            m.off_src = m.width == 4 ? "ZEXT(IR[10:6])x4" : m.width == 2 ? "ZEXT(IR[10:6])x2" : "ZEXT(IR[10:6])";
        }
        return m;
    }

    static MemInfo mem_info32(uint32_t word) {
        MemInfo m;
        uint16_t hw1 = (word >> 16) & 0xFFFF, hw2 = word & 0xFFFF;
        int size = (hw1 >> 5) & 3;
        m.load = (hw1 >> 4) & 1; m.width = size == 2 ? 4 : size == 1 ? 2 : 1;
        m.rn = hw1 & 0xF; m.rt = (hw2 >> 12) & 0xF; m.imm = hw2 & 0xFFF;
        if (m.rn == 15) { m.rn = -1; m.lit = true; }
        m.off_src = "ZEXT(IR2[11:0])";
        return m;
    }

    uint32_t mem_read_w(uint32_t addr, int width) {
        return width == 4 ? read32(addr) : width == 2 ? read16(addr) : read8(addr);
    }
    void mem_write_w(uint32_t addr, uint32_t v, int width) {
        if (width == 4) write32(addr, v); else if (width == 2) write16(addr, v); else write8(addr, v);
    }

    // ── micro-op sequence builders ───────────────────────────────────────────

    void add(const char* state, const char* phase, std::function<void(CycleInfo&)> fn) {
        uops.push_back({state, phase, std::move(fn)});
    }

    void begin_fetch() {
        uops.clear(); upc = 0; in_insn = true; insn_total = -1;
        add("FETCH_ADDR", "FETCH", [this](CycleInfo& ci) {
            _insn_addr = regs[15];
            steps++;
            begin_rec();
            MAR = regs[15];
            regs[15] += 2;
            ci.signals = {"GatePC", "LD.MAR", "PCINC=+2", "PCMUX=INC", "LD.PC"};
            ci.has_bus = true; ci.bus = MAR;
            ci.desc = "MAR <- PC (" + hex32(MAR) + "); PC <- PC + 2 = " + hex32(regs[15]);
        });
        add("FETCH_MEMORY", "FETCH", [this](CycleInfo& ci) {
            fetching = true;
            MDR = read16(MAR);
            fetching = false;
            ci.signals = {"MEM.EN", "R/W=READ", "LD.MDR"};
            ci.desc = "MDR <- M[MAR] = " + hex16(MDR) + " (instruction halfword)";
        });
        add("FETCH_IR", "FETCH", [this](CycleInfo& ci) {
            IR = MDR & 0xFFFF;
            ci.signals = {"GateMDR", "LD.IR"};
            ci.has_bus = true; ci.bus = MDR;
            ci.desc = "IR <- MDR = " + hex16(IR);
            if (is_32bit_thumb((uint16_t)IR)) {
                ci.desc += "; 32-bit encoding, fetch second halfword";
                add_fetch2();
            } else {
                insn_total = insn_cycle_count((uint16_t)IR, 0);
                add("DECODE", "DECODE", [this](CycleInfo& c) { decode(c); });
            }
        });
    }

    void add_fetch2() {
        add("FETCH2_ADDR", "FETCH", [this](CycleInfo& ci) {
            MAR = regs[15];
            regs[15] += 2;
            ci.signals = {"GatePC", "LD.MAR", "PCINC=+2", "PCMUX=INC", "LD.PC"};
            ci.has_bus = true; ci.bus = MAR;
            ci.desc = "MAR <- PC (" + hex32(MAR) + "); PC <- PC + 2 = " + hex32(regs[15]);
        });
        add("FETCH2_MEMORY", "FETCH", [this](CycleInfo& ci) {
            fetching = true;
            MDR = read16(MAR);
            fetching = false;
            ci.signals = {"MEM.EN", "R/W=READ", "LD.MDR"};
            ci.desc = "MDR <- M[MAR] = " + hex16(MDR) + " (second halfword)";
        });
        add("FETCH2_IR", "FETCH", [this](CycleInfo& ci) {
            IR2 = MDR & 0xFFFF;
            ci.signals = {"GateMDR", "LD.IR2"};
            ci.has_bus = true; ci.bus = MDR;
            ci.desc = "IR2 <- MDR = " + hex16(IR2);
            insn_total = insn_cycle_count((uint16_t)IR, (uint16_t)IR2);
            add("DECODE", "DECODE", [this](CycleInfo& c) { decode(c); });
        });
    }

    static std::string imm_s(uint32_t v) { return "#" + std::to_string(v); }

    void decode(CycleInfo& ci) {
        bool wide = is_32bit_thumb((uint16_t)IR);
        uint32_t word = (IR << 16) | IR2;
        if (wide && strict && !is_v6m32((uint16_t)IR, (uint16_t)IR2))
            throw HardwareFault(undefined_msg(word, true));
        Plan p = wide ? classify32(word) : classify16((uint16_t)IR);
        switch (p.kind) {
        case K_NOP:   build_nop(ci, wide, word); break;
        case K_MRS:
        case K_MSR:   build_sys(ci, p.kind == K_MRS, word); break;
        case K_ALU:   build_alu(ci, wide, word); break;
        case K_ADR:   build_adr(ci); break;
        case K_LOAD:
        case K_STORE: build_mem(ci, wide ? mem_info32(word) : mem_info16((uint16_t)IR)); break;
        case K_B:
        case K_BCOND: build_branch(ci, p.kind == K_BCOND); break;
        case K_BX:
        case K_BLX:   build_bx(ci, p.kind == K_BLX); break;
        case K_BL:    build_bl(ci, word); break;
        case K_PUSH: case K_POP: case K_LDM: case K_STM:
                      build_multi(ci, p, wide); break;
        case K_SVC: {
            int num = IR & 0xFF;
            ci.desc = "Decode: SVC #" + std::to_string(num) + " -> exception entry";
            add("SVC_CALL", "EXECUTE", [this, num](CycleInfo& c) {
                c.signals = {"GateVEC", "EXCEPTION"};
                c.has_bus = true; c.bus = 0x2C;   // SVCall is exception 11: vector at 11 x 4
                c.desc = "Exception entry (simplified): GateVEC drives the SVCall vector address 0x0000002C; "
                         "picosim then performs supervisor call #" + std::to_string(num) + " directly";
                exec_svc(num);
            });
            break;
        }
        case K_BKPT:
            ci.desc = "Decode: BKPT -> halt";
            add("HALT", "EXECUTE", [this](CycleInfo& c) {
                c.signals = {"HALT"};
                c.desc = "Breakpoint: the processor halts";
                halted = true;
            });
            break;
        case K_UDF:
        default:
            throw HardwareFault(undefined_msg(wide ? word : IR, wide));
        }
        if ((int)uops.size() != insn_total)
            throw std::logic_error("cycle plan mismatch at " + hexs(_insn_addr));
    }

    // Hints, barriers and CPS finish in DECODE: nothing in the datapath changes.
    void build_nop(CycleInfo& ci, bool wide, uint32_t word) {
        if (wide) {
            static const char* bn[] = {"DSB", "DMB", "ISB"};
            ci.desc = std::string("Decode: ") + bn[((IR2 >> 4) & 0xF) - 4] +
                      " (barrier); picosim has no buffers or caches to wait for, so nothing else happens" +
                      (is_canonical_sys((uint16_t)IR, (uint16_t)IR2) ? "" :
                       " (an UNPREDICTABLE encoding: bits the ARM ARM fixes are wrong; the Pico ignores them)");
            exec32(_insn_addr, word);
        } else if ((IR & 0xFFE0) == 0xB660) {
            exec16(_insn_addr, (uint16_t)IR);
            ci.desc = std::string("Decode: ") + (PRIMASK ? "CPSID i: PRIMASK <- 1 (interrupts off)" :
                      "CPSIE i: PRIMASK <- 0 (interrupts on)") + "; picosim simulates no interrupts" +
                      ((IR & 0xFFEF) == 0xB662 ? "" :
                       " (an UNPREDICTABLE encoding: bits 3:0 should be 0010; the Pico ignores them)");
        } else {
            static const char* hn[] = {"NOP", "YIELD", "WFE", "WFI", "SEV"};
            int op = (IR >> 4) & 0xF;
            ci.desc = std::string("Decode: ") + (op < 5 ? hn[op] : "hint") + "; nothing to do" +
                      (op == 2 || op == 3 ? " (picosim has no interrupts or events to wait for)" : "");
        }
    }

    // MRS / MSR move a system register (outside the teaching datapath).
    void build_sys(CycleInfo& ci, bool mrs, uint32_t word) {
        uint16_t hw1 = (word >> 16) & 0xFFFF, hw2 = word & 0xFFFF;
        std::string nm = sysreg_name(hw2 & 0xFF);
        std::string odd = is_canonical_sys(hw1, hw2) ? "" :
            " (an UNPREDICTABLE encoding: bits the ARM ARM fixes are wrong; the Pico ignores them and runs it, as picosim does)";
        if (mrs) {
            int rd = (hw2 >> 8) & 0xF;
            ci.signals = {std::string("DR=") + REGN[rd], "SYSREG=" + nm};
            ci.desc = "Decode: MRS " + std::string(REGN[rd]) + ", " + nm + "; read a system register" + odd;
            add("EXECUTE_COMMIT", "EXECUTE", [this, rd, nm, word](CycleInfo& c) {
                exec32(_insn_addr, word);
                c.signals = {"SYSREG=" + nm, "GateSYS", std::string("DR=") + REGN[rd], "LD.REG"};
                c.has_bus = true; c.bus = regs[rd];
                c.desc = std::string(REGN[rd]) + " <- " + nm + " = " + hex32(regs[rd]);
            });
        } else {
            int rn = hw1 & 0xF;
            ci.signals = {std::string("SR1=") + REGN[rn], "SYSREG=" + nm};
            ci.desc = "Decode: MSR " + nm + ", " + std::string(REGN[rn]) + "; write a system register" + odd;
            add("EXECUTE_COMMIT", "EXECUTE", [this, rn, nm, word](CycleInfo& c) {
                uint32_t v = reg_read(rn);
                exec32(_insn_addr, word);
                c.signals = {std::string("SR1=") + REGN[rn], "ALUK=PASS", "GateALU", "SYSREG=" + nm, "LD.SYS"};
                c.has_bus = true; c.bus = v;
                c.desc = nm + " <- " + src_desc(rn);
            });
        }
    }

    std::string src_desc(int r) const {
        return std::string(REGN[r]) + " = " + hex32(reg_read(r));
    }

    void build_alu(CycleInfo& ci, bool wide, uint32_t word) {
        AluInfo a = wide ? alu_info32(word) : alu_info16((uint16_t)IR);
        std::vector<std::string> sel;
        if (a.writes) sel.push_back(std::string("DR=") + REGN[a.rd]);
        if (a.ra >= 0) sel.push_back(std::string("SR1=") + REGN[a.ra]);
        if (a.rb >= 0) sel.push_back(std::string("SR2=") + REGN[a.rb]);
        if (a.has_imm) sel.push_back("SR2MUX=IMM");
        else if (a.rb >= 0) sel.push_back("SR2MUX=REG");
        sel.push_back("ALUK=" + a.op);
        ci.signals = sel;
        ci.desc = "Decode: operate " + a.mn + (a.flags && a.writes ? "S" : "") +
                  "; select operands and ALU function" +
                  (a.mn != a.op ? " (ALUK=" + a.op + ", with no register write)" : "");
        add("FETCH_OPERANDS", "FETCH OPERANDS", [this, a](CycleInfo& c) {
            // ALU A is only loaded when the operation has a first operand
            // (MOV, MVN, NEG, SXTB… use B alone).
            if (a.ra >= 0) ALU_A = reg_read(a.ra);
            ALU_B = a.rb >= 0 ? reg_read(a.rb) : a.imm;
            if (a.ra >= 0) c.signals.push_back(std::string("SR1=") + REGN[a.ra]);
            if (a.rb >= 0) c.signals.push_back(std::string("SR2=") + REGN[a.rb]);
            if (a.has_imm) c.signals.push_back("SR2MUX=IMM");
            else if (a.rb >= 0) c.signals.push_back("SR2MUX=REG");
            if (a.ra >= 0) c.signals.push_back("LD.ALUA");
            c.signals.push_back("LD.ALUB");
            std::string d = "ALU inputs: ";
            if (a.ra >= 0) d += "A <- " + src_desc(a.ra);
            else d += "A unused";
            d += ", B <- ";
            d += a.rb >= 0 ? src_desc(a.rb) : imm_s(a.imm);
            c.desc = d;
        });
        add("EXECUTE_COMMIT", "EXECUTE", [this, a, wide, word](CycleInfo& c) {
            uint32_t pc_before = regs[15];
            if (wide) exec32(_insn_addr, word); else exec16(_insn_addr, (uint16_t)IR);
            uint32_t shift_b = ALU_B;   // a shift's amount (before the edge)
            c.signals = {"ALUK=" + a.op};
            std::string d = "ALU computes " + a.op + (a.mn != a.op ? " (for " + a.mn + ")" : "");
            if (a.writes) {
                c.signals.push_back("GateALU");
                c.signals.push_back(std::string("DR=") + REGN[a.rd]);
                if (a.rd == 15) {
                    c.signals.push_back("CLR THUMB BIT");
                    c.signals.push_back("PCMUX=BUS");
                    c.signals.push_back("LD.PC");
                } else {
                    c.signals.push_back("LD.REG");
                }
                c.has_bus = true; c.bus = regs[a.rd];
                // a write to the PC goes bus -> CLR THUMB -> PCMUX: the bus carries
                // the ALU result before bit 0 is cleared (MOV PC, Rm / ADD PC, Rm)
                if (a.rd == 15) c.bus = a.op == "MOV" ? ALU_B : u32((uint64_t)ALU_A + ALU_B);
                d += "; " + std::string(REGN[a.rd]) + " <- " + hex32(regs[a.rd]);
                if (a.rd == 15 && regs[15] != pc_before) c.branch = 1;
            }
            if (a.flags) {
                // name only the flags this operation writes (Ch. 7: LD.CC
                // captures the flags the instruction is defined to set)
                c.signals.push_back("LD.CC");
                std::string fw = flags_written(a, shift_b), fv;
                for (char f : fw) fv += std::to_string(f == 'N' ? N : f == 'Z' ? Z : f == 'C' ? C : V);
                d += "; flags " + fw + " <- " + fv +
                     (fw == "NZCV" ? "" : fw == "NZC" ? " (V unchanged)" : " (C and V unchanged)");
            }
            c.desc = d;
        });
    }

    void build_adr(CycleInfo& ci) {
        int rd = (IR >> 8) & 7;
        uint32_t imm = (IR & 0xFF) << 2;
        ci.signals = {std::string("DR=") + REGN[rd], "ADDR1MUX=Align(PC,4)", "ADDR2MUX=ZEXT(IR[7:0])x4"};
        ci.desc = "Decode: ADR; select aligned PC and IR[7:0] x 4";
        add("EVALUATE_ADDRESS", "EVALUATE ADDRESS", [this, imm](CycleInfo& c) {
            uint32_t base = (_insn_addr + 4) & ~3u;
            TMP = base + imm;
            c.signals = {"ADDR1MUX=Align(PC,4)", "ADDR2MUX=ZEXT(IR[7:0])x4"};
            c.desc = "Address adder: Align(PC,4) " + hex32(base) + " + " + imm_s(imm) + " = " + hex32(TMP);
        });
        add("STORE_RESULT", "STORE RESULT", [this, rd](CycleInfo& c) {
            exec16(_insn_addr, (uint16_t)IR);
            c.signals = {"ADDR1MUX=Align(PC,4)", "ADDR2MUX=ZEXT(IR[7:0])x4", "GateADDR",
                         std::string("DR=") + REGN[rd], "LD.REG"};
            c.has_bus = true; c.bus = regs[rd];
            c.desc = std::string(REGN[rd]) + " <- " + hex32(regs[rd]);
        });
    }

    void build_mem(CycleInfo& ci, MemInfo m) {
        std::string sz = m.width == 4 ? "word" : m.width == 2 ? "halfword" : "byte";
        std::string a1 = m.lit ? "Align(PC,4)" : m.rn == 13 ? "SP" : "SR1";
        // as Ch. 7's DECODE: DR for a load, SR1 for the base register (SR2
        // for an index register); a store's data register is read through
        // SR1 later, in FETCH_OPERANDS
        ci.signals = {};
        if (m.load) ci.signals.push_back(std::string("DR=") + REGN[m.rt]);
        if (!m.lit && m.rn >= 0 && m.rn != 13) ci.signals.push_back(std::string("SR1=") + REGN[m.rn]);
        if (m.rm >= 0) ci.signals.push_back(std::string("SR2=") + REGN[m.rm]);
        ci.signals.insert(ci.signals.end(), {"ADDR1MUX=" + a1, "ADDR2MUX=" + m.off_src, "SIZE=" + sz});
        ci.desc = std::string("Decode: ") + (m.load ? "load " : "store ") + sz +
                  "; select address inputs";
        add("EVALUATE_ADDRESS", "EVALUATE ADDRESS", [this, m, a1](CycleInfo& c) {
            uint32_t base = m.lit ? ((_insn_addr + 4) & ~3u) : regs[m.rn];
            uint32_t off  = m.rm >= 0 ? regs[m.rm] : m.imm;
            MAR = base + off;
            c.signals = {"ADDR1MUX=" + a1, "ADDR2MUX=" + m.off_src, "GateADDR", "LD.MAR"};
            if (!m.lit) c.signals.push_back(std::string("SR1=") + REGN[m.rn]);
            if (m.rm >= 0) c.signals.push_back(std::string("SR2=") + REGN[m.rm]);
            c.has_bus = true; c.bus = MAR;
            std::string bs = m.lit ? "Align(PC,4) " + hex32(base) : src_desc(m.rn);
            std::string os = m.rm >= 0 ? src_desc(m.rm) : imm_s(off);
            c.desc = "MAR <- " + bs + " + " + os + " = " + hex32(MAR);
        });
        if (m.load) {
            add("FETCH_OPERANDS", "FETCH OPERANDS", [this, m, sz](CycleInfo& c) {
                MDR = mem_read_w(MAR, m.width);
                c.signals = {"MEM.EN", "R/W=READ", "LD.MDR"};
                if (is_peripheral(MAR)) c.signals.push_back("IOSEL=IO");
                c.desc = "MDR <- M[" + hex32(MAR) + "] (" + sz + ") = " + hex32(MDR);
            });
            add("STORE_RESULT", "STORE RESULT", [this, m, sz](CycleInfo& c) {
                uint32_t v = MDR;
                if (m.sign) v = m.width == 1 ? u32((int32_t)(int8_t)v) : u32((int32_t)(int16_t)v);
                reg_write(m.rt, v);
                c.signals = {std::string("LOAD EXT=") + (m.sign ? "S" : "Z") + sz, "GateMDR"};
                if (m.rt == 15) {
                    c.signals.insert(c.signals.end(), {"CLR THUMB BIT", "PCMUX=BUS", "LD.PC"});
                    c.branch = 1;
                } else {
                    c.signals.insert(c.signals.end(), {std::string("DR=") + REGN[m.rt], "LD.REG"});
                }
                c.has_bus = true; c.bus = v;
                c.desc = std::string(REGN[m.rt]) + " <- " + (m.sign ? "sign" : "zero") +
                         "-extend(MDR) = " + hex32(regs[m.rt]);
            });
        } else {
            add("FETCH_OPERANDS", "FETCH OPERANDS", [this, m](CycleInfo& c) {
                MDR = m.width == 4 ? regs[m.rt] : m.width == 2 ? (regs[m.rt] & 0xFFFF) : (regs[m.rt] & 0xFF);
                c.signals = {std::string("SR1=") + REGN[m.rt], "ALUK=PASS", "GateALU",
                             "STORE ALIGN", "LD.MDR"};
                c.has_bus = true; c.bus = regs[m.rt];
                c.desc = "MDR <- " + src_desc(m.rt) + " (through ALU pass-through)";
            });
            add("STORE_RESULT", "STORE RESULT", [this, m, sz](CycleInfo& c) {
                mem_write_w(MAR, MDR, m.width);
                c.signals = {"MEM.EN", "R/W=WRITE"};
                if (is_peripheral(MAR)) c.signals.push_back("IOSEL=IO");
                c.desc = "M[" + hex32(MAR) + "] (" + sz + ") <- MDR = " + hex32(MDR);
            });
        }
    }

    void build_branch(CycleInfo& ci, bool cond) {
        int c4 = (IR >> 8) & 0xF;
        static const char* cn[] = {"EQ","NE","CS","CC","MI","PL","VS","VC",
                                   "HI","LS","GE","LT","GT","LE","AL","??"};
        ci.signals = {"ADDR1MUX=PC", "ADDR2MUX=SEXT(offset)x2"};
        if (cond) ci.signals.push_back(std::string("COND=") + cn[c4]);
        ci.desc = cond ? std::string("Decode: conditional branch B") + cn[c4] + "; read flags"
                       : "Decode: branch; select PC-relative target";
        add("EXECUTE_PC", "EXECUTE", [this, cond, c4](CycleInfo& c) {
            int32_t off = cond ? sign_extend(IR & 0xFF, 8) * 2 : sign_extend(IR & 0x7FF, 11) * 2;
            uint32_t target = u32((int32_t)(_insn_addr + 4) + off);
            bool taken = !cond || check_cond(c4);
            exec16(_insn_addr, (uint16_t)IR);
            c.signals = {"ADDR1MUX=PC", "ADDR2MUX=SEXT(offset)x2"};
            if (cond) c.signals.push_back(std::string("BranchTaken=") + (taken ? "1" : "0"));
            c.has_bus = false;
            c.branch = taken ? 1 : 0;
            if (taken) {
                c.signals.push_back("PCMUX=ADDER");
                c.signals.push_back("LD.PC");
                c.desc = "Target = PC(" + hex32(_insn_addr + 4) + ") + " + std::to_string(off) +
                         " = " + hex32(target) + "; branch taken, PC <- target";
            } else {
                // Ch. 7: BranchTaken=0 selects the sequential PC and LD.PC still loads it.
                // The incrementer adds 0 (PCINC=+0), so the PC reloads the value fetch gave it.
                c.signals.insert(c.signals.end(), {"PCINC=+0", "PCMUX=INC", "LD.PC"});
                c.desc = std::string("Condition ") + cn[c4] + " false (NZCV=" + std::to_string(N) +
                         std::to_string(Z) + std::to_string(C) + std::to_string(V) +
                         "); branch not taken, PC <- PC + 0 = " + hex32(regs[15]);
            }
        });
    }

    void build_bx(CycleInfo& ci, bool link) {
        int rm = (IR >> 3) & 0xF;
        if (rm == 15 && strict) throw HardwareFault(bx_pc_msg(link));
        ci.signals = {std::string("SR1=") + REGN[rm]};
        ci.desc = std::string("Decode: ") + (link ? "BLX" : "BX") + " " + REGN[rm] + "; indirect branch";
        add("FETCH_OPERANDS", "FETCH OPERANDS", [this, rm](CycleInfo& c) {
            TMP = reg_read(rm);
            ALU_A = TMP;
            c.signals = {std::string("SR1=") + REGN[rm], "LD.ALUA"};
            c.desc = "ALU A <- target " + src_desc(rm);
        });
        if (link) {
            add("LINK", "STORE RESULT", [this](CycleInfo& c) {
                set_lr(regs[15] | 1);
                c.signals = {"GatePC", "SET THUMB BIT", "LD.LR"};
                c.has_bus = true; c.bus = regs[15];
                c.desc = "LR <- return address " + hex32(regs[15]) + " | 1 = " + hex32(regs[14]);
            });
        }
        add("EXECUTE_PC", "EXECUTE", [this, link, rm](CycleInfo& c) {
            bx_write_pc(TMP, std::string(link ? "BLX " : "BX ") + REGN[rm] + " (= " + hexs(TMP) + ")");
            c.signals = {"ALUK=PASS", "GateALU", "CLR THUMB BIT", "PCMUX=BUS", "LD.PC"};
            c.has_bus = true; c.bus = TMP;
            c.branch = 1;
            c.desc = "PC <- " + hex32(TMP) + " & ~1 = " + hex32(regs[15]) +
                     (TMP & 1 ? "" : "; bit 0 was clear, so the Pico takes a HardFault (INVSTATE) at the target");
        });
    }

    void build_bl(CycleInfo& ci, uint32_t word) {
        uint16_t hw1 = (word >> 16) & 0xFFFF, hw2 = word & 0xFFFF;
        bool blx = (hw2 & 0xD000) == 0xC000;
        uint32_t S = (hw1 >> 10) & 1, J1 = (hw2 >> 13) & 1, J2 = (hw2 >> 11) & 1;
        uint32_t I1 = (~(J1 ^ S)) & 1, I2 = (~(J2 ^ S)) & 1;
        int32_t off = blx
            ? sign_extend((S << 24) | (I1 << 23) | (I2 << 22) | ((hw1 & 0x3FFu) << 12) | (((hw2 >> 1) & 0x3FFu) << 2), 25)
            : sign_extend((S << 24) | (I1 << 23) | (I2 << 22) | ((hw1 & 0x3FFu) << 12) | ((hw2 & 0x7FFu) << 1), 25);
        ci.signals = {"DR=LR", "ADDR1MUX=PC", "ADDR2MUX=SEXT(offset)x2"};
        ci.desc = "Decode: BL; combine IR and IR2 offset fields = " + std::to_string(off);
        add("LINK", "STORE RESULT", [this](CycleInfo& c) {
            set_lr(regs[15] | 1);
            c.signals = {"GatePC", "SET THUMB BIT", "LD.LR"};
            c.has_bus = true; c.bus = regs[15];
            c.desc = "LR <- return address " + hex32(regs[15]) + " | 1 = " + hex32(regs[14]);
        });
        add("EXECUTE_PC", "EXECUTE", [this, off, blx](CycleInfo& c) {
            uint32_t base = regs[15];
            uint32_t t = u32((int32_t)base + off);
            if (blx) t &= ~3u;
            set_pc(t);
            c.signals = {"ADDR1MUX=PC", "ADDR2MUX=SEXT(offset)x2", "PCMUX=ADDER", "LD.PC"};
            c.branch = 1;
            c.desc = "PC <- " + hex32(base) + " + " + std::to_string(off) + " = " + hex32(regs[15]);
        });
    }

    void build_multi(CycleInfo& ci, Plan p, bool wide) {
        uint32_t list; int rn; bool load;
        if (wide) { list = IR2 & 0xFFFF; rn = IR & 0xF; load = (IR >> 4) & 1; }
        else if (p.kind == K_PUSH) { list = (IR & 0xFF) | ((IR & 0x100) ? 0x4000 : 0); rn = 13; load = false; }
        else if (p.kind == K_POP)  { list = (IR & 0xFF) | ((IR & 0x100) ? 0x8000 : 0); rn = 13; load = true; }
        else { list = IR & 0xFF; rn = (IR >> 8) & 7; load = p.kind == K_LDM; }
        bool down = p.kind == K_PUSH;
        // An empty list (UNPREDICTABLE): the RP2040 moves one word at Rn, LR
        // for PUSH and STM, PC for POP and LDM; only STM changes Rn (+4).
        bool empty = !wide && list == 0;
        if (empty) list = load ? 0x8000u : 0x4000u;
        uint32_t total = empty ? 0u : 4u * (uint32_t)p.nregs;
        uint32_t wb = empty ? 4u : total;
        const char* nm = p.kind == K_PUSH ? "PUSH" : p.kind == K_POP ? "POP" : load ? "LDM" : "STM";
        std::string pc_how = empty ? std::string(nm) + (p.kind == K_LDM ? std::string(" ") + REGN[rn] + "!" : "") +
                                     ", {} (an empty register list, UNPREDICTABLE)" : std::string("POP {PC}");
        ci.signals = {std::string("SR1=") + REGN[rn]};
        ci.desc = std::string("Decode: ") + nm + " of " + std::to_string(p.nregs) + " register(s)";
        add("EVALUATE_ADDRESS", "EVALUATE ADDRESS", [this, rn, down, total](CycleInfo& c) {
            MAR = down ? regs[rn] - total : regs[rn];
            c.signals = {std::string("ADDR1MUX=") + (rn == 13 ? "SP" : "SR1"),
                         down ? "ADDR2MUX=-4n" : "ADDR2MUX=0", "GateADDR", "LD.MAR",
                         std::string("SR1=") + REGN[rn]};
            c.has_bus = true; c.bus = MAR;
            // POP / LDM start at the base itself: "MAR <- SP = 0x...", once
            c.desc = down ? "MAR <- " + src_desc(rn) + " - " + std::to_string(total) + " = " + hex32(MAR)
                          : "MAR <- " + src_desc(rn);
        });
        for (int i = 0; i < 16; ++i) {
            if (!(list & (1u << i))) continue;
            if (load) {
                add("FETCH_OPERANDS", "FETCH OPERANDS", [this](CycleInfo& c) {
                    MDR = read32(MAR);
                    c.signals = {"MEM.EN", "R/W=READ", "LD.MDR"};
                    c.desc = "MDR <- M[" + hex32(MAR) + "] = " + hex32(MDR);
                });
                if (i == 15) {
                    add("EXECUTE_PC", "EXECUTE", [this, pc_how, empty](CycleInfo& c) {
                        bx_write_pc(MDR, pc_how, !empty);
                        MAR += 4;
                        c.signals = {"GateMDR", "CLR THUMB BIT", "PCMUX=BUS", "LD.PC", "MAR+4"};
                        c.has_bus = true; c.bus = MDR; c.branch = 1;
                        c.desc = "PC <- MDR & ~1 = " + hex32(regs[15]) + "; MAR <- MAR + 4";
                    });
                } else {
                    add("STORE_RESULT", "STORE RESULT", [this, i](CycleInfo& c) {
                        reg_write(i, MDR);
                        MAR += 4;
                        c.signals = {"GateMDR", std::string("DR=") + REGN[i], "LD.REG", "MAR+4"};
                        c.has_bus = true; c.bus = MDR;
                        c.desc = std::string(REGN[i]) + " <- MDR = " + hex32(MDR) + "; MAR <- MAR + 4";
                    });
                }
            } else {
                add("FETCH_OPERANDS", "FETCH OPERANDS", [this, i](CycleInfo& c) {
                    MDR = regs[i];
                    c.signals = {std::string("SR1=") + REGN[i], "ALUK=PASS", "GateALU", "LD.MDR"};
                    c.has_bus = true; c.bus = MDR;
                    c.desc = "MDR <- " + std::string(REGN[i]) + " = " + hex32(MDR);
                });
                add("STORE_RESULT", "STORE RESULT", [this](CycleInfo& c) {
                    write32(MAR, MDR);
                    c.signals = {"MEM.EN", "R/W=WRITE", "MAR+4"};
                    c.desc = "M[" + hex32(MAR) + "] <- MDR = " + hex32(MDR) + "; MAR <- MAR + 4";
                    MAR += 4;
                });
            }
        }
        if (p.writeback) {
            add("WRITEBACK", "STORE RESULT", [this, rn, down, wb](CycleInfo& c) {
                uint32_t v = down ? regs[rn] - wb : regs[rn] + wb;
                regs[rn] = v;
                c.signals = {std::string("ADDR1MUX=") + (rn == 13 ? "SP" : "SR1"),
                             down ? "ADDR2MUX=-4n" : "ADDR2MUX=+4n", "GateADDR",
                             std::string("SR1=") + REGN[rn], std::string("DR=") + REGN[rn],
                             rn == 13 ? "LD.SP" : "LD.REG"};
                c.has_bus = true; c.bus = v;
                c.desc = std::string(REGN[rn]) + " <- " + REGN[rn] + (down ? " - " : " + ") +
                         std::to_string(wb) + " = " + hex32(v);
            });
        }
    }

    // ── one clock cycle ──────────────────────────────────────────────────────

    CycleInfo step_cycle() {
        CycleInfo ci;
        if (halted) { ci.state = "HALTED"; ci.phase = "HALTED"; ci.desc = "Processor is halted"; return ci; }
        if (!in_insn) { invstate_stop(); begin_fetch(); }

        uint32_t r0[16]; std::memcpy(r0, regs, sizeof r0);
        int f0[4] = {N, Z, C, V};
        uint32_t d0[6] = {MAR, MDR, IR, IR2, ALU_A, ALU_B};
        std::vector<MemWrite> mlog;

        std::string state = uops[upc].state, phase = uops[upc].phase;
        auto fn = uops[upc].fn;   // copy: DECODE may grow uops
        ci.state = state; ci.phase = phase; ci.index = (int)upc;
        mem_log = &mlog;
        // instruction fetches are not data accesses
        count_data = phase != "FETCH";   // FETCH_OPERANDS (phase FETCH OPERANDS) does count
        try {
            fn(ci);
        } catch (...) {
            // a fault: the PC points back at the instruction that caused it
            // (as the address a real HardFault reports)
            mem_log = nullptr; count_data = false; fetching = false; in_insn = false; uops.clear();
            regs[15] = _insn_addr;
            throw;
        }
        count_data = false;
        mem_log = nullptr;
        ci.insn_addr = _insn_addr;
        upc++; cycles++;
        ci.total = insn_total;

        static const char* FN[4] = {"N", "Z", "C", "V"};
        static const char* DN[6] = {"MAR", "MDR", "IR", "IR2", "ALU_A", "ALU_B"};
        for (int i = 0; i < 16; ++i)
            if (regs[i] != r0[i]) ci.changes.push_back({CH_REG, REGN[i], r0[i], regs[i], 0, 4});
        int f1[4] = {N, Z, C, V};
        for (int i = 0; i < 4; ++i)
            if (f1[i] != f0[i]) ci.changes.push_back({CH_FLAG, FN[i], (uint32_t)f0[i], (uint32_t)f1[i], 0, 1});
        uint32_t d1[6] = {MAR, MDR, IR, IR2, ALU_A, ALU_B};
        for (int i = 0; i < 6; ++i)
            if (d1[i] != d0[i]) ci.changes.push_back({CH_DP, DN[i], d0[i], d1[i], 0, 4});
        for (auto& w : mlog) {
            char b[32]; std::snprintf(b, sizeof b, w.io ? "IO[0x%08X]" : "M[0x%04X]", w.addr);
            ci.changes.push_back({w.io ? CH_IO : CH_MEM, b, w.old_v, w.val, w.addr, w.width});
        }

        if (upc >= uops.size()) {
            in_insn = false;
            ci.last = true;
            bool wide = is_32bit_thumb((uint16_t)IR);
            finish_rec((uint16_t)IR, (uint16_t)IR2, wide);
            check_halt();
        }
        return ci;
    }

    // Name of the state the next step_cycle() will execute.
    std::string next_state() const {
        if (halted) return "HALTED";
        if (!in_insn) return "FETCH_ADDR";
        return uops[upc].state;
    }

    // ── SVC ──────────────────────────────────────────────────────────────────

    void exec_svc(int num) {
        if (svc_handler) {
            py::gil_scoped_acquire acquire;
            svc_handler(num);
        }
    }
};


// ═════════════════════════════════════════════════════════════════════════════
//  pybind11 module
// ═════════════════════════════════════════════════════════════════════════════

PYBIND11_MODULE(_picosim_core, m) {
    m.doc() = "ARMv6-M CPU core (C++)";
    m.attr("ROM_BASE") = ROM_BASE;     m.attr("ROM_SIZE") = ROM_SIZE;
    m.attr("FLASH_BASE") = FLASH_BASE; m.attr("FLASH_SIZE") = FLASH_SIZE;
    m.attr("SRAM_BASE") = SRAM_BASE;   m.attr("SRAM_SIZE") = SRAM_SIZE;
    m.attr("SRAM_NS_BASE") = SRAM_NS_BASE; m.attr("SRAM_NS_SIZE") = SRAM_NS_SIZE;
    py::register_exception<HardwareFault>(m, "HardwareFault", PyExc_RuntimeError);
    py::register_exception<TeachingStop>(m, "TeachingStop", PyExc_RuntimeError);
    m.attr("CODE_SLOTS") = CODE_SLOTS;

    py::class_<CPUCore>(m, "CPUCore")
        .def(py::init<>())

        // ── raw memory access (loading, the debugger) ─────────────────────
        // Addresses are the RP2040's; a range must lie inside one of ROM,
        // flash or SRAM (either view).  These never fault on ROM or flash.
        .def("load_memory", [](CPUCore& self, py::bytes data, uint32_t addr) {
            auto buf = data.cast<std::string_view>();
            if (!buf.size()) return;
            if (!self.in_one_memory(addr, buf.size()))
                throw std::runtime_error("load_memory: " + hex32(addr) + " + " + std::to_string(buf.size()) +
                                         " bytes is not inside ROM, flash or SRAM");
            // one block copy into the memory's array (byte by byte only for the
            // SRAM view whose addresses are not one straight run)
            const int k = mem_kind(addr);
            if (k == MK_ROM) {
                std::memcpy(self.rom + (addr - ROM_BASE), buf.data(), buf.size());
            } else if (k == MK_SRAM) {
                std::memcpy(self.sram + (addr - SRAM_BASE), buf.data(), buf.size());
            } else if (k == MK_FLASH) {
                const size_t o = addr - FLASH_BASE;
                if (o + buf.size() > self.flash.size()) self.flash.resize(o + buf.size(), FLASH_ERASED);
                std::memcpy(self.flash.data() + o, buf.data(), buf.size());
            } else {
                for (size_t i = 0; i < buf.size(); ++i) self.mem_set(addr + (uint32_t)i, (uint8_t)buf[i]);
            }
        }, py::arg("data"), py::arg("addr"))
        .def("get_memory", [](CPUCore& self) {
            return py::bytes(reinterpret_cast<const char*>(self.sram), SRAM_SIZE);
        }, "All of SRAM (0x20000000-0x20041FFF): the memory a program changes.")
        .def("get_flash", [](CPUCore& self) {
            return py::bytes(reinterpret_cast<const char*>(self.flash.data()), self.flash.size());
        }, "Flash from 0x10000000 as loaded (the rest reads as erased, 0xFF).")
        .def("get_mem_slice", [](CPUCore& self, uint32_t addr, uint32_t length) {
            if (length && !self.in_one_memory(addr, length))
                throw std::runtime_error("get_mem_slice: " + hex32(addr) + " + " + std::to_string(length) +
                                         " bytes is not inside ROM, flash or SRAM");
            std::string out(length, '\0');
            for (uint32_t i = 0; i < length; ++i) out[i] = (char)self.mem_get(addr + i);
            return py::bytes(out);
        })
        .def("set_mem_byte", [](CPUCore& self, uint32_t addr, uint8_t val) {
            if (mem_kind(addr) == MK_IO)
                throw std::runtime_error("set_mem_byte: " + hex32(addr) + " is not in ROM, flash or SRAM");
            self.mem_set(addr, val);
        })
        .def_static("mem_kind", [](uint32_t addr) {
            static const char* K[] = {"io", "rom", "flash", "sram", "sram"};   // either view of SRAM
            return std::string(K[mem_kind(addr)]);
        }, "'rom', 'flash', 'sram' or 'io' (anything else) for an address.")
        .def_static("code_slot", [](uint32_t addr) -> py::object {
            uint32_t s = code_slot(addr);
            return s == NO_SLOT ? py::object(py::none()) : py::object(py::int_(s));
        }, "The profile slot of a code address (None: not profiled).")
        .def_static("slot_addr", [](uint32_t slot) { return slot_addr(slot); })
        .def("read8",  [](CPUCore& self, uint32_t a) { return self.read8(a); })
        .def("read16", [](CPUCore& self, uint32_t a) { return self.read16(a); })
        .def("read32", [](CPUCore& self, uint32_t a) { return self.read32(a); })
        .def("write8",  [](CPUCore& self, uint32_t a, uint32_t v) { self.write8(a, v); })
        .def("write16", [](CPUCore& self, uint32_t a, uint32_t v) { self.write16(a, v); })
        .def("write32", [](CPUCore& self, uint32_t a, uint32_t v) { self.write32(a, v); })

        // ── registers ─────────────────────────────────────────────────────
        .def_property("pc",
            [](const CPUCore& self) { return self.get_pc(); },
            [](CPUCore& self, uint32_t v) { self.set_pc(v); })
        .def_property("sp",
            [](const CPUCore& self) { return self.get_sp(); },
            [](CPUCore& self, uint32_t v) { self.set_sp(v); })
        .def_property("lr",
            [](const CPUCore& self) { return self.get_lr(); },
            [](CPUCore& self, uint32_t v) { self.set_lr(v); })
        .def("get_reg", [](const CPUCore& self, int n) { return self.regs[n & 15]; })
        .def("set_reg", [](CPUCore& self, int n, uint32_t v) { self.reg_write(n & 15, v); })
        .def_property("regs",
            [](const CPUCore& self) {
                return std::vector<uint32_t>(self.regs, self.regs + 16);
            },
            [](CPUCore& self, const std::vector<uint32_t>& r) {
                for (int i = 0; i < 16 && i < (int)r.size(); ++i) self.regs[i] = r[i];
            })

        // ── flags ─────────────────────────────────────────────────────────
        .def_readwrite("N", &CPUCore::N)
        .def_readwrite("Z", &CPUCore::Z)
        .def_readwrite("C", &CPUCore::C)
        .def_readwrite("V", &CPUCore::V)

        // ── state ─────────────────────────────────────────────────────────
        .def_readwrite("halted", &CPUCore::halted)
        .def_readwrite("steps",  &CPUCore::steps)
        .def_readwrite("trace",  &CPUCore::trace)
        .def_readwrite("strict", &CPUCore::strict,
             "Fault on unaligned accesses and non-Thumb branch targets, as the Pico does")
        .def_readwrite("rom_store_stop", &CPUCore::rom_store_stop,
             "Stop on an instruction's store into ROM (default, for students); off, drop it as the Pico does")
        .def_readwrite("rom_stores_dropped", &CPUCore::rom_stores_dropped,
             "ROM stores dropped while rom_store_stop was off")
        .def_property_readonly("access", [](const CPUCore& s) {
            return s.fetching ? "fetch" : s.count_data ? "data" : "debug";
        }, "What is reading memory right now: an instruction 'fetch', an instruction's 'data' access, or 'debug' (the API)")
        .def_readwrite("PRIMASK", &CPUCore::PRIMASK)
        .def_readwrite("CONTROL", &CPUCore::CONTROL)
        .def_readwrite("PSP", &CPUCore::PSP)
        // a BX / BLX / POP {PC} to an even address: the fault waiting at the
        // target (Explain's forecast copies it, review panel S8)
        .def_readwrite("invstate_pending", &CPUCore::invstate_pending)
        .def_readwrite("invstate_pc", &CPUCore::invstate_pc)
        .def_readwrite("invstate_msg", &CPUCore::invstate_msg)

        // ── callbacks ─────────────────────────────────────────────────────
        .def_readwrite("peripheral_read",  &CPUCore::peripheral_read)
        .def_readwrite("peripheral_write", &CPUCore::peripheral_write)
        .def_readwrite("svc_handler",      &CPUCore::svc_handler)

        // ── execution ─────────────────────────────────────────────────────
        .def("step",       &CPUCore::step)
        .def("check_halt", &CPUCore::check_halt)
        .def("run", &CPUCore::run,
             py::arg("max_steps") = -1,
             "Run until halted (or max_steps if >= 0). Releases the GIL.")
        .def("run_until", &CPUCore::run_until, py::arg("max_steps"), py::arg("stops"),
             "Run up to max_steps, stopping at a (sorted) stop address after the first "
             "instruction, and just before any SVC #3 (getchar). Returns instructions run.")
        .def("is_32bit_thumb", [](CPUCore&, uint16_t hw) {
            return CPUCore::is_32bit_thumb(hw);
        })

        // ── cycle-level execution ─────────────────────────────────────────
        .def("step_cycle", [](CPUCore& self) {
            CycleInfo ci = self.step_cycle();
            py::list changes;
            static const char* KN[] = {"reg", "flag", "datapath", "mem", "io"};
            for (auto& c : ci.changes) {
                py::dict d;
                d["kind"] = KN[c.kind]; d["name"] = c.name;
                d["old"] = c.old_v; d["new"] = c.new_v;
                if (c.kind >= CH_MEM) { d["addr"] = c.addr; d["width"] = c.width; }
                changes.append(d);
            }
            py::dict d;
            d["state"] = ci.state; d["phase"] = ci.phase; d["desc"] = ci.desc;
            d["signals"] = ci.signals;
            d["bus"] = ci.has_bus ? py::object(py::int_(ci.bus)) : py::object(py::none());
            d["branch"] = ci.branch < 0 ? py::object(py::none()) : py::object(py::bool_(ci.branch == 1));
            d["insn_addr"] = ci.insn_addr; d["index"] = ci.index; d["total"] = ci.total;
            d["last"] = ci.last; d["changes"] = changes;
            return d;
        }, "Advance exactly one clock cycle; returns a description of the cycle.")
        .def("next_state", &CPUCore::next_state)
        .def_property_readonly("in_insn", [](const CPUCore& s) { return s.in_insn; })
        .def_property_readonly("insn_addr", [](const CPUCore& s) { return s._insn_addr; })
        .def_property_readonly("cycle_index", [](const CPUCore& s) { return s.in_insn ? (int)s.upc : 0; })
        .def_property_readonly("insn_total", [](const CPUCore& s) { return s.insn_total; })
        .def_readwrite("cycles", &CPUCore::cycles)
        // ── live RP2040 cycle count (picosim/timing.py install) ───────────
        .def("m0_set_table", [](CPUCore& s, py::bytes narrow,
                                const std::vector<std::vector<uint32_t>>& wide,
                                int load_extra, int store_extra, int mul) {
            // the same table as 65,536 uint16 codes (this machine's byte order,
            // timing._m0_table_args) in one bytes object: one copy instead of
            // converting 65,536 Python ints
            auto buf = narrow.cast<std::string_view>();
            if (buf.size() != 0x10000 * 2) throw std::invalid_argument("m0_set_table: 131072 bytes expected");
            for (const auto& w : wide)
                if (w.size() != 5) throw std::invalid_argument("m0_set_table: wide rows are [m1, v1, m2, v2, code]");
            s.m0_narrow.resize(0x10000);
            std::memcpy(s.m0_narrow.data(), buf.data(), buf.size());
            s.m0_wide = wide;
            s.m0_apb_load_extra = load_extra; s.m0_apb_store_extra = store_extra; s.m0_mul = mul;
            s.m0_ready = true;
        }, "Turn on the live RP2040 cycle count from a bytes table (timing.install calls this)")
        .def("m0_set_table", [](CPUCore& s, const std::vector<uint16_t>& narrow,
                                const std::vector<std::vector<uint32_t>>& wide,
                                int load_extra, int store_extra, int mul) {
            if (narrow.size() != 0x10000) throw std::invalid_argument("m0_set_table: 65536 codes expected");
            for (const auto& w : wide)
                if (w.size() != 5) throw std::invalid_argument("m0_set_table: wide rows are [m1, v1, m2, v2, code]");
            s.m0_narrow = narrow; s.m0_wide = wide;
            s.m0_apb_load_extra = load_extra; s.m0_apb_store_extra = store_extra; s.m0_mul = mul;
            s.m0_ready = true;
        }, "Turn on the live RP2040 cycle count (timing.install calls this)")
        .def_readwrite("m0_cycles", &CPUCore::m0_cycles,
             "RP2040 (Cortex-M0+) cycles of the instructions completed so far (timing.py's m0plus rules)")
        .def_readwrite("m0_untimed", &CPUCore::m0_untimed,
             "Completed instructions with no RP2040 time (SVC, BKPT)")
        .def_readonly("m0_last", &CPUCore::m0_last, "The last completed instruction's RP2040 cycles (-1: untimed)")
        .def_readonly("m0_ready", &CPUCore::m0_ready)
        .def("m0_code", [](const CPUCore& s, uint16_t hw1, uint16_t hw2) {
            return s.m0_code(hw1, hw2, CPUCore::is_32bit_thumb(hw1));
        }, "The timing code the core uses for an encoding (rule << 8 | n)")
        .def_property_readonly("datapath", [](const CPUCore& s) {
            py::dict d;
            d["MAR"] = s.MAR; d["MDR"] = s.MDR; d["IR"] = s.IR; d["IR2"] = s.IR2;
            d["ALU_A"] = s.ALU_A; d["ALU_B"] = s.ALU_B;
            return d;
        })
        // ── profiling ──────────────────────────────────────────────────────
        .def("reset_profile", &CPUCore::reset_profile)
        .def("profile", [](const CPUCore& s) {
            // one dict per address that has executed: totals over all executions,
            // in address order
            py::list out;
            auto add = [&](uint32_t addr, const AddrProf& a) {
                py::dict d;
                d["addr"] = addr; d["hw1"] = a.hw1; d["hw2"] = a.hw2;
                d["execs"] = a.execs; d["branched"] = a.branched; d["taken"] = a.taken;
                d["reads"] = std::vector<uint64_t>(a.reads, a.reads + 4);
                d["writes"] = std::vector<uint64_t>(a.writes, a.writes + 4);
                out.append(d);
            };
            auto other = s.prof_other.begin();
            for (; other != s.prof_other.end() && other->first < FLASH_BASE; ++other)
                add(other->first, other->second);
            for (size_t i = 0; i < s.prof.size(); ++i)
                if (s.prof[i].execs) add(slot_addr((uint32_t)i), s.prof[i]);
            for (; other != s.prof_other.end(); ++other)
                add(other->first, other->second);
            return out;
        }, "Per-address execution totals: execs, branched, data reads/writes by region [RAM, SIO, APB, AHB].")
        .def("itrace_enable", [](CPUCore& s, size_t cap) {
            s.itrace_cap = cap; s.itrace.clear(); s.itrace_dropped = 0;
            if (cap) s.itrace.reserve(std::min<size_t>(cap, 1u << 20));
        }, py::arg("cap"), "Record every completed instruction (code_slot(address) << 1 | taken, or 0xFFFF), up to cap entries; 0 turns it off.")
        .def("itrace_len", [](const CPUCore& s) { return s.itrace.size(); })
        .def_readonly("itrace_dropped", &CPUCore::itrace_dropped)
        .def("itrace", [](const CPUCore& s, size_t start, size_t n) {
            size_t a = std::min(start, s.itrace.size());
            size_t b = std::min(s.itrace.size(), a + n);
            return std::vector<uint16_t>(s.itrace.begin() + a, s.itrace.begin() + b);
        }, py::arg("start") = 0, py::arg("n") = (size_t)-1, "Trace codes [start, start+n).")
        .def("heat_set_table", [](CPUCore& s, const std::vector<std::pair<uint16_t, std::vector<std::vector<uint16_t>>>>& entries, size_t ncomp) {
            for (auto& v : s.heat_cycles) v.clear();
            for (const auto& e : entries) s.heat_cycles[e.first] = e.second;
            s.heat_ncomp = ncomp;
        }, py::arg("entries"), py::arg("ncomp"), "For each trace code: the component indices of each of its cycles.")
        .def("heat_timeline", [](const CPUCore& s, uint64_t start, uint64_t end, uint64_t bucket) {
            std::vector<uint32_t> v;
            { py::gil_scoped_release release; v = s.heat_timeline(start, end, bucket); }
            return v;
        }, py::arg("start"), py::arg("end"), py::arg("bucket"), "Component use per bucket over traced cycles [start, end).")
        .def("heat_trace_cycles", &CPUCore::heat_trace_cycles)
        .def("recent", [](const CPUCore& s, size_t n) {
            // the last n completed instructions, oldest first
            py::list out;
            uint64_t have = std::min<uint64_t>(s.recent_n, CPUCore::RECENT);
            n = std::min<uint64_t>(n, have);
            for (uint64_t k = s.recent_n - n; k < s.recent_n; ++k) {
                const InsnRec& r = s.recent[k % CPUCore::RECENT];
                py::dict d;
                d["seq"] = r.seq; d["addr"] = r.addr; d["hw1"] = r.hw1; d["hw2"] = r.hw2;
                d["branched"] = r.branched; d["cond_taken"] = r.cond_taken;
                d["reads"] = std::vector<int>(r.reads, r.reads + 4);
                d["writes"] = std::vector<int>(r.writes, r.writes + 4);
                out.append(d);
            }
            return out;
        }, py::arg("n") = 64, "The last n completed instructions with their data accesses by region.")
        .def_static("insn_cycle_count", [](uint16_t hw1, uint16_t hw2) {
            return CPUCore::insn_cycle_count(hw1, hw2);
        })
        ;
}
