"""
The multi-cycle datapath assembled from components.py and driven only by
the FSM's control signals.

    model = Datapath(state_before_the_cycle, memory_read)
    predicted = model.cycle(signals)       # bus value + every change at the edge

`signals` is the list the cycle panel shows ("GatePC", "LD.MAR",
"ADDR1MUX=SP", "ALUK=ADD", …).  The model does not look at what the C++
simulator decided; tests/test_datapath_model.py checks that what it
predicts is exactly what the simulator did, on every cycle.

The FSM holds the selects it sets in DECODE (destination register, access
size) for the rest of the instruction, like a real control unit holds its
state outputs; `held` keeps them.
"""

from .components import (MASK, Register, RegisterFile, Flags, ALU, Memory, ImmExtract,
                         mux, adder, tri_state, bus, pc_read, align4, clr_thumb, set_thumb,
                         load_ext, store_align, cond_eval, VECTOR_SVCALL)

REG = {n: i for i, n in enumerate(RegisterFile.NAMES)}
REG['PC'] = 15


# ADDR2MUX's immediate inputs (ImmExtract.offset names them)
ADDR2_IMMEDIATES = ('ZEXT(IR[7:0])x4', 'ZEXT(IR[10:6])x4', 'ZEXT(IR[10:6])x2',
                    'ZEXT(IR[10:6])', 'ZEXT(IR2[11:0])', 'SEXT(offset)x2')


def _imm_or_none(ir):
    """The immediate SR2MUX's IMM input carries for this instruction, or None
    when the instruction has no ALU immediate field."""
    try:
        return ImmExtract.alu_immediate(ir)
    except Exception:
        return None



# The exception entry and return states (Stage 4): stacking, vectors and
# unstacking happen outside the instruction datapath this model follows.
EXCEPTION_STATES = {'EXCEPTION_CHECK', 'EXC_ENTRY_SP', 'VECTOR_ADDRESS', 'VECTOR_READ', 'LOAD_HANDLER_PC',
                    'EXC_RETURN_CHECK', 'TAIL_CHAIN', 'RESUME'}


def is_exception_state(state):
    return state in EXCEPTION_STATES or state.startswith(('STACK_', 'UNSTACK_'))


class Datapath:
    def __init__(self, regs, flags, dp, read, held=None, sysregs=None):
        """regs: R0-R15; flags: {N,Z,C,V}; dp: {MAR, MDR, IR, IR2, ALU_A, ALU_B};
        read(addr, nbytes): memory; held: selects latched by DECODE;
        sysregs: {PRIMASK, CONTROL, PSP}, the system registers MRS/MSR move."""
        self.pc = Register('PC', regs[15])
        self.rf = RegisterFile(regs)
        self.flags = Flags(**flags)
        self.mar = Register('MAR', dp['MAR'])
        self.mdr = Register('MDR', dp['MDR'])
        self.ir = Register('IR', dp['IR'], 16)
        self.ir2 = Register('IR2', dp['IR2'], 16)
        self.alu_a = Register('ALU_A', dp['ALU_A'])
        self.alu_b = Register('ALU_B', dp['ALU_B'])
        self.mem = Memory(read)
        self.held = dict(held or {})
        self.sys = SystemRegisters(sysregs or {})
        self.probe = {}

    @classmethod
    def from_core(cls, core, held=None):
        """The datapath as the C++ core holds it right now."""
        rd = {1: core.read8, 2: core.read16, 4: core.read32}
        return cls(list(core.regs), {'n': core.N, 'z': core.Z, 'c': core.C, 'v': core.V},
                   core.datapath, lambda a, n: rd[n](a), held,
                   {'PRIMASK': core.PRIMASK, 'CONTROL': core.CONTROL, 'PSP': core.PSP})

    @staticmethod
    def _addr2_inputs(ir, ir2, sr2_value):
        """Every input of ADDR2MUX this cycle (for the Inside view): the
        immediates IMM / OFFSET makes from IR/IR2, SR2, zero and ±4n."""
        ins = {'SR2': sr2_value, '0': 0, '-4n': -ImmExtract.list_bytes(ir) & MASK,
               '+4n': ImmExtract.list_bytes(ir)}
        for name in ADDR2_IMMEDIATES:
            ins[name] = ImmExtract.offset(name, ir, ir2) & MASK
        return ins

    @staticmethod
    def _sel(signals, prefix):
        for s in signals:
            if s.startswith(prefix):
                return s[len(prefix):]
        return None

    def cycle(self, state, signals):
        """Run one cycle; returns {'bus', 'changes', 'writes', 'taken'}."""
        if is_exception_state(state):
            # exception entry and return: outside the instruction datapath
            return {'bus': None, 'changes': [], 'writes': [], 'taken': None, 'held': self.held}
        sig = set(signals)
        sel = lambda p: self._sel(signals, p)
        ir, ir2 = self.ir.value, self.ir2.value
        f = self.flags.f
        if state == 'FETCH_ADDR':
            self.held = {}            # a new instruction: nothing latched yet
        if state == 'DECODE':
            # the FSM latches its selects for the rest of the instruction
            for p in ('DR=', 'SIZE='):
                if sel(p):
                    self.held[p] = sel(p)
            return {'bus': None, 'changes': [], 'writes': [], 'taken': None, 'held': self.held}

        pcr = pc_read(self.pc.value, ir)                         # PC / Align
        port = lambda name: self.rf.read(REG[name], pcr)         # register-file read port
        sr1 = sel('SR1=') or sel('SR=')
        sr2 = sel('SR2=')

        # address adder: ADDR1MUX + ADDR2MUX
        a1s, a2s = sel('ADDR1MUX='), sel('ADDR2MUX=')
        addr_sum = None
        probe = {}
        if a1s and a2s:
            a1_inputs = {'PC': pcr, 'Align(PC,4)': align4(pcr),
                         'SR1': port(sr1) if sr1 else 0, 'SP': self.rf.r[13]}
            base = mux(a1s, a1_inputs)
            if a2s in ('SR2', '0', '-4n', '+4n'):
                off = {'SR2': port(sr2) if sr2 else 0, '0': 0,
                       '-4n': -ImmExtract.list_bytes(ir) & MASK,
                       '+4n': ImmExtract.list_bytes(ir)}[a2s]
            else:
                off = ImmExtract.offset(a2s, ir, ir2)
            addr_sum = adder(base, off)
            # what the blocks saw this cycle, for the Inside views (picosim/inside.py)
            probe['ADDR1MUX'] = {'select': a1s, 'used': True, 'out': base,
                                 'inputs': {**a1_inputs, 'SR1': port(sr1) if sr1 else None}}
            probe['ADDER'] = {'a': base, 'b': off & MASK, 'out': addr_sum, 'used': True}
            probe['ADDR2MUX'] = {'select': a2s, 'used': True, 'out': off & MASK,
                                 'inputs': self._addr2_inputs(ir, ir2, port(sr2) if sr2 else None)}

        # ALU: input A has a 2-to-1 select in front of it.  Its select is not
        # a control signal of its own: it is decoded from two the FSM already
        # sends.  ALUK=PASS with SR1 read in the same cycle (store data in
        # FETCH_OPERANDS) takes the SR1 read port; everything else takes the
        # ALU A input register (BX's PASS of the target loaded a cycle before
        # too).  The diagram, the ALU card and its Inside view show it.  B is ALU B.
        op = sel('ALUK=')
        alu_out, alu_flags = None, {}
        if op:
            from_port = bool(sr1) and op == 'PASS'
            a = port(sr1) if from_port else self.alu_a.value
            alu_out, alu_flags = ALU.compute(op, a, self.alu_b.value, f['C'])
            probe['ALU'] = {'op': op, 'a': a, 'b': self.alu_b.value, 'c': f['C'],
                            'out': alu_out, 'flags': dict(alu_flags), 'used': True,
                            'a_from': 'SR1 read port' if from_port else 'ALU A input register'}

        # memory read (MEM.EN, R/W=READ) — fetches read a halfword
        size = 'halfword' if state.startswith('FETCH') and state != 'FETCH_OPERANDS' \
            else self.held.get('SIZE=', 'word')
        mem_data = self.mem.read(self.mar.value, size) if 'MEM.EN' in sig and 'R/W=READ' in sig else None

        # the bus: exactly one tri-state buffer may drive it
        lx = sel('LOAD EXT=')
        mdr_out = load_ext(self.mdr.value, lx[1:], lx[0] == 'S') if lx else self.mdr.value
        sysreg = sel('SYSREG=')
        sys_val = self.sys.read(sysreg, f, self.rf.r[13]) if sysreg else None
        b = bus(tri_state('GatePC' in sig, self.pc.value),
                tri_state('GateADDR' in sig, addr_sum),
                tri_state('GateALU' in sig, alu_out),
                tri_state('GateMDR' in sig, mdr_out),
                tri_state('GateVEC' in sig, VECTOR_SVCALL),
                tri_state('GateSYS' in sig, sys_val))
        # the bus's tri-state buffers: each one's enable and the value at its input
        gates = [('GatePC', self.pc.value), ('GateADDR', addr_sum), ('GateALU', alu_out),
                 ('GateMDR', mdr_out), ('GateVEC', VECTOR_SVCALL), ('GateSYS', sys_val)]
        probe['BUS'] = {'gates': [{'name': n, 'en': int(n in sig), 'value': v} for n, v in gates],
                        'out': b, 'used': True}      # off is worth seeing too: Z

        # COND EVAL for B<cond>
        taken = cond_eval(ir >> 8, f) if (ir >> 12) == 0b1101 and state == 'EXECUTE_PC' else None

        # next values of every storage element (captured at the clock edge)
        writes = []
        if 'MEM.EN' in sig and 'R/W=WRITE' in sig:
            writes.append((self.mar.value, Memory.SIZE[self.held.get('SIZE=', 'word')], self.mdr.value))
        new_pc = None
        if 'LD.PC' in sig:
            pc_inputs = {'INC': adder(self.pc.value, int(sel('PCINC=') or '+2')), 'ADDER': addr_sum,
                         'BUS': clr_thumb(b) if b is not None else None}
            new_pc = mux(sel('PCMUX='), pc_inputs)
            probe['PCMUX'] = {'select': sel('PCMUX='), 'inputs': pc_inputs, 'out': new_pc,
                              'used': True}
        new_mar = b if 'LD.MAR' in sig else (adder(self.mar.value, 4) if 'MAR+4' in sig else None)
        new_mdr = None
        if 'LD.MDR' in sig:
            new_mdr = mem_data if mem_data is not None else store_align(b, self.held.get('SIZE=', 'word'))
        dr = sel('DR=') or self.held.get('DR=')
        reg_writes = {}
        direct = {}          # SP / LR written through their own load enable, not DR
        if 'LD.REG' in sig:
            reg_writes[REG[dr]] = b
        if 'LD.SP' in sig:
            reg_writes[13] = b
            direct['SP'] = 'LD.SP'
        if 'LD.LR' in sig:
            reg_writes[14] = set_thumb(b) if 'SET THUMB BIT' in sig else b
            direct['LR'] = 'LD.LR'
        new_flags = alu_flags
        if 'LD.SYS' in sig:                     # MSR: the bus value goes to a system register
            if sysreg in ('MSP',):
                reg_writes[13] = b & ~3 & MASK
                direct['SP'] = 'LD.SYS'
            new_flags = self.sys.write(sysreg, b)
        sr2mux = mux('IMM' if 'SR2MUX=IMM' in sig else 'REG',
                     {'IMM': ImmExtract.alu_immediate(ir) if 'SR2MUX=IMM' in sig else None,
                      'REG': port(sr2) if sr2 else None})
        # what each mux saw this cycle, for the Inside views (picosim/inside.py);
        # recording it changes nothing
        probe['SR2MUX'] = {'select': 'IMM' if 'SR2MUX=IMM' in sig else 'REG',
                           'inputs': {'REG': port(sr2) if sr2 else None,
                                      'IMM': _imm_or_none(ir)},
                           'out': sr2mux, 'used': 'LD.ALUB' in sig}
        # every register: its load enable, the value at its input, the value it holds
        # (load = exactly what the clock edge below does)
        reg_in = {'PC': ('LD.PC', new_pc, new_pc is not None),
                  'IR': ('LD.IR', b if b is not None else 0, 'LD.IR' in sig),
                  'IR2': ('LD.IR2', b if b is not None else 0, 'LD.IR2' in sig),
                  'MAR': ('MAR+4' if 'MAR+4' in sig and 'LD.MAR' not in sig else 'LD.MAR', new_mar,
                          new_mar is not None),
                  'MDR': ('LD.MDR', new_mdr, new_mdr is not None)}
        for name, (ld_sig, d, ld) in reg_in.items():
            reg = {'PC': self.pc, 'IR': self.ir, 'IR2': self.ir2, 'MAR': self.mar,
                   'MDR': self.mdr}[name]
            if not ld and name in ('IR', 'IR2'):
                d = b                              # what is at its input (the bus), unused
            probe[name] = {'ld': int(ld), 'ld_name': ld_sig, 'd': (d & reg.mask) if d is not None else None,
                           'q': reg.value, 'next': (d & reg.mask) if ld else reg.value,
                           'width': 16 if name in ('IR', 'IR2') else 32, 'used': True}
        # the register file: the write decoder (DR, LD.REG) and the two read ports
        rf_reads = {}
        for port_name, rn in (('SR1', sr1), ('SR2', sr2)):
            if rn:
                rf_reads[port_name] = {'reg': rn, 'value': port(rn)}
        probe['REGFILE'] = {'regs': list(self.rf.r), 'dr': dr if 'LD.REG' in sig else None,
                            'ld_reg': int('LD.REG' in sig),
                            'writes': {RegisterFile.NAMES[n]: v for n, v in reg_writes.items()},
                            'direct': direct,
                            'reads': rf_reads, 'pc_read': pcr,
                            'used': bool(rf_reads) or bool(reg_writes)}
        self.probe = probe

        # the clock edge
        before = self._snapshot()
        self.pc.clock(new_pc is not None, new_pc if new_pc is not None else 0)
        self.mar.clock(new_mar is not None, new_mar if new_mar is not None else 0)
        self.mdr.clock(new_mdr is not None, new_mdr if new_mdr is not None else 0)
        self.ir.clock('LD.IR' in sig, b if b is not None else 0)
        self.ir2.clock('LD.IR2' in sig, b if b is not None else 0)
        self.alu_a.clock('LD.ALUA' in sig, port(sr1) if sr1 else 0)
        self.alu_b.clock('LD.ALUB' in sig, sr2mux if sr2mux is not None else 0)
        for n, v in reg_writes.items():
            self.rf.clock(True, n, v)
        self.flags.clock('LD.CC' in sig or 'LD.SYS' in sig, new_flags)
        after = self._snapshot()
        changes = [(k, before[k], after[k]) for k in before if before[k] != after[k]]
        return {'bus': b, 'changes': changes, 'writes': writes, 'taken': taken, 'held': self.held}

    def _snapshot(self):
        s = {RegisterFile.NAMES[i]: v for i, v in enumerate(self.rf.r)}
        s['PC'] = self.pc.value
        s.update(self.flags.f)
        for r in (self.mar, self.mdr, self.ir, self.ir2, self.alu_a, self.alu_b):
            s[r.name] = r.value
        return s


class SystemRegisters:
    """APSR, MSP, PSP, PRIMASK and CONTROL as MRS / MSR see them.  They are
    not drawn on the teaching datapath: MRS drives the bus through GateSYS,
    MSR loads one from the bus (LD.SYS).  picosim runs in Thread mode, so
    IPSR reads 0, and the EPSR T bit reads as 0 (ARMv6-M MRS)."""

    APSR = ('APSR', 'IAPSR', 'EAPSR', 'XPSR')

    def __init__(self, values):
        self.v = {'PRIMASK': 0, 'CONTROL': 0, 'PSP': 0, **values}

    def read(self, name, flags, sp):
        if name in self.APSR:
            return flags['N'] << 31 | flags['Z'] << 30 | flags['C'] << 29 | flags['V'] << 28
        if name == 'MSP':
            return sp
        return {'PRIMASK': self.v['PRIMASK'] & 1, 'CONTROL': self.v['CONTROL'] & 3,
                'PSP': self.v['PSP']}.get(name, 0)

    def write(self, name, value):
        """Store `value`; returns the flags it sets (APSR) or {}."""
        if name in self.APSR:
            return {'N': value >> 31 & 1, 'Z': value >> 30 & 1, 'C': value >> 29 & 1,
                    'V': value >> 28 & 1}
        if name in ('PRIMASK', 'CONTROL', 'PSP'):
            self.v[name] = value & {'PRIMASK': 1, 'CONTROL': 3, 'PSP': ~3 & MASK}[name]
        return {}
