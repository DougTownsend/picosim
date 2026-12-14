/**
 * picosim_core.cpp — ARMv6-M (Cortex-M0+) CPU core in C++
 *
 * Exposes CPUCore, Bus and System to Python via pybind11.
 * Memory is the RP2040's: ROM at 0x00000000, XIP flash at 0x10000000
 * (picosim's OS, then the program's code and constants) and SRAM at
 * 0x20000000-0x20041FFF (its data and stack, also seen bank by bank at
 * 0x21000000-0x2103FFFF) live in C++ in a Bus; every other address is
 * dispatched to the Bus's Python callbacks for GPIO etc.
 * SVC syscalls are dispatched to a per-core Python callback.
 *
 * A System is the RP2040's two cores on one Bus (Stage 5, T1): both see the
 * same memory and peripherals.  Core 1 is parked (asleep, as after reset)
 * until something launches it.  A CPUCore made on its own gets a Bus of its
 * own, so scratch cores and replays work as before.
 */

#include <pybind11/pybind11.h>
#include <pybind11/functional.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <exception>
#include <tuple>
#include <map>
#include <memory>
#include <functional>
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
    int         exc = 0;           // an exception entry's cycle: the exception's number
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

// ── Bus ──────────────────────────────────────────────────────────────────────
// What the RP2040's two cores share: ROM, flash, SRAM and every other address
// (the peripherals, through Python callbacks).  Bus contention is not
// modelled yet (Stage 5, T5).

class CPUCore;

struct Bus {
    // The cores on this bus (each core sets its own slot): a WFE
    // may sleep while the other core runs, since its SEV can wake it.
    CPUCore* core_ptr[2] = {nullptr, nullptr};
    uint8_t  rom[ROM_SIZE];      // the OS (read-only to the program)
    uint8_t  sram[SRAM_SIZE];    // data and the stack
    std::vector<uint8_t> flash;  // the program, as loaded; the rest of flash reads FLASH_ERASED
    // peripheral_read(addr, nbytes) -> int
    std::function<uint32_t(uint32_t, int)> peripheral_read;
    // peripheral_write(addr, val, nbytes) -> None
    std::function<void(uint32_t, uint32_t, int)> peripheral_write;
    // The core whose access is going on: set before each peripheral
    // callback, so a per-core register (SIO CPUID, the FIFOs) can answer.
    int active_core = 0;
    // Interrupt request lines IRQ0-31 from the peripherals (level, 1 =
    // asserted), one word per core: most lines reach both cores' NVICs, but
    // IO_IRQ_BANK0 (IRQ 13) comes from each core's own PROCn_INTS and
    // SIO_IRQ_PROCn reaches core n only.  The peripherals in Python set them
    // (set_core_irq_lines); each core latches a line that is high into its
    // NVIC's pending bits.
    uint32_t irq_lines_c[2] = {0, 0};
    // lines_cb(core) -> that core's lines at its own time (bus.active_core
    // is set to it first).  With two cores one can move a peripheral's time
    // past the other's; a core that sees a new line asks again at its time,
    // so it does not take an interrupt before the line rose (review 12-06).
    std::function<uint32_t(int)> lines_cb;
    // Time events of the peripherals (a TIMER alarm): event_cb(now) is
    // called at the first instruction boundary at or after next_event (RP2040
    // cycles, CPUCore::m0_cycles) and returns the next one (UINT64_MAX: none).
    // It brings the peripherals up to date and sets irq_lines.
    std::function<uint64_t(uint64_t)> event_cb;
    uint64_t next_event = UINT64_MAX;
    // SEV signals every core (ARMv6-M): each SEV counts here, and a core whose
    // sev_seen is older sets its event register when it next looks (WFE, or
    // asleep in WFE).  A FIFO write sends no event: measured, campaign I.
    uint64_t sev_count = 0;
    // Decision E4 for instructions with several data accesses (LDM/STM/PUSH/
    // POP): before each access after the first, access_hook(core, cycle) lets
    // the scheduler run the other core up to that cycle.  Only while
    // `interleave` (both cores running); never nested (hook_busy).
    std::function<void(int, uint64_t)> access_hook;
    bool interleave = false;
    bool hook_busy = false;
    // Read-only look ahead (interrupt-timing-plan step 2b): irq_rise_cb(now)
    // -> (the first cycle after now at which a peripheral IRQ line rises,
    // the lines rising then).  Changes nothing in the peripherals.
    std::function<std::pair<uint64_t, uint32_t>(uint64_t)> irq_rise_cb;

    Bus() {
        std::memset(rom, 0, sizeof(rom));
        std::memset(sram, 0, sizeof(sram));
    }

    // One byte of ROM, flash or SRAM (0 for any other address: only an
    // unaligned access by a non-strict core can run off the end of one).
    uint8_t get(uint32_t a) const {
        switch (mem_kind(a)) {
        case MK_ROM:   return rom[a - ROM_BASE];
        case MK_SRAM:  return sram[a - SRAM_BASE];
        case MK_SRAM_NS: return sram[ns_sram_offset(a)];
        case MK_FLASH: { uint32_t o = a - FLASH_BASE; return o < flash.size() ? flash[o] : FLASH_ERASED; }
        default:       return 0;
        }
    }
    // Store one byte (the loader and the debugger can write ROM and flash).
    void set(uint32_t a, uint8_t v) {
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
};

// ── exceptions (Stage 4) ─────────────────────────────────────────────────────
// Exception numbers (ARMv6-M B1.5.2) and the RP2040's numbers for them,
// measured on a Pico by Level 5's campaign D4 (hwfacts/exceptions.json).
enum { EXC_NMI = 2, EXC_HARDFAULT = 3, EXC_SVCALL = 11, EXC_PENDSV = 14, EXC_SYSTICK = 15,
       EXC_IRQ0 = 16, EXC_COUNT = 48 };
static const int EXC_ENTRY_CYCLES  = 12;   // pending (and takeable) -> the handler's first instruction
static const int EXC_RETURN_CYCLES = 13;   // from the start of BX LR (EXC_RETURN) to the next instruction, BX included
static const int TAIL_CHAIN_CYCLES = 11;   // from the start of BX LR to the next handler's first instruction
static const int SVC_CYCLES        = 1;    // SVC itself: SVC + entry = 13, as measured
static const int SYSTICK_PEND_DELAY = 3;   // count reaching 0 -> takeable (measured: 15 to the handler = 3 + 12)
static const int STORE_PEND_DELAY  = 2;    // a store that pends (ICSR, ISPR, a peripheral) -> takeable 2 cycles after it ends
static const int CPSIE_DELAY       = 1;    // CPSIE i / MSR PRIMASK lowering the mask -> seen 1 cycle after it ends
static const uint32_t CLK_PER_US   = 125;  // clk_sys 125 MHz; the 1 us reference tick (TIMER, SysTick CLKSOURCE 0): measured 125.001
static const uint32_t CPUID_VALUE  = 0x410CC601u;
static const uint64_t NEVER = UINT64_MAX;

// The System Control Space registers picosim has (0xE000E000-0xE000EFFF,
// one set per core); any other address there goes to the Python side
// (which stops: not simulated).
static inline bool is_scs(uint32_t a) { return (a >> 12) == 0xE000Eu; }

static const char* exc_name(int n) {
    switch (n) {
    case EXC_NMI: return "NMI"; case EXC_HARDFAULT: return "HardFault"; case EXC_SVCALL: return "SVCall";
    case EXC_PENDSV: return "PendSV"; case EXC_SYSTICK: return "SysTick";
    default: return n >= EXC_IRQ0 ? "IRQ" : "reserved";
    }
}
// The RP2040's interrupt sources (datasheet 2.3.2, Table 80).
static const char* IRQ_NAMES[26] = {
    "TIMER_IRQ_0", "TIMER_IRQ_1", "TIMER_IRQ_2", "TIMER_IRQ_3", "PWM_IRQ_WRAP", "USBCTRL_IRQ",
    "XIP_IRQ", "PIO0_IRQ_0", "PIO0_IRQ_1", "PIO1_IRQ_0", "PIO1_IRQ_1", "DMA_IRQ_0", "DMA_IRQ_1",
    "IO_IRQ_BANK0", "IO_IRQ_QSPI", "SIO_IRQ_PROC0", "SIO_IRQ_PROC1", "CLOCKS_IRQ", "SPI0_IRQ",
    "SPI1_IRQ", "UART0_IRQ", "UART1_IRQ", "ADC_IRQ_FIFO", "I2C0_IRQ", "I2C1_IRQ", "RTC_IRQ"};
static std::string exc_label(int n) {
    if (n < EXC_IRQ0) return std::string(exc_name(n));
    int irq = n - EXC_IRQ0;
    return "IRQ " + std::to_string(irq) + (irq < 26 ? std::string(" (") + IRQ_NAMES[irq] + ")" : std::string(""));
}
// The Pico SDK's name for an exception's handler (crt0.S).
static std::string isr_name(int n) {
    switch (n) {
    case EXC_NMI: return "isr_nmi"; case EXC_HARDFAULT: return "isr_hardfault";
    case EXC_SVCALL: return "isr_svcall"; case EXC_PENDSV: return "isr_pendsv"; case EXC_SYSTICK: return "isr_systick";
    default: return n >= EXC_IRQ0 ? "isr_irq" + std::to_string(n - EXC_IRQ0) : "isr_invalid";
    }
}

// ── CPUCore ──────────────────────────────────────────────────────────────────

class CPUCore {
public:
    // ── state ────────────────────────────────────────────────────────────────
    // The memory this core sees.  bus_ref keeps it alive; bus is the same
    // pointer, kept raw for the memory hot path.
    std::shared_ptr<Bus> bus_ref;
    Bus*     bus;
    int      core_id = 0;    // 0 or 1 (SIO CPUID)
    // Parked: asleep as core 1 is after reset (step and run do nothing).
    bool     parked = false;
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
    // R13 (regs[13]) is always the stack pointer in use; the other one is
    // kept in sp_other: PSP while MSP is in use, MSP while PSP is (Thread
    // mode with CONTROL.SPSEL = 1).  Handler mode always uses MSP.
    uint32_t PRIMASK = 0, CONTROL = 0, sp_other = 0;
    uint32_t IPSR = 0;            // the exception being handled (0: Thread mode)

    // ── exceptions: the NVIC, SCB and SysTick of this core ──────────────────
    // Each RP2040 core has its own (datasheet 2.4); all IRQ lines go to both.
    uint64_t exc_pending = 0, exc_active = 0;   // bit n = exception n
    uint64_t pend_at[EXC_COUNT];                // when a pending exception becomes takeable (m0 time)
    uint32_t VTOR = 0, SHPR2 = 0, SHPR3 = 0, SCR = 0, NVIC_ISER = 0, NVIC_IPR[8] = {0};
    uint32_t MPU_CTRL = 0, MPU_RNR = 0, MPU_RBAR[8] = {0}, MPU_RASR[8] = {0};
    // SysTick, kept lazily: syst_cvr is the count at tick syst_tick of its clock
    uint32_t SYST_CSR = 0, SYST_RVR = 0, syst_cvr = 0;
    uint64_t syst_tick = 0;
    bool     syst_countflag = false;
    // No new exception is taken before hold_until (a store that pends one,
    // or lowers PRIMASK, acts a little later: STORE_PEND_DELAY, CPSIE_DELAY).
    // An instruction asks for a hold in hold_req; the boundary after it turns
    // that into a time.  A DSB or ISB cancels it ("only a DSB/ISB guarantees
    // it at once", D4).
    uint64_t hold_until = 0;
    int      hold_req = 0;
    // A load from an APB peripheral (2 cycles plus the APB wait states): an
    // exception that becomes takeable after its first 2 cycles is not taken
    // at its end but after the next instruction (D4 step 0, hwfacts/
    // exceptions_short_insns.json: LDR from APB at k = -1 and 0).  The load
    // that ended at quiet_end; takeable later than quiet_from waits.
    uint64_t quiet_from = 0, quiet_end = 0;
    // The boundary check (exc_service) runs only when something may have
    // changed: exc_dirty, a time reached (next_check), or a new IRQ line.
    bool     exc_dirty = true;
    uint64_t next_check = 0;
    // SVCs from this address range are picosim's OS calls (putchar, getchar):
    // they call svc_handler directly, as before Stage 4, because on a Pico
    // these calls do not use SVC at all.  Any other SVC is a real SVCall
    // exception.  The default (all addresses) keeps a lone core as it was.
    uint32_t svc_host_lo = 0, svc_host_hi = 0xFFFFFFFFu;
    bool     svc_exception = false;   // the instruction just run was an SVC taken as an exception
    // The OS's default handler (os.s isr_unhandled, with bit 0 set): an
    // exception whose vector is this one stops the program, naming the
    // handler it lacks (the SDK's default handler stops at a breakpoint).
    uint32_t unhandled_vector = 0;
    // An exception return the instruction in progress started (BX or POP of
    // an EXC_RETURN value in Handler mode): done when the instruction ends.
    uint32_t exc_return_value = 0;
    bool     exc_return_pending = false;
    // Sleeping in WFI or WFE until something wakes the core.
    bool     sleeping = false;
    std::string sleep_why;
    bool     event_reg = false;       // the WFE/SEV event register
    uint64_t sev_seen = 0;            // the bus's sev_count when this core last looked
    uint64_t exc_entries = 0;         // exceptions taken (each one a step)
    uint64_t sleep_cycles = 0;        // RP2040 cycles spent asleep (counted in m0_cycles)
    // The exception sequence in progress (step_cycle): its number, or 0
    int      exc_seq = 0;
    std::string last_exc;             // what the last exception step did, for the views
    // A BX/BLX/POP/LDM to an address with bit 0 clear: as on the RP2040
    // (Level 5, B4) the branch completes and the stop (the chip's INVSTATE
    // HardFault) comes when the target would run.  Dropped if the PC is
    // moved before then.
    bool        invstate_pending = false;
    uint32_t    invstate_pc = 0;
    std::string invstate_msg;

    // Python callback (the peripherals' callbacks are on the Bus)
    // svc_handler(num) -> None  (reads and sets registers through the core)
    std::function<void(int)> svc_handler;

    CPUCore() : CPUCore(std::make_shared<Bus>(), 0) {}

    ~CPUCore() { if (bus && bus->core_ptr[core_id] == this) bus->core_ptr[core_id] = nullptr; }
    CPUCore(std::shared_ptr<Bus> b, int id) : bus_ref(std::move(b)), core_id(id) {
        if (!bus_ref) throw std::invalid_argument("CPUCore: no bus");
        if (id != 0 && id != 1) throw std::invalid_argument("CPUCore: core_id must be 0 or 1");
        bus = bus_ref.get();
        bus->core_ptr[id] = this;                // the other core's WFE can see it (peer_running)
        std::memset(regs, 0, sizeof(regs));
        N = Z = C = V = 0;
        halted = false;
        steps = 0;
        trace = false;
        _insn_addr = 0;
        for (auto& t : pend_at) t = 0;
    }

    // ── datapath state (cycle-level model of the teaching datapath) ──────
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
            m0_last = svc_exception ? SVC_CYCLES : m0_insn_cycles(hw1, hw2, wide);
            if (m0_last >= 0) m0_last += exc_extra;      // an exception return / tail-chain (measured)
            if (m0_last < 0) m0_untimed++;
            else {
                m0_cycles += (uint64_t)m0_last;
                if (m0_apb_load_extra && cur_rec.reads[RG_APB] && (m0_code(hw1, hw2, wide) >> 8) == 2) {
                    quiet_end = m0_cycles;
                    quiet_from = m0_cycles - (uint64_t)(m0_last - 2);
                }
            }
        }
        svc_exception = false;
        exc_extra = 0;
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

    // One byte of ROM, flash or SRAM, through the bus (Bus::get / Bus::set).
    uint8_t mem_get(uint32_t a) const { return bus->get(a); }
    void mem_set(uint32_t a, uint8_t v) { bus->set(a, v); }

    // The peripherals, through the bus's callbacks (0 / dropped with none).
    // The System Control Space (SysTick, NVIC, SCB) is this core's own, in C++.
    uint32_t periph_read(uint32_t addr, int n) {
        // An instruction fetch goes to the callback, which stops it: the
        // peripheral, device and system regions are execute-never on the chip.
        if (is_scs(addr) && !fetching) {
            uint32_t v;
            if (scs_read(addr & ~3u, v)) return (v >> (8 * (addr & 3))) & (n == 4 ? 0xFFFFFFFFu : (1u << (8 * n)) - 1);
        }
        bus->active_core = core_id;
        return bus->peripheral_read ? bus->peripheral_read(addr, n) : 0;
    }
    void periph_write(uint32_t addr, uint32_t val, int n) {
        if (is_scs(addr)) {
            uint32_t a = addr & ~3u, old = 0;
            if (n == 4 ? scs_known(a) : scs_peek(a, old)) {
                if (n != 4) {          // a byte or halfword store: merge it into the word
                    uint32_t sh = 8 * (addr & 3), m = ((n == 2 ? 0xFFFFu : 0xFFu) << sh);
                    val = (old & ~m) | ((val << sh) & m);
                }
                scs_write(a, val);
                return;
            }
        }
        bus->active_core = core_id;
        uint32_t lines = bus->irq_lines_c[core_id];
        if (bus->peripheral_write) bus->peripheral_write(addr, val, n);
        if (bus->irq_lines_c[core_id] != lines && count_data) {   // the store raised (or dropped) an IRQ line
            hold_req = std::max(hold_req, STORE_PEND_DELAY);
            exc_dirty = true;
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
        if (is_peripheral(addr)) return (uint8_t)periph_read(addr, 1);
        return mem_get(addr);
    }

    uint16_t read16(uint32_t addr) {
        check_align(addr, 2, false);
        note_access(addr, false);
        if (is_peripheral(addr)) return (uint16_t)periph_read(addr, 2);
        return (uint16_t)ram_get(addr, 2);
    }

    uint32_t read32(uint32_t addr) {
        check_align(addr, 4, false);
        note_access(addr, false);
        if (is_peripheral(addr)) return periph_read(addr, 4);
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
        if (is_peripheral(addr)) { periph_write(addr, val & 0xFF, 1); return; }
        mem_set(addr, (uint8_t)(val & 0xFF));
    }

    void write16(uint32_t addr, uint32_t val) {
        if (log_write(addr, 2, val & 0xFFFF)) return;
        if (is_peripheral(addr)) { periph_write(addr, val & 0xFFFF, 2); return; }
        ram_put(addr, 2, val & 0xFFFF);
    }

    void write32(uint32_t addr, uint32_t val) {
        if (log_write(addr, 4, val)) return;
        if (is_peripheral(addr)) { periph_write(addr, val, 4); return; }
        ram_put(addr, 4, val);
    }

    // BXWritePC: a BX, BLX or POP {PC} target must have bit 0 set (Thumb).
    // Bit 0 clear asks for ARM state, which the Cortex-M0+ does not have.
    // Measured on the RP2040 (Level 5, B4): the branch completes (PC = the
    // target, LR set for BLX) and the HardFault (INVSTATE) is taken at the
    // target, so picosim stops there, naming the branch that went there.
    // can_return: a BX or POP, which in Handler mode returns from the
    // exception when the value is an EXC_RETURN (0xFxxxxxxx).
    // `popped`: the target came off the stack (POP {..., PC}).  A return
    // address saved by push {..., lr} always has bit 0 set (BL and BLX set
    // it), so an even value there almost always means the pop took back a
    // different word than the push saved: push and pop don't match.
    void bx_write_pc(uint32_t target, const std::string& how, bool can_return = false, bool popped = false) {
        if (can_return && IPSR && (target >> 28) == 0xFu) { start_exc_return(target); return; }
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
        if (halted || parked) return;
        if (in_insn) {   // finish a partially clocked instruction
            while (in_insn && !halted) step_cycle();
            return;
        }
        if (sleeping && !sleep_until_wake()) return;
        if (exc_check_needed()) {
            int n = exc_service();
            if (n) { take_exception(n); return; }
        }
        if (abandon_near()) { if (int n = abandon_check()) { take_exception(n); return; } }
        insn_t0 = m0_cycles; macc = 0;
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
            try { exec32(_insn_addr, word); } catch (...) { on_fault(); throw; }
            count_data = false;
            finish_rec(hw1, hw2, true);
        } else {
            cycles += insn_cycle_count(hw1, 0);
            count_data = true;
            try {
                exec16(_insn_addr, hw1);
                if (exc_return_pending) run_return_inline();
            }
            catch (...) { on_fault(); throw; }
            count_data = false;
            finish_rec(hw1, 0, false);
        }
    }

    // S9 (2026-12-03): a fault in step() ends where the cycle-by-cycle machine
    // ends.  step() charged the whole instruction's datapath cycles up front
    // (PUSH/POP now change SP only after every access worked); so put the count back and
    // run the instruction again with step_cycle(), which stops at the cycle
    // the fault happens in and raises the same fault (it does not return).
    // Loads before the faulting access run twice: only an I/O read with a
    // side effect inside a faulting LDM would show it.
    // The fault path, out of step()'s way (it keeps the hot loop small): a
    // fault (the core's, picosim's own stop, or a peripheral's Python error)
    // is replayed by refault(); anything else (SystemExit, Ctrl+C, a fault
    // inside an exception return) just leaves the instruction undone.
    // The instruction's datapath cycles come from IR/IR2 (set before it ran),
    // not a step() local: keeping one live across exec cost ~4 % run speed.
    __attribute__((noinline, cold)) void on_fault() {
        const uint32_t cc = is_32bit_thumb(IR) ? insn_cycle_count(IR, IR2) : insn_cycle_count(IR, 0);
        bool replay = !exc_return_pending;
        try { throw; }
        catch (HardwareFault&) {}
        catch (TeachingStop&) {}
        catch (py::error_already_set& e) { replay = replay && replayable(e); }
        catch (...) { replay = false; }
        count_data = false;
        exc_return_pending = false;
        regs[15] = _insn_addr;
        if (replay) refault(cc);                 // throws the replayed fault
    }

    [[noreturn]] void refault(uint32_t cc) {
        count_data = false;
        exc_return_pending = false;
        regs[15] = _insn_addr;
        cycles -= cc;
        steps--;                                 // step_cycle() counts it again at its fetch
        in_insn = false;
        for (int guard = 0; guard < 64; ++guard) step_cycle();
        throw HardwareFault("internal: the cycle-by-cycle replay of a faulting instruction did not fault");
    }
    // A Python error from a peripheral (picosim's SimulatorError: an address it
    // does not simulate) is a fault; SystemExit (the program's exit) and
    // KeyboardInterrupt (Ctrl+C) are not, and must not run twice.
    static bool replayable(py::error_already_set& e) {
        py::gil_scoped_acquire gil;             // run() releases the GIL around step()
        return !e.matches(PyExc_SystemExit) && !e.matches(PyExc_KeyboardInterrupt);
    }

    void check_halt() {
        if (regs[15] == 0xFFFFFFFEu) halted = true;
    }

    // ── run loop (releases GIL) ───────────────────────────────────────────────

    uint64_t run(int64_t max_steps = -1) {
        uint64_t count = 0;
        py::gil_scoped_release release;
        while (!halted && !parked) {
            step();
            check_halt();
            count++;
            if (sleeping && !sleep_until_wake()) break;   // asleep, and nothing in picosim will wake it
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
        while (!halted && !parked && (int64_t)count < max_steps) {
            const uint32_t pc = regs[15];
            if (count && std::binary_search(stops.begin(), stops.end(), pc)) break;
            if (mem_kind(pc) != MK_IO && mem_kind(pc + 1) != MK_IO &&
                (mem_get(pc) | (uint16_t)mem_get(pc + 1) << 8) == 0xDF03) break;
            step();
            check_halt();
            count++;
            if (sleeping && !sleep_until_wake()) break;   // asleep, and nothing in picosim will wake it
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
                bx_write_pc(target, std::string(dn ? "BLX " : "BX ") + REGN[rm] + " (= " + hexs(target) + ")", !dn);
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
            // push highest register first; SP changes only once every store
            // worked (a faulting PUSH leaves SP as it was, as step_cycle(): S9)
            uint32_t sp = regs[13];
            if (lr_bit) { sp -= 4; multi_access(); write32(sp, regs[14]); }
            for (int i = 7; i >= 0; --i) {
                if (rlist & (1 << i)) { sp -= 4; multi_access(); write32(sp, regs[i]); }
            }
            regs[13] = sp;
            return;
        }

        // ── POP ───────────────────────────────────────────────────────────
        if (top8 == 0b10111101) {  // POP {rlist, PC}
            int pc_bit = (hw >> 8) & 1;
            int rlist  =  hw       & 0xFF;
            uint32_t sp = regs[13];              // SP changes only once every load worked (S9)
            for (int i = 0; i < 8; ++i) {
                if (rlist & (1 << i)) { multi_access(); reg_write(i, read32(sp)); sp += 4; }
            }
            if (pc_bit) {
                multi_access();
                uint32_t target = read32(sp);
                regs[13] = sp;
                bx_write_pc(target, "POP {PC}", true, true);
                regs[13] += 4;
            } else {
                regs[13] = sp;
            }
            return;
        }
        if (top8 == 0b10111100) {  // POP {rlist} (no PC)
            int rlist = hw & 0xFF;
            if (!rlist) {              // POP {}: UNPREDICTABLE; the RP2040 loads PC from [SP], SP unchanged (B1)
                bx_write_pc(read32(regs[13]), "POP {} (an empty register list, UNPREDICTABLE)");
                return;
            }
            uint32_t sp = regs[13];              // SP changes only once every load worked (S9)
            for (int i = 0; i < 8; ++i) {
                if (rlist & (1 << i)) { multi_access(); reg_write(i, read32(sp)); sp += 4; }
            }
            regs[13] = sp;
            return;
        }

        // ── BKPT ──────────────────────────────────────────────────────────
        if (top8 == 0b10111110) {
            halted = true;
            return;
        }

        // ── Hints: NOP, YIELD, WFE, WFI, SEV ───────────────────────────────
        // WFI sleeps until an exception is pending; WFE until an event (or
        // one), unless the event register is set; SEV sets it.  The other
        // hints do nothing.  BFxy with y != 0 is IT, which ARMv6-M does not have.
        if (top8 == 0b10111111 && !(hw & 0xF)) {
            int op = (hw >> 4) & 0xF;
            if (op == 2) do_wait(true);
            else if (op == 3) do_wait(false);
            else if (op == 4) { event_reg = true; sev_seen = ++bus->sev_count; }   // SEV: every core
            return;
        }

        // ── CPSIE i / CPSID i: PRIMASK ─────────────────────────────────────
        // The RP2040 ignores bits 3:0 (should be 0010): 0xB660-0xB67F all act (B1).
        // Clearing it lets a pending exception in one cycle later (measured).
        if ((hw & 0xFFE0) == 0xB660) { set_primask((hw >> 4) & 1); return; }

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
                if (rlist & (1 << i)) { multi_access(); write32(addr2, regs[i]); addr2 += 4; }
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
                if (rlist & (1 << i)) { multi_access(); reg_write(i, read32(addr2)); addr2 += 4; }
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
                    if (rlist & (1 << i)) { multi_access(); write32(addr2, regs[i]); addr2 += 4; }
                }
                if (w) regs[rn] = addr2;
            } else {    // LDM
                for (int i = 0; i < 16; ++i) {
                    if (rlist & (1 << i)) { multi_access(); reg_write(i, read32(addr2)); addr2 += 4; }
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

    // MRS: the xPSR group gives the flags unless bit 2 of SYSm is set, and
    // IPSR when bit 0 is (the EPSR T bit reads as 0).  MSP and PSP are the
    // two stack pointers whichever is in use; CONTROL.SPSEL reads 0 in
    // Handler mode.
    uint32_t sysreg_read(int sysm) const {
        if (sysm & 0xE0) return 0;
        if (((sysm >> 3) & 3) == 0)
            return ((sysm & 4) ? 0u : ((uint32_t)N << 31 | (uint32_t)Z << 30 | (uint32_t)C << 29 | (uint32_t)V << 28)) |
                   ((sysm & 1) ? IPSR : 0u);
        sysm = sysm_alias(sysm);
        if (sysm == 8) return get_msp();
        if (sysm == 9) return get_psp();
        if (sysm == 16) return PRIMASK & 1;
        if (sysm == 20) return CONTROL & 3;
        return 0;
    }

    // MSR: CONTROL.SPSEL can only change in Thread mode (Handler mode
    // ignores it); lowering PRIMASK lets a pending exception in a cycle later.
    void sysreg_write(int sysm, uint32_t v) {
        sysm = sysm_alias(sysm);
        if (sysm < 0) return;
        if (sysm < 8) {
            if (!(sysm & 4)) { N = v >> 31 & 1; Z = v >> 30 & 1; C = v >> 29 & 1; V = v >> 28 & 1; }
        } else if (sysm == 8) set_msp(v);
        else if (sysm == 9) set_psp(v);
        else if (sysm == 16) set_primask(v & 1);
        else if (sysm == 20) {
            if (IPSR) CONTROL = (CONTROL & 2) | (v & 1);
            else set_control(v & 3);
        }
    }

    void set_primask(uint32_t v) {
        if ((PRIMASK & 1) && !(v & 1) && count_data) hold_req = std::max(hold_req, CPSIE_DELAY);
        PRIMASK = v & 1;
        exc_dirty = true;
    }

    // ═════════════════════════════════════════════════════════════════════════
    //  Cycle-level execution (the multi-cycle teaching machine)
    //
    //  Every instruction is a sequence of clocked FSM states.  All instructions
    //  share FETCH_ADDR → FETCH_MEMORY → FETCH_IR (plus FETCH2_* for 32-bit
    //  encodings), then DECODE appends the instruction-specific states.  The
    //  sequences are picosim's teaching datapath; see docs/cycles.md.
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
    // R3 (2026-12-11): step() and run() take an exception's entry and return
    // through the same states as Step cycle, with `quiet` set: the states skip
    // their descriptions and signal lists and step_cycle() skips its change
    // records, which nothing reads there (they cost ~15 us an interrupt).
    bool     quiet = false;
    struct Quiet {
        bool& q; bool was;
        explicit Quiet(bool& f) : q(f), was(f) { q = true; }
        ~Quiet() { q = was; }
    };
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

    // op is the ALUK value.  The datapath's ALUK names the ALU function, not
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
            bool host = _insn_addr >= svc_host_lo && _insn_addr <= svc_host_hi;
            ci.desc = "Decode: SVC #" + std::to_string(num) + (host ? " -> picosim's OS call" : " -> SVCall exception");
            add("SVC_CALL", "EXECUTE", [this, num, host](CycleInfo& c) {
                c.signals = {"EXCEPTION"};
                if (host)
                    c.desc = "picosim's OS service #" + std::to_string(num) + " (putchar, getchar), done by the "
                             "simulator at once. On a Pico these calls do not use SVC, so no exception is taken here.";
                else
                    c.desc = "SVCall (exception 11) becomes pending: it is taken right after this instruction "
                             "(exception entry: stack the registers, read the vector at VTOR + 0x2C)";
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
            ci.desc = std::string("Decode: ") + (PRIMASK ? "CPSID i: PRIMASK <- 1 (interrupts off: only NMI and HardFault can be taken)" :
                      "CPSIE i: PRIMASK <- 0 (interrupts on: a pending one is taken a cycle after this)") +
                      ((IR & 0xFFEF) == 0xB662 ? "" :
                       " (an UNPREDICTABLE encoding: bits 3:0 should be 0010; the Pico ignores them)");
        } else {
            static const char* hn[] = {"NOP", "YIELD", "WFE", "WFI", "SEV"};
            int op = (IR >> 4) & 0xF;
            bool had_event = event_reg;
            exec16(_insn_addr, (uint16_t)IR);
            ci.desc = std::string("Decode: ") + (op < 5 ? hn[op] : "hint") + "; " +
                      (op == 3 ? "the core sleeps until an exception is pending (taken or, with PRIMASK set, not)" :
                       op == 2 ? (had_event ? std::string("the event register was set: it is cleared and the core goes on")
                                            : std::string("the core sleeps until an event or a pending exception")) :
                       op == 4 ? "the event register is set (a later WFE goes straight on)" : "nothing to do");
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
                // name only the flags this operation writes (LD.CC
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
        // as the datapath's DECODE: DR for a load, SR1 for the base register (SR2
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
                // BranchTaken=0 selects the sequential PC and LD.PC still loads it.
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
            bx_write_pc(TMP, std::string(link ? "BLX " : "BX ") + REGN[rm] + " (= " + hexs(TMP) + ")", !link);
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
                    multi_access();
                    MDR = read32(MAR);
                    c.signals = {"MEM.EN", "R/W=READ", "LD.MDR"};
                    c.desc = "MDR <- M[" + hex32(MAR) + "] = " + hex32(MDR);
                });
                if (i == 15) {
                    bool can_ret = p.kind == K_POP && !empty;
                    add("EXECUTE_PC", "EXECUTE", [this, pc_how, can_ret, empty](CycleInfo& c) {
                        bx_write_pc(MDR, pc_how, can_ret, !empty);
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
                    multi_access();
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
        if (parked) { ci.state = "PARKED"; ci.phase = "PARKED"; ci.desc = "Core is asleep until launched"; return ci; }
        if (!in_insn) {
            if (sleeping && !sleep_until_wake()) {
                ci.state = "SLEEP"; ci.phase = "SLEEP";
                ci.desc = "Asleep in " + sleep_why + ": nothing in the program will wake the core (an interrupt "
                          "from outside could: a pin, a key)";
                return ci;
            }
            if (exc_check_needed()) {
                int n = exc_service();
                if (n) begin_exception(n);
            }
            if (!in_insn) {
                if (abandon_near()) { if (int n = abandon_check()) begin_exception(n); }
            }
            if (!in_insn) { insn_t0 = m0_cycles; macc = 0; invstate_stop(); begin_fetch(); }
        }

        uint32_t r0[16]; int f0[4]; uint32_t d0[6];
        if (!quiet) {
            std::memcpy(r0, regs, sizeof r0);
            f0[0] = N; f0[1] = Z; f0[2] = C; f0[3] = V;
            d0[0] = MAR; d0[1] = MDR; d0[2] = IR; d0[3] = IR2; d0[4] = ALU_A; d0[5] = ALU_B;
        }
        std::vector<MemWrite> mlog;

        // instruction fetches are not data accesses
        {
            const std::string& phase = uops[upc].phase;
            count_data = phase != "FETCH" && phase != "EXCEPTION";   // FETCH_OPERANDS (phase FETCH OPERANDS) does count
            if (!quiet) { ci.state = uops[upc].state; ci.phase = phase; }
        }
        auto fn = uops[upc].fn;   // copy: DECODE may grow uops
        ci.index = (int)upc; ci.exc = exc_seq;
        mem_log = quiet ? nullptr : &mlog;
        try {
            fn(ci);
            if (add_after_return_check) add_after_check();
        } catch (...) {
            // a fault: the PC points back at the instruction that caused it
            // (as the address a real HardFault reports)
            mem_log = nullptr; count_data = false; fetching = false; in_insn = false; uops.clear();
            regs[15] = _insn_addr;
            exc_seq = 0; add_after_return_check = false;
            throw;
        }
        count_data = false;
        mem_log = nullptr;
        ci.insn_addr = _insn_addr;
        upc++; cycles++;
        ci.total = insn_total;

        static const char* FN[4] = {"N", "Z", "C", "V"};
        static const char* DN[6] = {"MAR", "MDR", "IR", "IR2", "ALU_A", "ALU_B"};
        if (!quiet) {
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
        }

        if (upc >= uops.size()) {
            in_insn = false;
            ci.last = true;
            if (exc_seq) finish_exception();
            else {
                bool wide = is_32bit_thumb((uint16_t)IR);
                finish_rec((uint16_t)IR, (uint16_t)IR2, wide);
            }
            check_halt();
        }
        return ci;
    }

    // Name of the state the next step_cycle() will execute.
    std::string next_state() {
        if (halted) return "HALTED";
        if (parked) return "PARKED";
        if (!in_insn) {
            if (sleeping) return "SLEEP";
            if (exc_check_needed() && exc_service()) { exc_dirty = true; return "EXCEPTION_CHECK"; }
            return "FETCH_ADDR";
        }
        return uops[upc].state;
    }

    // ── SVC ──────────────────────────────────────────────────────────────────
    // An SVC in picosim's OS (putchar, getchar: svc_host_lo..hi) calls the
    // host directly: on a Pico these calls do not use SVC at all.  Anywhere
    // else it is the SVCall exception (11), taken at the end of the SVC, or
    // a HardFault when the execution priority is too high for SVCall
    // (measured: SVC with PRIMASK set escalates).

    void exec_svc(int num) {
        if (_insn_addr >= svc_host_lo && _insn_addr <= svc_host_hi) {
            if (svc_handler) {
                py::gil_scoped_acquire acquire;
                svc_handler(num);
            }
            return;
        }
        int ep = exec_priority();
        if (exc_priority(EXC_SVCALL) >= ep)
            throw HardwareFault(
                "SVC #" + std::to_string(num) + " at " + hexs(_insn_addr) + " while " +
                ((PRIMASK & 1) ? std::string("PRIMASK is set (interrupts off)")
                               : "a handler of priority " + std::to_string(ep) + " runs (" + exc_label((int)IPSR) + ")") +
                ": SVCall (priority " + std::to_string(exc_priority(EXC_SVCALL)) + ") cannot be taken, so the "
                "Pico escalates it to a HardFault (measured on a Pico). Make the SVC where the execution "
                "priority is lower (CPSIE i first), or give SVCall a higher priority in SHPR2.");
        pend(EXC_SVCALL, m0_cycles);
        svc_exception = true;
    }

    // ═════════════════════════════════════════════════════════════════════════
    //  Exceptions: NVIC, SCB, SysTick, entry and return (Stage 4)
    //
    //  At each instruction boundary the core checks for an exception to take
    //  (exc_service): pending, enabled, takeable by now (pend_at, hold_until)
    //  and of a higher priority than the execution priority.  Entry and
    //  return are sequences of clocked states (as the datapath's other states), run by
    //  step_cycle(); step() runs the same states at once.  Entry is a step of
    //  its own (it is not an instruction); a return is part of the BX or POP
    //  that starts it.  RP2040 time (m0_cycles) uses the numbers measured on
    //  a Pico (EXC_ENTRY_CYCLES and the rest).
    // ═════════════════════════════════════════════════════════════════════════

    // Thread mode with CONTROL.SPSEL = 1 runs on PSP; everything else on MSP.
    bool psp_in_use() const { return IPSR == 0 && (CONTROL & 2); }
    uint32_t get_msp() const { return psp_in_use() ? sp_other : regs[13]; }
    uint32_t get_psp() const { return psp_in_use() ? regs[13] : sp_other; }
    void set_msp(uint32_t v) { v &= ~3u; if (psp_in_use()) sp_other = v; else regs[13] = v; }
    void set_psp(uint32_t v) { v &= ~3u; if (psp_in_use()) regs[13] = v; else sp_other = v; }
    // CONTROL as a debugger or MSR in Thread mode writes it: a change of
    // SPSEL makes the other stack pointer the one in use.
    void set_control(uint32_t v) {
        bool was = psp_in_use();
        CONTROL = v & 3;
        if (psp_in_use() != was) std::swap(regs[13], sp_other);
        exc_dirty = true;
    }
    uint32_t xpsr() const {
        return (uint32_t)N << 31 | (uint32_t)Z << 30 | (uint32_t)C << 29 | (uint32_t)V << 28 | (1u << 24) | IPSR;
    }

    // Priority: NMI -2, HardFault -1, the rest 0, 64, 128 or 192 (2 bits, measured).
    int exc_priority(int n) const {
        if (n == EXC_NMI) return -2;
        if (n == EXC_HARDFAULT) return -1;
        if (n == EXC_SVCALL) return (SHPR2 >> 24) & 0xC0;
        if (n == EXC_PENDSV) return (SHPR3 >> 16) & 0xC0;
        if (n == EXC_SYSTICK) return (SHPR3 >> 24) & 0xC0;
        if (n < EXC_IRQ0) return 256;
        int irq = n - EXC_IRQ0;
        return (NVIC_IPR[irq >> 2] >> (8 * (irq & 3))) & 0xC0;
    }
    // The priority an exception must beat: the active handlers' and PRIMASK's
    // (256: none, Thread mode with PRIMASK clear).
    int exec_priority(uint64_t without = 0) const {
        int p = 256;
        for (uint64_t a = exc_active & ~without; a; a &= a - 1) p = std::min(p, exc_priority(__builtin_ctzll(a)));
        if (PRIMASK & 1) p = std::min(p, 0);
        return p;
    }
    bool exc_enabled(int n) const {
        return n < EXC_IRQ0 || ((NVIC_ISER >> (n - EXC_IRQ0)) & 1);
    }
    void pend(int n, uint64_t at) {
        uint64_t b = 1ull << n;
        if (!(exc_pending & b) && (SCR & 0x10u)) event_reg = true;   // SEVONPEND: a wake-up event for WFE
        if (!(exc_pending & b) || at < pend_at[n]) pend_at[n] = at;
        exc_pending |= b;
        exc_dirty = true;
    }
    void unpend(int n) { exc_pending &= ~(1ull << n); exc_dirty = true; }

    // ── SysTick (lazy: its count is worked out from the time when read) ──────
    // CLKSOURCE 1 counts clk_sys (125 MHz), 0 the 1 us reference tick.
    uint64_t syst_ticks_at(uint64_t t) const { return (SYST_CSR & 4) ? t : t / CLK_PER_US; }
    uint64_t syst_time_of(uint64_t tick) const { return (SYST_CSR & 4) ? tick : tick * CLK_PER_US; }

    // Count down to time t: the counter reloads from RVR the tick after it
    // reaches 0 (period RVR + 1; RVR = 0 stops it at 0); reaching 0 sets
    // COUNTFLAG and, with TICKINT, pends SysTick (all measured, campaign G).
    void syst_update(uint64_t t) {
        if (!(SYST_CSR & 1)) return;
        uint64_t T = syst_ticks_at(t);
        if (T <= syst_tick) return;
        uint64_t n = T - syst_tick, t0 = syst_tick;
        int64_t first = -1;
        uint32_t c = syst_cvr;
        if (c > 0) {
            if (n < c) { syst_cvr = c - (uint32_t)n; syst_tick = T; return; }
            first = (int64_t)(t0 + c); n -= c; t0 += c;
        }
        if (SYST_RVR == 0) syst_cvr = 0;
        else {
            uint64_t per = (uint64_t)SYST_RVR + 1, full = n / per, rem = n % per;
            if (full && first < 0) first = (int64_t)(t0 + per);
            syst_cvr = rem == 0 ? 0 : (uint32_t)(per - rem);
        }
        syst_tick = T;
        if (first >= 0) {
            syst_countflag = true;
            if (SYST_CSR & 2) pend(EXC_SYSTICK, syst_time_of((uint64_t)first) + SYSTICK_PEND_DELAY);
        }
    }
    // When SysTick next pends (NEVER if it will not).
    uint64_t syst_next_pend() const {
        if ((SYST_CSR & 3) != 3) return NEVER;
        uint64_t k;
        if (syst_cvr > 0) k = syst_tick + syst_cvr;
        else if (SYST_RVR) k = syst_tick + SYST_RVR + 1;
        else return NEVER;
        return syst_time_of(k) + SYSTICK_PEND_DELAY;
    }

    // ── the boundary check ───────────────────────────────────────────────────
    inline bool exc_check_needed() const {
        // (Python bringing bus->next_event forward, a TIMER ALARMn write, calls
        // events_moved() on every core, which sets exc_dirty: one compare here.)
        return exc_dirty || m0_cycles >= next_check ||
               (bus->irq_lines_c[core_id] & ~(uint32_t)((exc_pending | exc_active) >> EXC_IRQ0));
    }

    // Brings SysTick, the peripherals' time events and the IRQ lines up to
    // now; returns the exception to take now (0: none) and sets next_check.
    int exc_service() {
        uint64_t t = m0_cycles;
        if (hold_req) { hold_until = std::max(hold_until, t + (uint64_t)hold_req); hold_req = 0; }
        if (bus->event_cb && t >= bus->next_event) {
            bus->active_core = core_id;
            bus->next_event = NEVER;
            bus->next_event = bus->event_cb(t);
        }
        syst_update(t);
        uint32_t mask_out = ~(uint32_t)((exc_pending | exc_active) >> EXC_IRQ0);
        uint32_t lines = bus->irq_lines_c[core_id] & mask_out;
        if (lines && bus->lines_cb) {                          // a new line: as seen at this core's time
            bus->active_core = core_id;
            bus->irq_lines_c[core_id] = bus->lines_cb(core_id);
            lines = bus->irq_lines_c[core_id] & mask_out;
        }
        uint64_t rise = t; uint32_t rise_mask = 0;
        if (lines && bus->irq_rise_cb && insn_t0 < t) {        // when they really rose (step 2c)
            bus->active_core = core_id;
            std::pair<uint64_t, uint32_t> r = bus->irq_rise_cb(insn_t0);
            if (r.first > insn_t0 && r.first <= t) { rise = r.first; rise_mask = r.second; }
        }
        for (; lines; lines &= lines - 1) {
            int b = __builtin_ctz(lines);
            pend(EXC_IRQ0 + b, (rise_mask >> b & 1) ? rise : t);
        }
        int best = 0, bestp = 1 << 10;
        uint64_t next = NEVER;
        for (uint64_t p = exc_pending; p; p &= p - 1) {
            int n = __builtin_ctzll(p);
            if (!exc_enabled(n)) continue;
            if (pend_at[n] > t) { next = std::min(next, pend_at[n]); continue; }
            if (t == quiet_end && std::max(pend_at[n], hold_until) > quiet_from) { next = std::min(next, t + 1); continue; }
            int pr = exc_priority(n);
            if (pr < bestp) { bestp = pr; best = n; }
        }
        int take = 0;
        if (best && bestp < exec_priority()) {
            if (t >= hold_until) take = best;
            else next = std::min(next, hold_until);
        }
        next = std::min(next, syst_next_pend());
        next = std::min(next, bus->next_event);
        next_check = next;
        exc_dirty = take != 0;
        return take;
    }

    // ── fixed-latency entry (interrupt-timing-plan step 2a) ─────────────────
    // On the chip an exception that becomes takeable part-way through LDM,
    // STM, PUSH or POP is taken on time: the instruction is abandoned and
    // runs again after the return (D4 exceptions.interrupted.*).  Measured
    // windows: loads (LDM, POP) up to and including their last cycle,
    // stores (STM, PUSH) before it.  Only exceptions the core itself knows
    // the time of (SysTick, NVIC/SCB pends) and only when no peripheral
    // event comes first, so a peripheral's time never runs backwards.
    // Returns how many cycles from the start an exception at that offset
    // abandons it (0: never).
    uint64_t abandon_miss = 0;
    // Step 2c: the cycle the current (last) instruction started, and how many
    // cycles shorter this entry is because the exception became takeable
    // while that instruction was finishing (the handler still starts 12
    // cycles after the takeable time: fixed-latency entry).
    uint64_t insn_t0 = 0;
    int macc = 0;                     // data accesses so far in this instruction (multi_access)
    // Stage 5 T5: cycles this core waited for a bus port the other core had
    // (arbiter.py).  bus_wait(n) makes the current instruction (or, between
    // instructions, the next one) n cycles later: its start, its later
    // accesses and its end all move.
    uint64_t bus_wait_cycles = 0;
    void bus_wait(uint64_t n) {
        if (!m0_ready || !n) return;
        m0_cycles += n;
        insn_t0 += n;
        bus_wait_cycles += n;
    }
    inline void multi_access() {
        if (macc++ && bus->interleave && !bus->hook_busy) interleave_at(insn_t0 + (uint64_t)macc);
    }
    __attribute__((noinline)) void interleave_at(uint64_t t) {
        if (!bus->access_hook) return;
        bus->hook_busy = true;
        try { bus->access_hook(core_id, t); } catch (...) { bus->hook_busy = false; throw; }
        bus->hook_busy = false;
    }
    int entry_shrink = 0;
    // D4 step 0 (hwfacts/exceptions_short_insns.json): the chip abandons a
    // BL (32-bit, 3 cycles) when an exception becomes takeable before its
    // last cycle, as it does an STM (stacked PC = the BL); 16-bit B, BEQ,
    // LDR and STR are always finished.
    static const int BL_WINDOW = 3;
    int abandon_window(uint16_t hw, uint16_t hw2) const {
        int n;
        if ((hw & 0xF000) == 0xC000) {                         // LDM / STM
            n = __builtin_popcount(hw & 0xFF);
            uint32_t base = regs[(hw >> 8) & 7];
            if (mem_kind(base) == MK_IO) return 0;            // not measured
            return (hw & 0x0800) ? 1 + n + 1 : 1 + n;          // LDM: <= last cycle; STM: < it
        }
        if ((hw & 0xFE00) == 0xB400) {                         // PUSH
            n = __builtin_popcount(hw & 0xFF) + ((hw >> 8) & 1);
            return 1 + n;
        }
        if ((hw & 0xF800) == 0xF000 && (hw2 & 0xD000) == 0xD000) return BL_WINDOW;   // BL (MSR, MRS, DMB..: not measured)
        if ((hw & 0xFE00) == 0xBC00) {                         // POP
            if (hw & 0x100) return 0;                          // POP {.., pc}: not measured
            n = __builtin_popcount(hw & 0xFF);
            return 1 + n + 1;
        }
        return 0;
    }
    // The first cycle after now at which a pending or coming exception the
    // core knows of becomes takeable (NEVER: none).
    uint64_t next_takeable_known() const {
        uint64_t best = NEVER;
        int ep = exec_priority();
        for (uint64_t p = exc_pending; p; p &= p - 1) {
            int n = __builtin_ctzll(p);
            if (!exc_enabled(n) || exc_priority(n) >= ep) continue;
            best = std::min(best, std::max(pend_at[n], hold_until));
        }
        if (exc_enabled(EXC_SYSTICK) && exc_priority(EXC_SYSTICK) < ep && !(exc_pending >> EXC_SYSTICK & 1))
            best = std::min(best, std::max(syst_next_pend(), hold_until));
        return best;
    }
    // Before an instruction starts: take an exception on time if it becomes
    // takeable inside an abandonable instruction.  Returns the exception (0: none).
    static const uint64_t ABANDON_MAX = 11;    // the longest window: POP {r0-r7} + 1, LDM 8 regs + 1
    // The per-instruction test, inline: nothing the core or a peripheral has
    // scheduled is near (next_check <= bus->next_event; a peripheral line rise
    // is always a bus event), so nothing can land inside this instruction.
    inline bool abandon_near() const { return next_check < m0_cycles + ABANDON_MAX; }
    __attribute__((noinline)) int abandon_check() {
        if (!m0_ready || hold_req) return 0;
        uint32_t pc = regs[15];
        if (mem_kind(pc) == MK_IO) return 0;
        int lim = abandon_window((uint16_t)(mem_get(pc) | mem_get(pc + 1) << 8),
                                 (uint16_t)(mem_get(pc + 2) | mem_get(pc + 3) << 8));
        if (!lim) return 0;
        uint64_t T = next_takeable_known();
        // a peripheral line rising inside the window (only asked when an IRQ is enabled)
        if (bus->irq_rise_cb && NVIC_ISER && T > m0_cycles + 1) {
            bus->active_core = core_id;
            std::pair<uint64_t, uint32_t> r = bus->irq_rise_cb(m0_cycles);
            if (r.first > m0_cycles && r.first < m0_cycles + (uint64_t)lim) {
                int ep = exec_priority();
                for (uint32_t m = r.second; m; m &= m - 1) {
                    int n = EXC_IRQ0 + __builtin_ctz(m);
                    if (exc_enabled(n) && exc_priority(n) < ep && !((exc_pending | exc_active) >> n & 1)) {
                        T = std::min(T, std::max(r.first, hold_until));
                        break;
                    }
                }
            }
        }
        if (T <= m0_cycles || T >= m0_cycles + (uint64_t)lim) return 0;
        uint64_t t0 = m0_cycles;
        m0_cycles = T;
        exc_dirty = true;
        int n = exc_service();            // brings the peripherals up to T, as at any boundary
        if (!n) { m0_cycles = t0; abandon_miss++; }   // the look-ahead was wrong (tests: never)
        return n;
    }

    // WFI/WFE wake on a pending, enabled exception that would preempt what
    // runs now if PRIMASK were clear (ARMv6-M ARM B1.5.19 / WFI): one of the
    // same or lower priority than an active handler does not wake it.
    bool wake_pending() const {
        int cur = 256;
        for (uint64_t a = exc_active; a; a &= a - 1) cur = std::min(cur, exc_priority(__builtin_ctzll(a)));
        for (uint64_t p = exc_pending; p; p &= p - 1) {
            int n = __builtin_ctzll(p);
            if (exc_enabled(n) && pend_at[n] <= m0_cycles && exc_priority(n) < cur) return true;
        }
        return false;
    }

    // WFI / WFE: sleep.  WFE with the event register set clears it and goes
    // on.  With nothing enabled that could ever wake the core (no SysTick
    // interrupt, no IRQ enabled in the NVIC, nothing pending) the core goes
    // straight on: the chip did so in Level 5's B1 cases, and on a Pico
    // running the SDK its own USB and timer interrupts wake it at once.
    // Only an enabled exception counts: a Pico boots with SIO_IRQ_PROC0
    // pending (core 1's ROM pushes a 0) but disabled, which wakes nothing.
    // A WFE also sleeps while the other core runs (its SEV wakes it).
    bool could_wake(bool wfe = false) const {
        if (((SYST_CSR & 3) == 3 && SYST_RVR) || NVIC_ISER) return true;
        for (uint64_t p = exc_pending; p; p &= p - 1)
            if (exc_enabled(__builtin_ctzll(p))) return true;
        return wfe && peer_running();
    }
    bool peer_running() const;
    // Another core's SEV since this core last looked sets its event register.
    void poll_sev() {
        if (bus->sev_count != sev_seen) { sev_seen = bus->sev_count; event_reg = true; }
    }
    void do_wait(bool wfe) {
        if (wfe) poll_sev();
        if (wfe && event_reg) { event_reg = false; return; }
        if (!could_wake(wfe)) return;
        sleeping = true;
        sleep_why = wfe ? "WFE" : "WFI";
        exc_dirty = true;
    }

    // Asleep: time moves on to the next thing that can wake the core
    // (SysTick, a peripheral's time event).  false: nothing in picosim will
    // (it waits for the outside: a pin, a key) and the core stays asleep.
    // Stage 5 T3: asleep, move time on to `limit` at most (the other core's
    // time): true if something woke the core by then (it is awake, its time
    // when it woke); false if it is still asleep (its time is `limit`).
    bool sleep_to(uint64_t limit) {
        if (!sleeping) return true;
        for (int guard = 0; guard < 1000000; ++guard) {
            exc_service();
            if (sleep_why == "WFE") poll_sev();
            if (wake_pending() || (sleep_why == "WFE" && event_reg)) {
                sleeping = false;
                exc_dirty = true;
                return true;
            }
            uint64_t nxt = std::min(next_check, limit);
            if (nxt <= m0_cycles) {
                if (m0_cycles >= limit) return false;
                nxt = m0_cycles + 1;
            }
            if (m0_ready) sleep_cycles += nxt - m0_cycles;
            m0_cycles = nxt;
            if (m0_cycles >= limit && next_check > limit) {
                exc_service();                                   // anything due exactly at `limit`
                if (sleep_why == "WFE") poll_sev();
                if (wake_pending() || (sleep_why == "WFE" && event_reg)) { sleeping = false; exc_dirty = true; return true; }
                return false;
            }
        }
        return false;
    }

    bool sleep_until_wake() {
        for (int guard = 0; guard < 1000000; ++guard) {
            exc_service();
            if (sleep_why == "WFE") poll_sev();
            if (wake_pending() || (sleep_why == "WFE" && event_reg)) {
                // Woken by an event, the event register stays set: the next WFE
                // goes straight on (measured, campaign I wfe_latch: one SEV gives
                // two passes through a WFE loop)
                sleeping = false;
                exc_dirty = true;
                return true;
            }
            uint64_t nxt = next_check;
            if (nxt == NEVER) return false;
            if (nxt <= m0_cycles) nxt = m0_cycles + 1;
            if (m0_ready) sleep_cycles += nxt - m0_cycles;
            m0_cycles = nxt;
        }
        return false;
    }

    // ── exception log (the views' rows for entries, returns, tail-chains) ────
    struct ExcRec { uint64_t seq, time; int n, kind; uint32_t ret, handler, frame, exc_return; };
    static const size_t EXC_LOG = 256;
    std::vector<ExcRec> exc_log = std::vector<ExcRec>(EXC_LOG);
    uint64_t exc_log_n = 0;
    void log_exc(int n, int kind, uint32_t ret, uint32_t handler, uint32_t frame, uint32_t er) {
        exc_log[exc_log_n % EXC_LOG] = {steps, m0_cycles, n, kind, ret, handler, frame, er};
        exc_log_n++;
    }

    // ── entry ────────────────────────────────────────────────────────────────
    // The frame (ARMv6-M B1.5.6): R0-R3, R12, LR, the return address and
    // xPSR, 8 words at SP - 32 rounded down to 8 bytes (xPSR bit 9 says a
    // word was skipped), on the stack in use; then Handler mode on MSP,
    // LR = EXC_RETURN, PC = the vector at VTOR + 4n.
    uint32_t ex_frame = 0, ex_ret = 0, ex_vec = 0, ex_return_code = 0;
    bool     ex_psp = false, ex_realign = false;
    int      ex_n = 0;
    uint32_t unstacked[8] = {0};
    int      tail_n = 0;
    int      exc_extra = 0;          // RP2040 cycles an exception return or tail-chain adds to its instruction
    bool     add_after_return_check = false;

    static const char* stack_name(int i) {
        static const char* nm[8] = {"R0", "R1", "R2", "R3", "R12", "LR", "PC", "xPSR"};
        return nm[i];
    }

    void begin_exception(int n) {
        {   // step 2c: takeable part-way through the instruction that just ended
            uint64_t T = std::max(pend_at[n], hold_until);
            entry_shrink = (m0_ready && T > insn_t0 && T < m0_cycles) ? (int)(m0_cycles - T) : 0;
        }
        uops.clear(); upc = 0; in_insn = true; exc_seq = n; insn_total = 21;
        ex_n = n;
        add("EXCEPTION_CHECK", "EXCEPTION", [this, n](CycleInfo& c) {
            _insn_addr = regs[15];
            steps++;
            ex_ret = regs[15];
            ex_psp = psp_in_use();
            uint32_t sp = regs[13];
            ex_frame = (sp - 32) & ~7u;
            ex_realign = ex_frame != sp - 32;
            if ((mem_kind(ex_frame) != MK_SRAM && mem_kind(ex_frame) != MK_SRAM_NS) || !in_one_memory(ex_frame, 32))
                throw HardwareFault(
                    "Exception entry (" + exc_label(n) + ") at " + hexs(ex_ret) + ": the 8-word stack frame "
                    "would go at " + hex32(ex_frame) + " (SP = " + hex32(sp) + " - 32), outside SRAM. The Pico "
                    "cannot save the registers there and locks up. Keep SP inside SRAM (0x20000000-0x20041FFF, or its 0x21000000 view).");
            int ep = exec_priority();
            uint32_t va = VTOR + 4u * (uint32_t)n;
            if (unhandled_vector && in_one_memory(va, 4) && ram_get(va, 4) == unhandled_vector)
                throw HardwareFault(
                    exc_label(n) + " (exception " + std::to_string(n) + ") was taken at " + hexs(ex_ret) +
                    ", but the program has no handler for it: define " + isr_name(n) + " (with .global and "
                    ".thumb_func before the label), as the Pico SDK names it. Without one the SDK's default "
                    "handler stops the Pico at a breakpoint.");
            unpend(n);
            ex_return_code = IPSR ? 0xFFFFFFF1u : ex_psp ? 0xFFFFFFFDu : 0xFFFFFFF9u;
            if (!quiet) c.signals = {"EXCEPTION", "INT.ACK"};
            if (!quiet) c.desc = exc_label(n) + " (exception " + std::to_string(n) + ", priority " +
                     std::to_string(exc_priority(n)) + ") is pending and enabled and beats the execution priority (" +
                     (ep > 255 ? std::string("none: Thread mode") : std::to_string(ep)) +
                     "): take it. The interrupted code goes on at " + hex32(ex_ret) + " afterwards.";
        });
        add("EXC_ENTRY_SP", "EXCEPTION", [this](CycleInfo& c) {
            uint32_t old = regs[13];
            regs[13] = ex_frame;
            MAR = ex_frame;
            if (!quiet) c.signals = {"ADDR1MUX=SP", "ADDR2MUX=-32", "ALIGN8", "GateADDR", "LD.MAR", "LD.SP"};
            c.has_bus = true; c.bus = ex_frame;
            if (!quiet) c.desc = std::string(ex_psp ? "PSP" : "MSP") + " <- (" + hex32(old) + " - 32) rounded down to 8 = " +
                     hex32(ex_frame) + "; MAR <- " + hex32(ex_frame) +
                     (ex_realign ? " (a word skipped to align: xPSR bit 9 records it)" : "");
        });
        for (int i = 0; i < 8; ++i) {
            add((std::string("STACK_") + stack_name(i)).c_str(), "EXCEPTION", [this, i](CycleInfo& c) {
                uint32_t v = i < 4 ? regs[i] : i == 4 ? regs[12] : i == 5 ? regs[14] : i == 6 ? ex_ret
                           : xpsr() | (ex_realign ? 0x200u : 0u);
                MDR = v;
                if (!quiet) c.signals = {i == 6 ? std::string("GatePC") : i == 7 ? std::string("GatePSR")
                                                                     : std::string("SR1=") + stack_name(i),
                             "LD.MDR"};
                c.has_bus = true; c.bus = v;
                if (!quiet) c.desc = "MDR <- " + std::string(stack_name(i)) + " = " + hex32(v) +
                         (i == 6 ? " (the return address)" : i == 7 ? " (flags, IPSR, Thumb bit)" : "");
            });
            add((std::string("STACK_") + stack_name(i) + "_WRITE").c_str(), "EXCEPTION", [this, i](CycleInfo& c) {
                ram_put(MAR, 4, MDR);
                if (mem_log) mem_log->push_back({MAR, 4, 0, false, MDR});
                if (!quiet) c.signals = {"MEM.EN", "R/W=WRITE", "MAR+4"};
                if (!quiet) c.desc = "M[" + hex32(MAR) + "] <- MDR = " + hex32(MDR) + " (stacked " + stack_name(i) + ")";
                MAR += 4;
            });
        }
        add_vector_states(n, false);
    }

    // VECTOR_ADDRESS, VECTOR_READ, LOAD_HANDLER_PC (entry and tail-chain).
    void add_vector_states(int n, bool tail) {
        add("VECTOR_ADDRESS", "EXCEPTION", [this, n](CycleInfo& c) {
            MAR = VTOR + 4u * (uint32_t)n;
            if (!quiet) c.signals = {"GateVEC", "LD.MAR"};
            c.has_bus = true; c.bus = MAR;
            if (!quiet) c.desc = "MAR <- VTOR + 4 x " + std::to_string(n) + " = " + hex32(VTOR) + " + " +
                     std::to_string(4 * n) + " = " + hex32(MAR) + " (" + exc_label(n) + "'s vector)";
        });
        add("VECTOR_READ", "EXCEPTION", [this](CycleInfo& c) {
            if (!in_one_memory(MAR, 4))
                throw HardwareFault("Exception entry (" + exc_label(ex_n) + "): the vector table entry at " + hex32(MAR) +
                                    " (VTOR = " + hex32(VTOR) + ") is outside ROM, flash and SRAM. The Pico would "
                                    "lock up. Point VTOR at a vector table.");
            MDR = ram_get(MAR, 4);
            ex_vec = MDR;
            if (!quiet) c.signals = {"MEM.EN", "R/W=READ", "LD.MDR"};
            if (!quiet) c.desc = "MDR <- M[" + hex32(MAR) + "] = " + hex32(MDR) + " (the handler's address)";
        });
        add("LOAD_HANDLER_PC", "EXCEPTION", [this, n, tail](CycleInfo& c) {
            if (!tail) {
                // Handler mode runs on MSP; the stack the frame went on keeps its new SP
                if (ex_psp) std::swap(regs[13], sp_other);
                CONTROL &= ~2u;
                regs[14] = ex_return_code;
            }
            IPSR = (uint32_t)n;
            exc_active |= 1ull << n;
            exc_dirty = true;
            sleeping = false;
            bx_write_pc(ex_vec, "The vector for " + exc_label(n), false);
            if (!(ex_vec & 1))
                invstate_msg = "The vector table entry for " + exc_label(n) + " (at " + hex32(VTOR + 4u * n) + ") is " +
                               hex32(ex_vec) + ", with bit 0 clear. The Pico takes a HardFault (INVSTATE) at the "
                               "handler. Put .thumb_func before the handler's label (or .type name, %function), "
                               "so that its address has bit 0 set.";
            if (!quiet) c.signals = {"GateMDR", "CLR THUMB BIT", "PCMUX=BUS", "LD.PC", "LD.LR", "LD.IPSR"};
            c.has_bus = true; c.bus = ex_vec; c.branch = 1;
            if (!quiet) c.desc = "PC <- " + hex32(ex_vec) + " & ~1 = " + hex32(regs[15]) + "; " +
                     (tail ? std::string("LR keeps EXC_RETURN ") + hex32(regs[14]) + " (tail-chained)"
                           : "LR <- EXC_RETURN " + hex32(regs[14])) +
                     "; IPSR <- " + std::to_string(n) + " (Handler mode, " + exc_label(n) + ")";
        });
    }

    // ── return ───────────────────────────────────────────────────────────────
    // A BX or POP that puts an EXC_RETURN value (0xFxxxxxxx) in the PC in
    // Handler mode returns from the exception (ARMv6-M B1.5.8): unstack the
    // frame, or tail-chain straight into the next pending exception.
    void add_return_states(uint32_t v) {
        add("EXC_RETURN_CHECK", "EXCEPTION", [this, v](CycleInfo& c) {
            int cur = (int)IPSR;
            bool to_thread = v == 0xFFFFFFF9u || v == 0xFFFFFFFDu;
            bool others = (exc_active & ~(1ull << cur)) != 0;
            if ((v != 0xFFFFFFF1u && !to_thread) || to_thread == others)
                throw HardwareFault(
                    "Exception return from " + exc_label(cur) + " at " + hexs(_insn_addr) + " with " + hex32(v) +
                    ": " + (v != 0xFFFFFFF1u && !to_thread
                            ? std::string("not an EXC_RETURN value the Cortex-M0+ has (0xFFFFFFF1, 0xFFFFFFF9 or 0xFFFFFFFD)")
                            : to_thread ? std::string("it returns to Thread mode while another handler is still active")
                                        : std::string("it returns to Handler mode but no other handler is active")) +
                    ". The Pico takes a HardFault. Return with bx lr, with LR as the exception left it.");
            // Tail-chain: something pending beats the priority we would return to
            int bx = m0_ready ? m0_insn_cycles((uint16_t)IR, (uint16_t)IR2, is_32bit_thumb((uint16_t)IR)) : 0;
            uint64_t t = m0_cycles + (uint64_t)std::max(0, bx);
            syst_update(t);
            int ep = exec_priority(1ull << cur), best = 0, bestp = 1 << 10;
            if (t >= hold_until)
                for (uint64_t p = exc_pending; p; p &= p - 1) {
                    int n = __builtin_ctzll(p);
                    if (!exc_enabled(n) || pend_at[n] > t) continue;
                    int pr = exc_priority(n);
                    if (pr < bestp) { bestp = pr; best = n; }
                }
            exc_active &= ~(1ull << cur);
            exc_dirty = true;
            ex_return_code = v;
            ex_psp = v == 0xFFFFFFFDu;
            ex_frame = ex_psp ? get_psp() : get_msp();
            MAR = ex_frame;
            if (!quiet) c.signals = {"EXC_RETURN", "LD.MAR"};
            c.has_bus = true; c.bus = v;
            if (best && bestp < ep) {
                ex_n = best;
                tail_n = best;
                unpend(best);
                exc_extra = TAIL_CHAIN_CYCLES - std::max(0, bx);
                exc_entries++;
                log_exc(best, 2, _insn_addr, 0, ex_frame, v);
                if (!quiet) c.desc = "PC got EXC_RETURN " + hex32(v) + " in Handler mode: return from " + exc_label(cur) +
                         ". " + exc_label(best) + " is pending and beats the priority the return would go back "
                         "to, so the processor tail-chains: the frame stays on the stack and the next handler starts.";
            } else {
                tail_n = 0;
                exc_extra = EXC_RETURN_CYCLES - std::max(0, bx);
                if (!quiet) c.desc = "PC got EXC_RETURN " + hex32(v) + " in Handler mode: return from " + exc_label(cur) + " to " +
                         (v == 0xFFFFFFF1u ? std::string("Handler mode (the handler it preempted)")
                                           : std::string("Thread mode on ") + (ex_psp ? "PSP" : "MSP")) +
                         ". MAR <- the frame at " + hex32(ex_frame);
            }
            add_after_return_check = true;
        });
    }

    void add_unstack_states() {
        for (int i = 0; i < 8; ++i) {
            add((std::string("UNSTACK_") + stack_name(i)).c_str(), "EXCEPTION", [this, i](CycleInfo& c) {
                if (mem_kind(MAR) != MK_SRAM && mem_kind(MAR) != MK_SRAM_NS)
                    throw HardwareFault("Exception return: the frame at " + hex32(ex_frame) + " is outside SRAM; "
                                        "the Pico would lock up.");
                MDR = ram_get(MAR, 4);
                if (!quiet) c.signals = {"MEM.EN", "R/W=READ", "LD.MDR"};
                if (!quiet) c.desc = "MDR <- M[" + hex32(MAR) + "] = " + hex32(MDR) + " (the stacked " + stack_name(i) + ")";
            });
            add((std::string("UNSTACK_") + stack_name(i) + "_LOAD").c_str(), "EXCEPTION", [this, i](CycleInfo& c) {
                unstacked[i] = MDR;
                if (i < 4) regs[i] = MDR;
                else if (i == 4) regs[12] = MDR;
                else if (i == 5) regs[14] = MDR;
                MAR += 4;
                if (!quiet) c.signals = {i < 6 ? std::string("DR=") + stack_name(i) : std::string("LD.TMP"), "GateMDR", "MAR+4"};
                c.has_bus = true; c.bus = MDR;
                if (!quiet) c.desc = std::string(i < 6 ? stack_name(i) : i == 6 ? "the return address" : "xPSR (kept for RESUME)") +
                         " <- MDR = " + hex32(MDR) + "; MAR <- MAR + 4";
            });
        }
        add("RESUME", "EXCEPTION", [this](CycleInfo& c) {
            const uint32_t* w = unstacked;
            uint32_t v = ex_return_code;
            uint32_t newsp = ex_frame + 32 + ((w[7] & 0x200) ? 4 : 0);
            uint32_t msp = get_msp(), psp = get_psp();
            if (v == 0xFFFFFFFDu) psp = newsp; else msp = newsp;
            IPSR = v == 0xFFFFFFF1u ? (w[7] & 0x3F) : 0;
            if (v == 0xFFFFFFFDu) CONTROL |= 2u; else if (!IPSR) CONTROL &= ~2u;
            if (psp_in_use()) { regs[13] = psp; sp_other = msp; } else { regs[13] = msp; sp_other = psp; }
            N = w[7] >> 31 & 1; Z = w[7] >> 30 & 1; C = w[7] >> 29 & 1; V = w[7] >> 28 & 1;
            regs[15] = w[6] & ~1u;
            invstate_pending = false;
            exc_dirty = true;
            log_exc((int)IPSR, 1, regs[15], 0, ex_frame, v);
            if (!quiet) c.signals = {"LD.PC", "LD.PSR", "LD.SP", "PCMUX=BUS"};
            c.has_bus = true; c.bus = regs[15]; c.branch = 1;
            if (!quiet) c.desc = "PC <- " + hex32(regs[15]) + ", flags <- xPSR " + hex32(w[7]) + ", " +
                     std::string(v == 0xFFFFFFFDu ? "PSP" : "MSP") + " <- " + hex32(newsp) +
                     (IPSR ? "; back in Handler mode (" + exc_label((int)IPSR) + ")" : std::string("; back in Thread mode"));
        });
    }

    // BX / POP of an EXC_RETURN value in Handler mode (from bx_write_pc).
    void start_exc_return(uint32_t v) {
        regs[15] = v & ~1u;
        if (in_insn) {             // step_cycle: the states follow in this instruction
            size_t before = uops.size();
            add_return_states(v);
            insn_total += (int)(uops.size() - before);
        } else {                   // step(): they run when the instruction has executed
            exc_return_value = v;
            exc_return_pending = true;
        }
    }

    // After EXC_RETURN_CHECK ran: the states for an unstack or a tail-chain.
    void add_after_check() {
        add_after_return_check = false;
        size_t before = uops.size();
        if (tail_n) {
            int n = tail_n;
            add("TAIL_CHAIN", "EXCEPTION", [this, n](CycleInfo& c) {
                if (!quiet) c.signals = {"EXCEPTION", "INT.ACK"};
                if (!quiet) c.desc = exc_label(n) + " (exception " + std::to_string(n) + ") is taken without unstacking: "
                         "the saved frame at " + hex32(ex_frame) + " serves both handlers.";
            });
            add_vector_states(n, true);
        } else {
            add_unstack_states();
        }
        if (in_insn) insn_total += (int)(uops.size() - before);
    }

    // step(): run the exception states of a return at once (its BX or POP
    // has just executed).
    void run_return_inline() {
        exc_return_pending = false;
        uops.clear(); upc = 0;
        add_return_states(exc_return_value);
        Quiet q(quiet);
        bool cd = count_data;
        count_data = false;
        try {
            while (upc < uops.size()) {
                CycleInfo ci;
                auto fn = uops[upc].fn;
                fn(ci);
                upc++; cycles++;
                if (add_after_return_check) add_after_check();
            }
        } catch (...) { count_data = cd; uops.clear(); upc = 0; throw; }
        count_data = cd;
        uops.clear(); upc = 0;
    }

    // step(): take exception n now (its states, run at once).
    void take_exception(int n) {
        Quiet q(quiet);
        begin_exception(n);
        while (in_insn && !halted) step_cycle();
    }

    // Entry finished (the last state of its sequence).
    void finish_exception() {
        exc_seq = 0;
        exc_entries++;
        if (m0_ready) m0_cycles += EXC_ENTRY_CYCLES - entry_shrink;
        entry_shrink = 0;
        log_exc(ex_n, 0, ex_ret, regs[15], ex_frame, regs[14]);
        last_exc = exc_label(ex_n);
    }

    // ── the System Control Space (word registers) ─────────────────────────────
    // The addresses picosim has: anything else in 0xE000E000-0xE000EFFF
    // goes to Python (a "not simulated" stop).
    static bool scs_known(uint32_t a) {
        if (a >= 0xE000E010u && a <= 0xE000E01Cu) return true;          // SysTick
        if (a == 0xE000E100u || a == 0xE000E180u || a == 0xE000E200u || a == 0xE000E280u) return true;
        if (a >= 0xE000E400u && a <= 0xE000E41Cu) return true;          // IPR0-7
        if (a >= 0xE000ED00u && a <= 0xE000ED24u && a != 0xE000ED18u) return true;   // CPUID .. SHCSR
        if (a >= 0xE000ED90u && a <= 0xE000EDA0u) return true;          // MPU
        return false;
    }
    bool scs_peek(uint32_t a, uint32_t& v) {   // for a sub-word store: the word as it is, no side effects
        if (!scs_known(a)) return false;
        bool cd = count_data; count_data = false;
        scs_read(a, v);
        count_data = cd;
        return true;
    }

    uint32_t icsr() const {
        int nxt = 0, np = 1 << 10;
        for (uint64_t p = exc_pending; p; p &= p - 1) {
            int n = __builtin_ctzll(p);
            if (!exc_enabled(n)) continue;
            int pr = exc_priority(n);
            if (pr < np) { np = pr; nxt = n; }
        }
        return IPSR | ((uint32_t)nxt << 12) | ((exc_pending >> EXC_IRQ0) ? 1u << 22 : 0u) |
               ((exc_pending >> EXC_SYSTICK & 1) ? 1u << 26 : 0u) | ((exc_pending >> EXC_PENDSV & 1) ? 1u << 28 : 0u) |
               ((exc_pending >> EXC_NMI & 1) ? 1u << 31 : 0u);
    }

    bool scs_read(uint32_t a, uint32_t& v) {
        uint64_t t = m0_cycles;
        switch (a) {
        case 0xE000E010u:
            syst_update(t);
            v = SYST_CSR | (syst_countflag ? 1u << 16 : 0u);
            if (count_data) syst_countflag = false;   // the core's read clears it (a debugger's does not: measured)
            return true;
        case 0xE000E014u: v = SYST_RVR; return true;
        case 0xE000E018u: syst_update(t); v = syst_cvr; return true;
        case 0xE000E01Cu: v = 0x0000270Fu; return true;   // SYST_CALIB (measured; the SVD says 0)
        case 0xE000E100u: case 0xE000E180u: v = NVIC_ISER; return true;
        case 0xE000E200u: case 0xE000E280u:
            v = (uint32_t)(exc_pending >> EXC_IRQ0) | (bus->irq_lines_c[core_id] & ~(uint32_t)(exc_active >> EXC_IRQ0));
            return true;
        case 0xE000ED00u: v = CPUID_VALUE; return true;
        case 0xE000ED04u: syst_update(t); v = icsr(); return true;
        case 0xE000ED08u: v = VTOR; return true;
        case 0xE000ED0Cu: v = 0xFA050000u; return true;
        case 0xE000ED10u: v = SCR; return true;
        case 0xE000ED14u: v = 0x00000208u; return true;    // CCR: STKALIGN, UNALIGN_TRP (measured)
        case 0xE000ED1Cu: v = SHPR2; return true;
        case 0xE000ED20u: v = SHPR3; return true;
        case 0xE000ED24u: v = (exc_pending >> EXC_SVCALL & 1) ? 1u << 15 : 0u; return true;
        case 0xE000ED90u: v = 0x00000800u; return true;    // MPU_TYPE: 8 regions
        case 0xE000ED94u: v = MPU_CTRL; return true;
        case 0xE000ED98u: v = MPU_RNR; return true;
        case 0xE000ED9Cu: v = MPU_RBAR[MPU_RNR & 7] | (MPU_RNR & 7); return true;
        case 0xE000EDA0u: v = MPU_RASR[MPU_RNR & 7]; return true;
        }
        if (a >= 0xE000E400u && a <= 0xE000E41Cu) { v = NVIC_IPR[(a - 0xE000E400u) >> 2]; return true; }
        return false;
    }

    void scs_write(uint32_t a, uint32_t v) {
        uint64_t t = m0_cycles;
        bool core = count_data;     // an instruction's store (not the debugger's)
        switch (a) {
        case 0xE000E010u:
            syst_update(t);
            SYST_CSR = v & 7;
            syst_tick = syst_ticks_at(t);
            exc_dirty = true;
            return;
        case 0xE000E014u: syst_update(t); SYST_RVR = v & 0xFFFFFFu; exc_dirty = true; return;
        case 0xE000E018u:
            // An instruction's store writes in its data phase, one cycle after
            // m0_cycles (the instruction's start).  Measured 2026-12-03: with it,
            // D4's interrupted LDM/STM/PUSH/POP tables match the chip on every
            // row (docs/internal/interrupt-timing-plan.md).
            if (core) t += 1;
            syst_update(t);
            syst_cvr = 0; syst_countflag = false; syst_tick = syst_ticks_at(t);
            exc_dirty = true;
            return;
        case 0xE000E01Cu: return;
        case 0xE000E100u: NVIC_ISER |= v; break;
        case 0xE000E180u: NVIC_ISER &= ~v; break;
        case 0xE000E200u:
            for (uint32_t m = v; m; m &= m - 1) pend(EXC_IRQ0 + __builtin_ctz(m), t);
            break;
        case 0xE000E280u:
            for (uint32_t m = v; m; m &= m - 1) unpend(EXC_IRQ0 + __builtin_ctz(m));
            break;
        case 0xE000ED00u: return;
        case 0xE000ED04u:
            if (v >> 31 & 1) pend(EXC_NMI, t);
            if (v >> 28 & 1) pend(EXC_PENDSV, t);
            else if (v >> 27 & 1) unpend(EXC_PENDSV);
            if (v >> 26 & 1) pend(EXC_SYSTICK, t);
            else if (v >> 25 & 1) unpend(EXC_SYSTICK);
            break;
        case 0xE000ED08u: VTOR = v & 0xFFFFFF00u; return;
        case 0xE000ED0Cu:
            if ((v >> 16) == 0x05FAu && (v & 4) && core)
                throw TeachingStop("The program asked for a system reset (AIRCR.SYSRESETREQ, the instruction at " +
                                   hexs(_insn_addr) + "). The Pico would restart from the boot ROM; picosim stops here.");
            return;
        case 0xE000ED10u:
            if ((v & 2u) && core)
                throw TeachingStop("Not simulated: the instruction at " + hexs(_insn_addr) + " sets SCR.SLEEPONEXIT "
                                   "(bit 1 of 0xE000ED10). On the Pico the core would go back to sleep after each "
                                   "handler returns to Thread mode; picosim does not simulate that. This stop is a "
                                   "limit of picosim, not a mistake in the program.");
            SCR = v & 0x16u; return;
        case 0xE000ED14u: return;
        case 0xE000ED1Cu: SHPR2 = v & 0xC0000000u; break;
        case 0xE000ED20u: SHPR3 = v & 0xC0C00000u; break;
        case 0xE000ED24u: return;
        case 0xE000ED90u: return;
        case 0xE000ED94u:
            if ((v & 1) && core)
                throw std::runtime_error("Not simulated: the instruction at " + hexs(_insn_addr) + " turns the MPU on "
                    "(MPU_CTRL). On the Pico the MPU would check every access from now on; picosim does not "
                    "simulate the MPU's protection, so it stops here. This stop is a limit of picosim.");
            MPU_CTRL = v & 7; return;
        case 0xE000ED98u: MPU_RNR = v & 0xF; return;
        case 0xE000ED9Cu:
            if (v & 0x10) MPU_RNR = v & 7;
            MPU_RBAR[MPU_RNR & 7] = v & 0xFFFFFF00u; return;
        case 0xE000EDA0u: MPU_RASR[MPU_RNR & 7] = v & 0xFFFFFF3Fu; return;
        default:
            if (a >= 0xE000E400u && a <= 0xE000E41Cu) { NVIC_IPR[(a - 0xE000E400u) >> 2] = v & 0xC0C0C0C0u; break; }
            return;
        }
        // NVIC and SCB stores that can make an exception takeable act a little later
        exc_dirty = true;
        if (core) hold_req = std::max(hold_req, STORE_PEND_DELAY);
    }

    // Copy every exception-related register from another core (explain.py's
    // forecasts run a scratch copy of the machine).
    void copy_exc_state(const CPUCore& o) {
        PRIMASK = o.PRIMASK; CONTROL = o.CONTROL; sp_other = o.sp_other; IPSR = o.IPSR;
        exc_pending = o.exc_pending; exc_active = o.exc_active;
        std::memcpy(pend_at, o.pend_at, sizeof pend_at);
        VTOR = o.VTOR; SHPR2 = o.SHPR2; SHPR3 = o.SHPR3; SCR = o.SCR; NVIC_ISER = o.NVIC_ISER;
        std::memcpy(NVIC_IPR, o.NVIC_IPR, sizeof NVIC_IPR);
        MPU_CTRL = o.MPU_CTRL; MPU_RNR = o.MPU_RNR;
        std::memcpy(MPU_RBAR, o.MPU_RBAR, sizeof MPU_RBAR); std::memcpy(MPU_RASR, o.MPU_RASR, sizeof MPU_RASR);
        SYST_CSR = o.SYST_CSR; SYST_RVR = o.SYST_RVR; syst_cvr = o.syst_cvr; syst_tick = o.syst_tick;
        syst_countflag = o.syst_countflag;
        hold_until = o.hold_until; hold_req = o.hold_req;
        quiet_from = o.quiet_from; quiet_end = o.quiet_end;
        svc_host_lo = o.svc_host_lo; svc_host_hi = o.svc_host_hi; unhandled_vector = o.unhandled_vector;
        sleeping = o.sleeping; sleep_why = o.sleep_why; event_reg = o.event_reg;
        sev_seen = bus->sev_count;          // this core's own bus: nothing new from it
        m0_cycles = o.m0_cycles;
        exc_dirty = true;
    }
};

inline bool CPUCore::peer_running() const {
    const CPUCore* o = bus->core_ptr[1 - core_id];
    return o && !o->parked && !o->halted;
}

// ── System ───────────────────────────────────────────────────────────────────
// The RP2040: two cores on one bus.  Core 1 starts parked, as it sleeps in
// the boot ROM after reset.  (Running both on one clock is T3.)

struct System {
    std::shared_ptr<Bus> bus;
    std::shared_ptr<CPUCore> cores[2];

    System() : bus(std::make_shared<Bus>()) {
        for (int i = 0; i < 2; ++i) cores[i] = std::make_shared<CPUCore>(bus, i);
        cores[1]->parked = true;
    }
};

// ═════════════════════════════════════════════════════════════════════════════
//  Two cores on one bus, in C++ (R3, 2026-12-11)
// ═════════════════════════════════════════════════════════════════════════════
// The two-core part of cpu.py's run_cores(), with _first, _arbitrate,
// _interleave and arbiter.py's Arbiter, rule for rule.  The Python versions
// stay: Step, Step cycle and catch_up use them, and tests/test_sched_native.py
// runs every two-core program both ways and compares them step for step.
// The arbiter's state lives in Python (cpu.arbiter) between runs: run_both()
// is handed it at the start (load_arbiter) and gives it back (store_arbiter).

static const int SP_NONE = -1, SP_ROM = 6, SP_APB = 7, SP_PORTS = 8;

static int sched_port_of(uint32_t a) {           // arbiter.port_of
    if (a >= 0x20000000u && a < 0x20040000u) return (int)((a >> 2) & 3);
    if (a >= 0x20040000u && a < 0x20041000u) return 4;
    if (a >= 0x20041000u && a < 0x20042000u) return 5;
    if (a >= 0x21000000u && a < 0x21040000u) return (int)((a - 0x21000000u) >> 16);
    if (a < 0x4000u) return SP_ROM;
    if (a >= 0x40000000u && a < 0x50000000u) return SP_APB;
    return SP_NONE;
}

struct Sched {
    struct Acc { int off; uint32_t addr; bool write; };
    struct Accs { int n = 0; Acc a[9]; };

    // arbiter.Arbiter's state
    bool     g_set[SP_PORTS] = {};
    uint64_t g_t[SP_PORTS] = {};
    int      g_core[SP_PORTS] = {};
    int64_t  last[SP_PORTS][2];
    uint64_t apb_free = 0;
    uint64_t waits[2] = {0, 0};
    struct LogRec { int core; uint64_t t, n; int port; };
    std::vector<LogRec> log;
    uint64_t apb_busy_load = 3, apb_busy_store = 4;
    std::function<uint32_t()> priority;          // BUS_PRIORITY (BusCtrl.value)

    // during run_both()
    CPUCore* cores[2] = {nullptr, nullptr};
    Accs     plan[2];
    int      plan_i[2] = {0, 0};
    bool     plan_on[2] = {false, false};
    std::exception_ptr held;
    int      held_core = 0;
    int      fault_core = 0;                      // the core a fault came from (the last run_both)
    std::function<bool()> key_waiting;

    Sched() { for (auto& p : last) p[0] = p[1] = -1; }

    // ── arbiter.Arbiter ─────────────────────────────────────────────────────
    int winner(int port, int a, int b) {
        uint32_t p = priority ? priority() : 0;
        bool pa = p & (a == 0 ? 1u : 16u), pb = p & (b == 0 ? 1u : 16u);
        if (pa != pb) return pa ? a : b;
        int64_t la = last[port][a], lb = last[port][b];
        if (la != lb) return la < lb ? a : b;
        return std::min(a, b);
    }
    uint64_t grant(int core, uint64_t t, uint32_t addr, bool write) {
        int port = sched_port_of(addr);
        if (port == SP_NONE) return t;
        uint64_t g = t;
        if (port == SP_APB) {
            g = std::max(t, apb_free);
            apb_free = g + (write ? apb_busy_store : apb_busy_load);
        } else if (g_set[port] && g_t[port] == g && g_core[port] != core) {
            g += 1;
        }
        g_set[port] = true; g_t[port] = g; g_core[port] = core;
        last[port][core] = (int64_t)g;
        if (g > t) {
            waits[core] += g - t;
            log.push_back({core, t, g - t, port});
            if (log.size() > 256) log.erase(log.begin(), log.begin() + 128);
        }
        return g;
    }

    // ── cpu.py's helpers ───────────────────────────────────────────────────
    static bool peek16(CPUCore& c, uint16_t& hw) {   // c.read16(c.pc), as Python calls it
        try { hw = c.read16(c.regs[15]); return true; } catch (...) { return false; }
    }
    static int data_phase(uint16_t hw) {
        int top = hw >> 12;
        if (top == 0x5 || top == 0x6 || top == 0x7 || top == 0x8 || top == 0x9 || top == 0xC ||
            (hw & 0xF800) == 0x4800) return 1;
        return (hw & 0xF600) == 0xB400 ? 1 : 0;
    }
    static uint64_t order_key(CPUCore& c) {
        uint64_t t = c.m0_cycles;
        if (c.sleeping || c.in_insn) return t;
        uint16_t hw;
        if (!peek16(c, hw)) return t;
        return t + (uint64_t)data_phase(hw);
    }
    static Accs accesses(CPUCore& c) {             // arbiter.accesses
        Accs r;
        uint32_t pc = c.regs[15];
        uint16_t hw;
        if (!peek16(c, hw)) return r;
        const uint32_t* R = c.regs;
        auto one = [&](uint32_t addr, bool w) { r.n = 1; r.a[0] = {1, addr, w}; };
        if ((hw & 0xF800) == 0x4800) { one(((pc + 4) & ~3u) + (hw & 0xFFu) * 4, false); return r; }
        int top4 = hw >> 12;
        if (top4 == 0x5) { one(R[(hw >> 3) & 7] + R[(hw >> 6) & 7], ((hw >> 9) & 7) < 3); return r; }
        if (top4 == 0x6 || top4 == 0x7 || top4 == 0x8) {
            uint32_t size = top4 == 0x6 ? 4 : top4 == 0x7 ? 1 : 2;
            one(R[(hw >> 3) & 7] + ((hw >> 6) & 0x1Fu) * size, !(hw & 0x0800));
            return r;
        }
        if (top4 == 0x9) { one(R[13] + (hw & 0xFFu) * 4, !(hw & 0x0800)); return r; }
        auto many = [&](uint32_t base, int n, bool w) {
            r.n = n;
            for (int i = 0; i < n; ++i) r.a[i] = {1 + i, base + 4u * (uint32_t)i, w};
        };
        if (top4 == 0xC) { many(R[(hw >> 8) & 7], __builtin_popcount(hw & 0xFFu), !(hw & 0x0800)); return r; }
        if ((hw & 0xFE00) == 0xB400) {
            int n = __builtin_popcount(hw & 0x1FFu);
            many(R[13] - 4u * (uint32_t)n, n, true);
            return r;
        }
        if ((hw & 0xFE00) == 0xBC00) { many(R[13], __builtin_popcount(hw & 0x1FFu), false); return r; }
        return r;
    }
    static bool first_access(CPUCore& c, Acc& out) {
        if (c.sleeping || c.in_insn || c.halted) return false;
        Accs a = accesses(c);
        if (!a.n) return false;
        out = a.a[0];
        return true;
    }
    bool wins_tie(CPUCore& y, int other_id, const Acc* other) {
        Acc ya;
        if (first_access(y, ya) && other) {
            int p = sched_port_of(ya.addr);
            if (p != SP_NONE && p == sched_port_of(other->addr))
                return winner(p, y.core_id, other_id) == y.core_id;
        }
        return y.core_id == 0 && other_id != 0;
    }
    CPUCore* first(CPUCore& c0, CPUCore& c1) {
        uint64_t k0 = order_key(c0), k1 = order_key(c1);
        if (k0 != k1) return k0 < k1 ? &c0 : &c1;
        Acc a0;
        bool has = first_access(c0, a0);
        if (wins_tie(c1, 0, has ? &a0 : nullptr)) return &c1;
        return &c0;
    }
    void arbitrate(CPUCore& c) {
        int id = c.core_id;
        if (!c.bus->interleave || c.in_insn || c.sleeping || c.halted) { plan_on[id] = false; return; }
        plan[id] = accesses(c);
        plan_i[id] = 0;
        plan_on[id] = plan[id].n > 0;
        if (plan[id].n) {
            const Acc& a = plan[id].a[0];
            uint64_t t = c.m0_cycles + (uint64_t)a.off;
            uint64_t g = grant(id, t, a.addr, a.write);
            if (g > t) c.bus_wait(g - t);
        }
    }
    static bool at_getchar(CPUCore& c) {
        uint32_t pc = c.regs[15];
        try { return (c.read8(pc) | (uint32_t)c.read8(pc + 1) << 8) == 0xDF03; }
        catch (...) { return false; }
    }
    bool blocked(CPUCore& c) {
        if (!key_waiting || c.in_insn || c.sleeping || !at_getchar(c)) return false;
        return !key_waiting();
    }
    void interleave(int core_id, uint64_t t) {
        if (held) return;
        CPUCore& x = *cores[core_id];
        CPUCore& y = *cores[1 - core_id];
        const Acc* acc = nullptr;
        if (plan_on[core_id]) {
            plan_i[core_id]++;
            if (plan_i[core_id] < plan[core_id].n) acc = &plan[core_id].a[plan_i[core_id]];
        }
        if (!(y.parked || y.halted || cores[0]->halted)) {
            try {
                while (!y.halted && !y.parked) {
                    if (y.sleeping) {
                        if (!y.sleep_to(t)) break;
                        continue;
                    }
                    uint64_t k = order_key(y);
                    if (k > t || blocked(y)) break;
                    if (k == t && !wins_tie(y, core_id, acc)) break;
                    arbitrate(y);
                    y.step();
                    y.check_halt();
                }
            } catch (...) {
                held = std::current_exception();
                held_core = y.core_id;
            }
        }
        if (acc) {
            uint64_t g = grant(core_id, t, acc->addr, acc->write);
            if (g > t) x.bus_wait(g - t);
        }
    }
    void step_core(CPUCore& c) {
        fault_core = c.core_id;
        arbitrate(c);
        c.step();
        c.check_halt();
        if (held) {
            std::exception_ptr e = held;
            held = nullptr;
            fault_core = held_core;
            std::rethrow_exception(e);
        }
    }

    // ── run_cores' two-core loop ────────────────────────────────────────────
    // Returns (instructions run, why it stopped): 0 = a reason cpu.py's loop
    // breaks on (it then catches core 1 up), 1 = core 1 no longer runs (core 0
    // goes on alone), 2 = a core waits for a key (waiting_key).
    enum { END = 0, CORE1_STOPPED = 1, WAIT_KEY = 2 };
    std::pair<int64_t, int> run_both(CPUCore& c0, CPUCore& c1, int64_t max_steps, int64_t n_before,
                                     bool has_stops, std::vector<uint32_t> stops, int64_t core0_steps,
                                     std::function<bool()> keys) {
        std::sort(stops.begin(), stops.end());
        Bus* bus = c0.bus;
        cores[0] = &c0; cores[1] = &c1;
        plan_on[0] = plan_on[1] = false;
        held = nullptr;
        fault_core = 0;
        key_waiting = std::move(keys);
        auto saved_hook = std::move(bus->access_hook);
        bus->access_hook = [this](int core_id, uint64_t t) { interleave(core_id, t); };
        struct Restore {
            Sched* s; Bus* b; std::function<void(int, uint64_t)>& h;
            ~Restore() { b->access_hook = std::move(h); s->key_waiting = nullptr; s->held = nullptr; }
        } restore{this, bus, saved_hook};
        int64_t n = 0;
        int why = END;
        py::gil_scoped_release release;
        while (true) {
            if (n >= max_steps || c0.halted) break;
            if (core0_steps >= 0 && (int64_t)c0.steps >= core0_steps) break;
            if (c1.parked || c1.halted) { why = CORE1_STOPPED; break; }
            bus->interleave = true;
            CPUCore* a = first(c0, c1);
            CPUCore* b = a == &c0 ? &c1 : &c0;
            if (a->sleeping && !a->sleep_to(b->m0_cycles)) {
                if (b->sleeping) {
                    if (!b->sleep_to(a->m0_cycles)) {
                        uint64_t t = std::min(a->next_check, b->next_check);
                        if (t == UINT64_MAX) break;
                        t = std::max(t, std::max(a->m0_cycles, b->m0_cycles) + 1);
                        a->sleep_to(t);
                        b->sleep_to(t);
                    }
                    continue;
                }
                a = b;
            }
            if (a == &c0 && has_stops) {
                if ((n_before + n) && std::binary_search(stops.begin(), stops.end(), c0.regs[15])) break;
                if (at_getchar(c0)) break;
            }
            if (blocked(*a)) { why = WAIT_KEY; break; }
            step_core(*a);
            n++;
        }
        return {n, why};
    }

    // The arbiter's state from Python: granted [(port, cycle, core)], last
    // [(port, core, cycle)], apb_free, waits, log [(core, cycle, cycles, port)]
    // (ports 0-5 SRAM banks, 6 ROM, 7 APB).
    void load_arbiter(const std::vector<std::tuple<int, uint64_t, int>>& granted,
                      const std::vector<std::tuple<int, int, int64_t>>& lst,
                      uint64_t apb, std::pair<uint64_t, uint64_t> w,
                      const std::vector<std::tuple<int, uint64_t, uint64_t, int>>& lg) {
        for (int p = 0; p < SP_PORTS; ++p) { g_set[p] = false; last[p][0] = last[p][1] = -1; }
        for (auto& [p, t, c] : granted) { g_set[p] = true; g_t[p] = t; g_core[p] = c; }
        for (auto& [p, c, t] : lst) last[p][c] = t;
        apb_free = apb;
        waits[0] = w.first; waits[1] = w.second;
        log.clear();
        for (auto& [c, t, n, p] : lg) log.push_back({c, t, n, p});
    }
    py::tuple store_arbiter() const {
        py::list granted, lst, lg;
        for (int p = 0; p < SP_PORTS; ++p) {
            if (g_set[p]) granted.append(py::make_tuple(p, g_t[p], g_core[p]));
            for (int c = 0; c < 2; ++c)
                if (last[p][c] >= 0) lst.append(py::make_tuple(p, c, last[p][c]));
        }
        for (auto& r : log) lg.append(py::make_tuple(r.core, r.t, r.n, r.port));
        return py::make_tuple(granted, lst, apb_free, py::make_tuple(waits[0], waits[1]), lg);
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
    m.attr("EXC_ENTRY_CYCLES") = EXC_ENTRY_CYCLES;   m.attr("EXC_RETURN_CYCLES") = EXC_RETURN_CYCLES;
    m.attr("TAIL_CHAIN_CYCLES") = TAIL_CHAIN_CYCLES; m.attr("SVC_CYCLES") = SVC_CYCLES;
    m.attr("SYSTICK_PEND_DELAY") = SYSTICK_PEND_DELAY; m.attr("STORE_PEND_DELAY") = STORE_PEND_DELAY;
    m.attr("CPSIE_DELAY") = CPSIE_DELAY; m.attr("CLK_PER_US") = CLK_PER_US;

    py::class_<Bus, std::shared_ptr<Bus>>(m, "Bus",
        "ROM, flash, SRAM and the peripheral callbacks, shared by the cores on it")
        .def(py::init<>())
        .def_readwrite("peripheral_read",  &Bus::peripheral_read)
        .def_readwrite("peripheral_write", &Bus::peripheral_write)
        .def_readonly("active_core", &Bus::active_core,
             "The core whose peripheral access is going on (or was the last)")
        .def("get_memory", [](const Bus& b) {
            return py::bytes(reinterpret_cast<const char*>(b.sram), SRAM_SIZE);
        }, "All of SRAM (0x20000000-0x20041FFF).")
        .def_property("irq_lines",
             [](const Bus& b) { return b.irq_lines_c[0]; },
             [](Bus& b, uint32_t v) { b.irq_lines_c[0] = b.irq_lines_c[1] = v; },
             "IRQ0-31 request lines (bit n = IRQ n asserted): reads core 0's, sets both cores'")
        .def("core_irq_lines", [](const Bus& b, int c) {
            if (c != 0 && c != 1) throw py::index_error("core must be 0 or 1");
            return b.irq_lines_c[c];
        }, py::arg("core"))
        .def("set_core_irq_lines", [](Bus& b, int c, uint32_t v) {
            if (c != 0 && c != 1) throw py::index_error("core must be 0 or 1");
            b.irq_lines_c[c] = v;
        }, py::arg("core"), py::arg("lines"))
        .def_readwrite("lines_cb", &Bus::lines_cb,
             "lines_cb(core) -> that core's IRQ lines at its own time (bus.active_core = core)")
        .def("set_irq", [](Bus& b, int n, bool level) {
            if (n < 0 || n > 31) throw py::index_error("IRQ number must be 0-31");
            for (uint32_t& l : b.irq_lines_c) { if (level) l |= 1u << n; else l &= ~(1u << n); }
        }, py::arg("n"), py::arg("level"))
        .def_readwrite("event_cb", &Bus::event_cb,
             "event_cb(now) -> next event time: the peripherals' time events (RP2040 cycles)")
        .def_readwrite("next_event", &Bus::next_event)
        .def_readwrite("access_hook", &Bus::access_hook,
             "access_hook(core, cycle): before an LDM/STM/PUSH/POP's 2nd and later accesses (E4)")
        .def_readwrite("interleave", &Bus::interleave, "Call access_hook (both cores running)")
        .def_readonly("sev_count", &Bus::sev_count, "SEVs so far (any core): each core's event register sees a new one")
        .def_readwrite("irq_rise_cb", &Bus::irq_rise_cb,
             "irq_rise_cb(now) -> (cycle, IRQ mask): when a peripheral line next rises (read-only)");

    py::class_<CPUCore, std::shared_ptr<CPUCore>>(m, "CPUCore")
        .def(py::init<>(), "A core with a bus of its own")
        .def(py::init<std::shared_ptr<Bus>, int>(), py::arg("bus"), py::arg("core_id") = 0,
             "A core on a shared bus")
        .def_property_readonly("bus", [](const CPUCore& s) { return s.bus_ref; })
        .def_readonly("core_id", &CPUCore::core_id)
        .def_readwrite("parked", &CPUCore::parked,
             "Asleep, as core 1 is after reset: step and run do nothing")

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
                std::memcpy(self.bus->rom + (addr - ROM_BASE), buf.data(), buf.size());
            } else if (k == MK_SRAM) {
                std::memcpy(self.bus->sram + (addr - SRAM_BASE), buf.data(), buf.size());
            } else if (k == MK_FLASH) {
                const size_t o = addr - FLASH_BASE;
                if (o + buf.size() > self.bus->flash.size()) self.bus->flash.resize(o + buf.size(), FLASH_ERASED);
                std::memcpy(self.bus->flash.data() + o, buf.data(), buf.size());
            } else {
                for (size_t i = 0; i < buf.size(); ++i) self.mem_set(addr + (uint32_t)i, (uint8_t)buf[i]);
            }
        }, py::arg("data"), py::arg("addr"))
        .def("get_memory", [](CPUCore& self) {
            return py::bytes(reinterpret_cast<const char*>(self.bus->sram), SRAM_SIZE);
        }, "All of SRAM (0x20000000-0x20041FFF): the memory a program changes.")
        .def("get_flash", [](CPUCore& self) {
            return py::bytes(reinterpret_cast<const char*>(self.bus->flash.data()), self.bus->flash.size());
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
        .def_property("PRIMASK", [](const CPUCore& s) { return s.PRIMASK; },
                      [](CPUCore& s, uint32_t v) { s.PRIMASK = v & 1; s.exc_dirty = true; })
        .def_property("CONTROL", [](const CPUCore& s) { return s.CONTROL; },
                      [](CPUCore& s, uint32_t v) { s.set_control(v); },
                      "CONTROL (nPRIV, SPSEL); setting SPSEL in Thread mode makes the other SP the one in use")
        .def_property("PSP", [](const CPUCore& s) { return s.get_psp(); }, [](CPUCore& s, uint32_t v) { s.set_psp(v); })
        .def_property("MSP", [](const CPUCore& s) { return s.get_msp(); }, [](CPUCore& s, uint32_t v) { s.set_msp(v); })
        .def_readonly("IPSR", &CPUCore::IPSR, "The exception being handled (0: Thread mode)")
        .def_property_readonly("xpsr", &CPUCore::xpsr)
        .def_property_readonly("psp_in_use", &CPUCore::psp_in_use)
        .def_readwrite("unhandled_vector", &CPUCore::unhandled_vector,
             "The OS's default handler (Thumb address): an exception vectored there stops, naming the missing isr_ name")
        .def_static("exc_label", [](int n) { return exc_label(n); })
        .def_static("isr_name", [](int n) { return isr_name(n); })
        .def_readonly("abandon_miss", &CPUCore::abandon_miss)
        .def_readonly("next_check", &CPUCore::next_check, "the next time the core looks at its exceptions and the peripherals' events")
        .def("sleep_to", [](CPUCore& c, uint64_t limit) { py::gil_scoped_release r; return c.sleep_to(limit); },
             "asleep: let time pass up to `limit` (the other core's time); true if the core woke")
        .def("events_moved", [](CPUCore& c) { c.exc_dirty = true; },
             "the bus's next_event came forward (a peripheral write): look again at the next boundary")
        .def_readwrite("svc_host_lo", &CPUCore::svc_host_lo)
        .def_readwrite("svc_host_hi", &CPUCore::svc_host_hi,
             "SVCs from addresses svc_host_lo..svc_host_hi call svc_handler (picosim's OS); others are SVCall exceptions")
        .def_readonly("sleeping", &CPUCore::sleeping, "Asleep in WFI/WFE, and nothing in picosim will wake it yet")
        .def_readonly("sleep_why", &CPUCore::sleep_why)
        .def_readwrite("event_reg", &CPUCore::event_reg)
        .def_readonly("exc_entries", &CPUCore::exc_entries, "Exceptions taken so far")
        .def_readonly("sleep_cycles", &CPUCore::sleep_cycles, "RP2040 cycles spent asleep")
        .def_property_readonly("in_exception_seq", [](const CPUCore& s) { return s.in_insn && s.exc_seq != 0; })
        .def("wake", [](CPUCore& s) {
            // something outside (a pin, a key) may have pended an exception
            s.exc_dirty = true;
            if (s.sleeping) s.sleep_until_wake();
            return !s.sleeping;
        }, "Check whether the sleeping core can wake now; True when awake")
        .def("pend", [](CPUCore& s, int n) {
            if (n < 1 || n >= EXC_COUNT) throw py::index_error("exception number must be 1-47");
            s.pend(n, s.m0_cycles);
        })
        .def("copy_exc_state", &CPUCore::copy_exc_state, py::arg("other"),
             "Copy the exception, NVIC, SysTick and stack-pointer state (and m0_cycles) from another core")
        .def("scs_read", [](CPUCore& s, uint32_t a) -> py::object {
            uint32_t v; bool cd = s.count_data; s.count_data = false;
            bool ok = s.scs_read(a & ~3u, v); s.count_data = cd;
            return ok ? py::object(py::int_(v)) : py::object(py::none());
        }, "A System Control Space register as the debugger sees it (None: not simulated)")
        .def("exc_state", [](CPUCore& s) {
            s.syst_update(s.m0_cycles);
            py::dict d;
            auto bits = [](uint64_t m) { std::vector<int> v; for (; m; m &= m - 1) v.push_back(__builtin_ctzll(m)); return v; };
            d["ipsr"] = s.IPSR; d["mode"] = s.IPSR ? "Handler" : "Thread";
            d["exception"] = s.IPSR ? py::object(py::str(exc_label((int)s.IPSR))) : py::object(py::none());
            d["pending"] = bits(s.exc_pending); d["active"] = bits(s.exc_active);
            d["iser"] = s.NVIC_ISER; d["irq_lines"] = s.bus->irq_lines_c[s.core_id];
            d["priorities"] = std::vector<uint32_t>(s.NVIC_IPR, s.NVIC_IPR + 8);
            d["shpr2"] = s.SHPR2; d["shpr3"] = s.SHPR3; d["vtor"] = s.VTOR; d["scr"] = s.SCR;
            d["exec_priority"] = s.exec_priority();
            d["primask"] = s.PRIMASK; d["control"] = s.CONTROL;
            d["msp"] = s.get_msp(); d["psp"] = s.get_psp(); d["sp_name"] = s.psp_in_use() ? "PSP" : "MSP";
            d["systick"] = py::dict(py::arg("csr") = s.SYST_CSR | (s.syst_countflag ? 1u << 16 : 0u),
                                    py::arg("rvr") = s.SYST_RVR, py::arg("cvr") = s.syst_cvr);
            d["sleeping"] = s.sleeping; d["sleep_why"] = s.sleep_why; d["event"] = s.event_reg;
            d["entries"] = s.exc_entries;
            return d;
        }, "The exception state for the views: mode, pending, active, NVIC, SysTick, MSP/PSP")
        .def("exceptions", [](const CPUCore& s, size_t n) {
            py::list out;
            uint64_t have = std::min<uint64_t>(s.exc_log_n, CPUCore::EXC_LOG);
            n = std::min<uint64_t>(n, have);
            static const char* K[3] = {"entry", "return", "tail-chain"};
            for (uint64_t k = s.exc_log_n - n; k < s.exc_log_n; ++k) {
                const auto& r = s.exc_log[k % CPUCore::EXC_LOG];
                py::dict d;
                d["seq"] = r.seq; d["time"] = r.time; d["n"] = r.n; d["kind"] = K[r.kind];
                d["name"] = r.n ? exc_label(r.n) : std::string("Thread");
                d["ret"] = r.ret; d["handler"] = r.handler; d["frame"] = r.frame; d["exc_return"] = r.exc_return;
                out.append(d);
            }
            return out;
        }, py::arg("n") = 64, "The last n exception entries, returns and tail-chains, oldest first")
        // a BX / BLX / POP {PC} to an even address: the fault waiting at the
        // target (Explain's forecast copies it, review panel S8)
        .def_readwrite("invstate_pending", &CPUCore::invstate_pending)
        .def_readwrite("invstate_pc", &CPUCore::invstate_pc)
        .def_readwrite("invstate_msg", &CPUCore::invstate_msg)

        // ── callbacks ─────────────────────────────────────────────────────
        // the bus's (shared by every core on it)
        .def_property("peripheral_read",
            [](const CPUCore& s) { return s.bus->peripheral_read; },
            [](CPUCore& s, std::function<uint32_t(uint32_t, int)> f) { s.bus->peripheral_read = std::move(f); })
        .def_property("peripheral_write",
            [](const CPUCore& s) { return s.bus->peripheral_write; },
            [](CPUCore& s, std::function<void(uint32_t, uint32_t, int)> f) { s.bus->peripheral_write = std::move(f); })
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
            d["exception"] = ci.exc;   // nonzero: a cycle of exception n's entry (not an instruction)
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
        .def("bus_wait", &CPUCore::bus_wait, py::arg("n"),
             "Wait n cycles for a bus port (Stage 5 T5 contention): the current or next instruction moves later")
        .def_readwrite("bus_wait_cycles", &CPUCore::bus_wait_cycles, "RP2040 cycles spent waiting for the bus")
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

    py::class_<System, std::shared_ptr<System>>(m, "System",
        "The RP2040's two cores on one bus; core 1 starts parked")
        .def(py::init<>())
        .def_readonly("bus", &System::bus)
        .def("core", [](const System& s, int i) {
            if (i != 0 && i != 1) throw py::index_error("core must be 0 or 1");
            return s.cores[i];
        }, py::arg("i"))
        .def_property_readonly("cores", [](const System& s) {
            return std::vector<std::shared_ptr<CPUCore>>{s.cores[0], s.cores[1]};
        })
        ;

    py::class_<Sched>(m, "Sched",
        "cpu.py's two-core loop (run_cores, _first, _arbitrate, _interleave) and arbiter.py's rule, in C++")
        .def(py::init<>())
        .def_readwrite("priority", &Sched::priority, "BUS_PRIORITY's value (a function)")
        .def_readwrite("apb_busy_load", &Sched::apb_busy_load)
        .def_readwrite("apb_busy_store", &Sched::apb_busy_store)
        .def_readonly("fault_core", &Sched::fault_core, "The core the last run_both's fault came from")
        .def("run_both", &Sched::run_both,
             py::arg("c0"), py::arg("c1"), py::arg("max_steps"), py::arg("n_before"),
             py::arg("has_stops"), py::arg("stops"), py::arg("core0_steps"), py::arg("key_waiting"),
             "Both cores on the shared clock: (instructions, 0 = stopped / 1 = core 1 no longer runs / 2 = waits for a key)")
        .def("load_arbiter", &Sched::load_arbiter)
        .def("store_arbiter", &Sched::store_arbiter)
        ;
}
