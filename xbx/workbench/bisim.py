"""Does ours do what retail does? `xbx bisim ADDR|UNIT.cpp [FILE]`: an equivalence check of the compiled unit
against the retail function, made for the non-matching tier, where a fuzzy score cannot tell a real
difference (a wrong constant, an inverted test, a NaN case) from the compiler's own choices.

Two parts:

1. The walk. Both control-flow graphs are walked in lockstep from the entry. An unconditional jump is followed
   (block order and tail merging do not matter); a conditional branch must test the same condition on both
   sides, either sense (`je` against `jne` pairs retail's taken arm with ours' fall-through); calls, returns
   and tail calls must line up; a switch is compared case by case through both tables. A branch on an x87
   compare (`fnstsw ax; test ah, M; jcc`) is read as the set of outcomes (less, equal, greater, unordered)
   that take it, so `x < c` against `!(x >= c)` (`test ah, 5; jp` against `test ah, 1; jne`) is reported as
   a NaN difference: equal on every ordered outcome, different when either operand is a NaN.
   Between control points, straight-line code is compared with registers written R and stack offsets S;
   a segment that differs is printed for reading, unless it differs only in order.

2. The one-sided tokens. Every instruction the walk reached is cut into tokens that carry meaning: field
   offsets (`4:[0x48]`), immediates (`#0x134`), globals and call targets by address (`@001EB938`), and
   constants by value: a read of read-only memory (a float constant, a constant table) is keyed by the bytes
   it reads (`=4:43360b61`), retail's from the image, ours from our object, so a constant one ulp off is a
   token on each side. A token present on one side only is listed: that is where a semantic difference
   hides when the control flow agrees.

Exit status 1 when anything is flagged (a control difference, a NaN difference, a one-sided token), else 0.
What is flagged still needs a reader: a different stack slot or a strength-reduced index can leave an
offset or an immediate on one side only. docs/WORKBENCH.md, "Equivalence: bisim", lists what is known.
"""
import argparse, collections, os, struct, sys

import capstone
from capstone import x86

from .. import coff

MD = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
MD.detail = True

INVERSE = {'je': 'jne', 'jne': 'je', 'jl': 'jge', 'jge': 'jl', 'jg': 'jle', 'jle': 'jg', 'jb': 'jae', 'jae': 'jb',
           'ja': 'jbe', 'jbe': 'ja', 'js': 'jns', 'jns': 'js', 'jp': 'jnp', 'jnp': 'jp', 'jo': 'jno', 'jno': 'jo'}
# the condition bits in ah after fnstsw for each outcome of fcom (C0 = 0x01, C2 = 0x04, C3 = 0x40)
FPU_AH = {'lt': 0x01, 'eq': 0x40, 'gt': 0x00, 'un': 0x45}
OUTCOMES = frozenset(FPU_AH)
ORDERED = frozenset(('lt', 'eq', 'gt'))
AC_READ, AC_WRITE = 1, 2
MAX_TABLE = 4096


class Unreadable(Exception):
    pass


def _flag_taken(mn, zf, pf):
    return {'je': zf, 'jz': zf, 'jne': not zf, 'jnz': not zf,
            'jp': pf, 'jpe': pf, 'jnp': not pf, 'jpo': not pf}.get(mn)


def fpu_outcomes(mn, mask, equal=None):
    """The compare outcomes that take `jcc` after `fnstsw ax; test ah, mask` (or `and ah, mask; cmp ah, equal`
    when equal is given), as a frozenset of 'lt' 'eq' 'gt' 'un'; None for a jcc these do not decide."""
    taken = set()
    for k, ah in FPU_AH.items():
        v = ah & mask
        if equal is not None:
            v = (v - equal) & 0xFF
        t = _flag_taken(mn, v == 0, bin(v).count('1') % 2 == 0)
        if t is None:
            return None
        if t:
            taken.add(k)
    return frozenset(taken)


def _signed(v):
    v &= 0xFFFFFFFF
    return hex(v) if v < 0x80000000 else '-' + hex((1 << 32) - v)


# ---------------------------------------------------------------- the two sides
#
# A reference (an operand the linker fills, or a number that falls in the image) resolves to a Ref:
#   local: an offset inside the function itself (a switch table, a jump);
#   addr:  an address in the image;  data: the bytes ours refers to in its own object (a constant);
#   name:  what ours refers to when nothing gives it an address.

Ref = collections.namedtuple('Ref', 'local addr data name')


class Side:
    """One function's code, decoded at `base` (its address for retail, 0 for ours)."""

    def __init__(self, label, code, base, size, floor, end, read, constant):
        self.label, self.code, self.base, self.size = label, bytes(code), base, size
        self.floor, self.end, self.read, self.constant = floor, end, read, constant
        self._cache = {}

    def insn(self, off):
        if off not in self._cache:
            if not 0 <= off < len(self.code):
                raise Unreadable(f'{self.label} +{off:#x} is outside the function')
            i = next(MD.disasm(self.code[off:off + 16], self.base + off, 1), None)
            if i is None:
                raise Unreadable(f'{self.label} +{off:#x} does not decode')
            self._cache[off] = i
        return self._cache[off]

    def ebp_frame(self):
        """Whether the function opens with `push ebp; mov ebp, esp` (ebp addresses its frame)."""
        if not hasattr(self, '_ebp'):
            try:
                a, b = self.insn(0), self.insn(1)
                self._ebp = (a.mnemonic, a.op_str, b.mnemonic, b.op_str) == ('push', 'ebp', 'mov', 'ebp, esp')
            except Unreadable:
                self._ebp = False
        return self._ebp

    def number(self, v):
        """A plain number, or the address it may be (both sides read a number in the image the same way)."""
        v &= 0xFFFFFFFF
        if self.floor <= v < self.end:
            if self.base <= v < self.base + self.size and self.base:
                return Ref(v - self.base, None, None, None)
            return Ref(None, v, None, None)
        return None

    def ref(self, field, value):
        """The Ref of the 4-byte field at a function offset holding value, or None for a plain number."""
        return self.number(value)

    def branch(self, i):
        """('local', offset) or ('ext', key) for a direct jump or call."""
        v = i.operands[0].imm & 0xFFFFFFFF
        off = v - self.base
        if 0 <= off < self.size and i.mnemonic != 'call':
            return 'local', off
        if i.mnemonic == 'call' and off == 0:
            return 'ext', f'@{self.base:08X}' if self.base else 'self'
        return 'ext', f'@{v:08X}'

    def table_entry(self, off):
        """The function offset a switch table entry at off sends to, or None past the table's end."""
        if off + 4 > len(self.code):
            return None
        r = self.number(struct.unpack_from('<I', self.code, off)[0])
        return r.local if r is not None else None

    def byte_at(self, off):
        return self.code[off] if 0 <= off < len(self.code) else None


class Retail(Side):
    pass


class Ours(Side):
    """Our function's block in our object; relocations resolve through `resolve(name) -> address or None`
    and `placement` (block key -> the retail address the matcher put one of our blocks at)."""

    def __init__(self, obj, block, own_addr, resolve, placement, floor, end, read, constant):
        super().__init__('ours', block.data, 0, block.size, floor, end, read, constant)
        self.obj, self.block, self.own_addr = obj, block, own_addr
        self.resolve, self.placement = resolve, placement
        self.relocs = {r.offset - block.start: r for r in block.relocations}

    def ref(self, field, value):
        r = self.relocs.get(field)
        if r is None:
            return self.number(value)
        obj = self.obj
        sym = obj.symbol(r.symbol)
        if sym.section == 0 and sym.storage == coff.CLASS_WEAK and sym.default >= 0 and self.resolve(sym.name) is None:
            sym = obj.symbol(sym.default)
        if sym.section == 0 and obj.definition(sym.name) is not None:
            sym = obj.definition(sym.name)
        stored = value & 0xFFFFFFFF
        if r.type == coff.REL_REL32:
            stored = 0                     # a call or jump: the field holds the displacement, the target is sym
        if sym.section == -1:
            return Ref(None, (sym.value + stored) & 0xFFFFFFFF, None, None)
        if sym.section > 0:
            section_symbol = obj._is_section_symbol(sym)
            offset = sym.value + (stored if section_symbol else 0)
            extra = 0 if section_symbol else stored
            b = obj.block_at(sym.section, offset)
            if b is None:
                return Ref(None, None, None, f'{sym.name}+{stored:#x}')
            at = offset - b.start + extra
            if b.key == self.block.key:
                return Ref(at, None, None, None)
            data = None if b.section.is_code else b.data[at:]
            return Ref(None, self.placed(b, at), data, b.name + (f'+{at:#x}' if at else ''))
        known = self.resolve(sym.name)
        if known is None:
            return Ref(None, None, None, sym.name + (f'+{stored:#x}' if stored else ''))
        return Ref(None, (known + stored) & 0xFFFFFFFF, None, None)

    def placed(self, b, at):
        """The retail address of offset at in one of our other blocks: where the matcher put the block, if
        retail's bytes there are ours (relocation fields aside) from at to the next label (the whole of an
        EH handler stub, a string, a constant). In a unit that does not match, the matcher's place comes
        from whatever retail has under our relocation, which proves nothing by itself."""
        base = self.placement.get(b.key)
        if base is None:
            return None
        start = b.start + at
        stop = min([sym.value for sym in self.obj.symbols if sym.section == b.section.index
                    and start < sym.value < b.end] + [b.end])
        mine = b.section.data[start:stop]
        try:
            there = self.read(base + at, len(mine))
        except ValueError:
            return None
        skip = {r.offset - start + k for r in b.relocations for k in range(4)}
        same = len(there) == len(mine) and all(x == y for n, (x, y) in enumerate(zip(mine, there)) if n not in skip)
        return base + at if same else None

    def branch(self, i):
        if i.imm_offset and (i.address + i.imm_offset) in self.relocs:
            r = self.ref(i.address + i.imm_offset, 0)
            if r.local is not None:
                if i.mnemonic == 'call':
                    return 'ext', f'@{self.own_addr + r.local:08X}'
                return 'local', r.local
            return 'ext', _key(r)
        return super().branch(i)

    def table_entry(self, off):
        if off not in self.relocs:
            return None
        return self.ref(off, struct.unpack_from('<I', self.code, off)[0]).local


def _key(r):
    if r.local is not None:
        return 'TAB'
    if r.addr is not None:
        return f'@{r.addr:08X}'
    return r.name


# ---------------------------------------------------------------- one instruction

def _value_key(side, r, size):
    """=N:hex of the N bytes a read of constant memory sees, or None."""
    data = None
    if r.data is not None:
        data = r.data[:size]
    elif r.addr is not None and side.constant(r.addr):
        try:
            data = side.read(r.addr, size)
        except ValueError:
            data = None
    if data is None or len(data) < size:
        return None
    return f'={size}:{data[::-1].hex()}'


FAMILY = {r: f for f, rs in (('eax', 'eax ax al ah'), ('ebx', 'ebx bx bl bh'), ('ecx', 'ecx cx cl ch'),
                              ('edx', 'edx dx dl dh'), ('esi', 'esi si'), ('edi', 'edi di'), ('ebp', 'ebp bp'))
          for r in rs.split()}


def _track(i, alias):
    """Keeps alias (register -> (register it was derived from at the segment's start, offset)) up to date
    after i: `lea R1, [R2 + k]` and `mov R1, R2` derive R1 from R2; any other write ends what it knew."""
    try:
        _, written = i.regs_access()
    except capstone.CsError:
        written = []
    written = {FAMILY.get(i.reg_name(r)) for r in written} - {None}
    derived = None
    ops = i.operands
    if len(ops) == 2 and ops[0].type == x86.X86_OP_REG and i.reg_name(ops[0].reg) in FAMILY:
        if i.mnemonic == 'lea' and ops[1].mem.base and not ops[1].mem.index and not ops[1].mem.segment:
            b = i.reg_name(ops[1].mem.base)
            if b in FAMILY:
                root, k = alias.get(b, (b, 0))
                derived = (root, k + ops[1].mem.disp)
        elif i.mnemonic == 'mov' and ops[1].type == x86.X86_OP_REG and ops[1].size == 4:
            b = i.reg_name(ops[1].reg)
            if b in FAMILY:
                derived = alias.get(b, (b, 0))
    for w in written:
        alias.pop(w, None)
        for r in [r for r, (root, _) in alias.items() if root == w and (derived is None or r != w)]:
            alias.pop(r)
    if derived is not None and derived[1]:
        alias[i.reg_name(ops[0].reg)] = derived


def normalise(side, off, alias=None):
    """(text, control, insn): text with registers as R (esp kept), stack offsets as S, references as keys.
    control: None, 'jmp', 'jcc', 'call', 'ret', 'table', 'indirect'. alias (see _track): a field reached
    through a register that `lea` moved along is written at its offset from the register it came from."""
    i = side.insn(off)
    if alias is None:
        alias = {}
    ops = []
    for op in i.operands:
        if op.type == x86.X86_OP_REG:
            r = i.reg_name(op.reg)
            ops.append(r if r == 'esp' else ('R' if op.size == 4 else f'R{op.size}'))
        elif op.type == x86.X86_OP_IMM:
            if i.mnemonic.startswith(('j', 'call', 'loop')):
                ops.append('L')
                continue
            r = side.ref(off + i.imm_offset, op.imm) if i.imm_offset else side.number(op.imm)
            ops.append(_key(r) if r is not None else _signed(op.imm))
        elif op.type == x86.X86_OP_MEM:
            m = op.mem
            base = i.reg_name(m.base) if m.base else None
            index = i.reg_name(m.index) if m.index else None
            seg = i.reg_name(m.segment) if m.segment else None
            r = side.ref(off + i.disp_offset, m.disp) if i.disp_offset else None
            if r is not None and not base and not index and i.mnemonic != 'lea' and not (op.access & AC_WRITE):
                v = _value_key(side, r, op.size)
                if v is not None:
                    ops.append(v)
                    continue
            shift = alias.get(base, (None, 0))[1] if base and r is None and not index else 0
            stack = base == 'esp' or (base == 'ebp' and side.ebp_frame())
            parts = []
            if base:
                parts.append(base if stack else 'R')
            if index:
                parts.append(f'R*{m.scale}')
            if stack:
                parts.append('S')
            elif r is not None:
                parts.append(_key(r))
            elif m.disp + shift or not parts:
                parts.append(_signed(m.disp + shift))
            ops.append(f'{op.size}:{seg + ":" if seg else ""}[{"+".join(parts)}]')
    _track(i, alias)
    mn = i.mnemonic
    control = None
    if mn == 'jmp':
        control = 'jmp' if i.operands[0].type == x86.X86_OP_IMM else (
            'table' if i.operands[0].type == x86.X86_OP_MEM and i.operands[0].mem.index else 'indirect')
    elif mn.startswith(('j', 'loop')):
        control = 'jcc'
    elif mn == 'call':
        control = 'call'
    elif mn in ('ret', 'retn', 'iret'):
        control = 'ret'
    return (mn + ' ' + ', '.join(ops)).strip(), control, i


# ---------------------------------------------------------------- segments

Segment = collections.namedtuple('Segment', 'texts offs end')


_KEEPS_FLAGS = ('mov', 'lea', 'push', 'pop', 'movzx', 'movsx', 'nop', 'xchg')


def _fpu_test(side, offs, mn):
    """(index in offs of the flag-setting instruction, outcome set) for a jcc that tests the x87 condition
    bits in ah (instructions that leave the flags alone may stand between), or None."""
    k = len(offs) - 1
    while k >= 0:
        i = side.insn(offs[k])
        if i.mnemonic in _KEEPS_FLAGS or (i.mnemonic.startswith('f') and i.mnemonic != 'fnstsw'):
            k -= 1
            continue
        break
    if k < 0:
        return None
    last = side.insn(offs[k])
    regs = [last.reg_name(o.reg) for o in last.operands if o.type == x86.X86_OP_REG]
    if regs != ['ah'] or last.operands[1].type != x86.X86_OP_IMM:
        return None
    if last.mnemonic == 'test':
        got = fpu_outcomes(mn, last.operands[1].imm & 0xFF)
        return (k, got) if got is not None else None
    if last.mnemonic == 'cmp' and k >= 1:
        prev = side.insn(offs[k - 1])
        if prev.mnemonic == 'and' and prev.operands[1].type == x86.X86_OP_IMM \
                and [prev.reg_name(o.reg) for o in prev.operands if o.type == x86.X86_OP_REG] == ['ah']:
            got = fpu_outcomes(mn, prev.operands[1].imm & 0xFF, last.operands[1].imm & 0xFF)
            return (k, got) if got is not None else None
    return None


def segment(side, off, lastcmp):
    """Straight-line run from off through the next control instruction, unconditional jumps followed.
    end: ('next', off) after a call, ('ret', text), ('jcc', mn, taken, fallthrough, fpu), ('table', [offs]),
    ('tail', key), ('loop', off), ('indirect', text)."""
    texts, offs, seen, alias = [], [], set(), {}
    while True:
        if off in seen:
            return Segment(texts, offs, ('loop',)), lastcmp
        seen.add(off)
        text, control, i = normalise(side, off, alias)
        if control == 'jmp':
            kind, where = side.branch(i)
            if kind == 'ext':
                return Segment(texts, offs, ('tail', where)), lastcmp
            off = where
            continue
        offs.append(off)
        if control is None:
            if i.mnemonic == 'cmp' and i.operands[1].type == x86.X86_OP_IMM:
                lastcmp = i.operands[1].imm
            texts.append(text)
            off += i.size
            continue
        if control == 'call':
            if i.operands[0].type == x86.X86_OP_IMM:
                text = 'call ' + side.branch(i)[1]
            texts.append(text)
            return Segment(texts, offs, ('next', off + i.size)), lastcmp
        if control == 'ret':
            texts.append(text)
            return Segment(texts, offs, ('ret', text)), lastcmp
        if control == 'indirect':
            texts.append(text)
            return Segment(texts, offs, ('indirect', text)), lastcmp
        if control == 'jcc':
            kind, where = side.branch(i)
            fpu = _fpu_test(side, offs[:-1], i.mnemonic)
            if fpu is not None:
                k, fpu = fpu
                if texts[k].startswith('test'):
                    texts[k] = 'test R1, <fpu>'
            taken = where if kind == 'local' else ('exit', where)
            return Segment(texts, offs, ('jcc', i.mnemonic, taken, off + i.size, fpu)), lastcmp
        if control == 'table':
            return Segment(texts, offs, ('table', table(side, i, offs[:-1], lastcmp))), lastcmp


def table(side, i, before, bound):
    """The function offsets a `jmp [R*4 + T]` sends case 0, 1, ... to (through a byte table when the index
    comes from `movzx R, byte ptr [R + T2]`)."""
    m = i.operands[0].mem
    t = side.ref(i.address - side.base + i.disp_offset, m.disp)
    if t is None or t.local is None:
        return []
    btab = None
    for p in reversed(before[-6:]):
        pi = side.insn(p)
        if pi.mnemonic == 'movzx' and pi.operands[1].type == x86.X86_OP_MEM and pi.disp_offset:
            b = side.ref(p + pi.disp_offset, pi.operands[1].mem.disp)
            if b is not None and b.local is not None:
                btab = b.local
                break
        if pi.mnemonic == 'cmp' and pi.operands[1].type == x86.X86_OP_IMM:
            bound = pi.operands[1].imm
            break
    n = bound + 1 if bound is not None and 0 <= bound < MAX_TABLE else None
    if btab is not None and n is not None:
        out = []
        for k in range(n):
            j = side.byte_at(btab + k)
            out.append(side.table_entry(t.local + 4 * j) if j is not None else None)
        return out
    out = []
    for k in range(n if n is not None else MAX_TABLE):
        at = t.local + 4 * k
        e = side.table_entry(at)
        if n is None and (e is None or (k and at in side._cache)):
            break                         # no bound: the table ends where its entries stop or code starts
        out.append(e)
    return out


# ---------------------------------------------------------------- the walk

def _is_constant_move(text):
    mn, _, ops = text.partition(' ')
    last = ops.rsplit(', ', 1)[-1]
    return text == 'xor R, R' or (mn in ('mov', 'push') and (last[:1].isdigit() or last[:2] == '-0'))


def _select(side, seg):
    """A branch whose two arms differ only in the constant they put somewhere and then meet (the branch
    form of `c ? 1 : 0`): the segment through the join, the arms written as one `<select>`; else None."""
    _, _, taken, fall, _ = seg.end
    if not isinstance(taken, int):
        return None
    try:
        a, _ = segment(side, taken, None)
        b, _ = segment(side, fall, None)
    except Unreadable:
        return None
    if a.end != b.end or len(a.texts) != len(b.texts) or a.end[0] == 'jcc':
        return None
    texts = []
    for x, y in zip(a.texts, b.texts):
        if x != y:
            if not (_is_constant_move(x) and _is_constant_move(y)):
                return None
            x = '<select>'
        texts.append(x)
    return Segment(seg.texts + texts, seg.offs + b.offs, b.end)


Diff = collections.namedtuple('Diff', 'kind path ro oo retail ours roffs ooffs')


def _outcomes(s):
    return ','.join(k for k in ('lt', 'eq', 'gt', 'un') if k in s) or 'never'


def walk(R, O):
    """(pairs walked, [Diff], {retail offset: text}, {our offset: text})."""
    diffs, seen = [], set()
    all_r, all_o = {}, {}
    work = [(0, 0, 'entry', None, None)]
    while work:
        ro, oo, path, rc, oc = work.pop()
        if ro is None or oo is None or isinstance(ro, tuple) or isinstance(oo, tuple):
            if ro != oo:
                diffs.append(Diff('control', path, 0, 0, [f'goes to {ro}'], [f'goes to {oo}'], [], []))
            continue
        if (ro, oo) in seen:
            continue
        seen.add((ro, oo))
        try:
            rs, rc = segment(R, ro, rc)
            os_, oc = segment(O, oo, oc)
        except Unreadable as e:
            diffs.append(Diff('control', path, ro, oo, [str(e)], [], [], []))
            continue
        all_r.update(zip(rs.offs, rs.texts))
        all_o.update(zip(os_.offs, os_.texts))
        if rs.texts != os_.texts:
            diffs.append(Diff('segment', path, ro, oo, rs.texts, os_.texts, rs.offs, os_.offs))
        rk, ok = rs.end[0], os_.end[0]
        if rk != ok and 'jcc' in (rk, ok):
            # a value chosen by a branch on one side (`jg; push 0 / push 1`) and by setcc on the other
            side, seg = (R, rs) if rk == 'jcc' else (O, os_)
            merged = _select(side, seg)
            if merged is not None:
                if side is R:
                    rs = merged
                    all_r.update(zip(rs.offs, rs.texts))
                else:
                    os_ = merged
                    all_o.update(zip(os_.offs, os_.texts))
                diffs.append(Diff('segment', path, ro, oo, rs.texts, os_.texts, rs.offs, os_.offs))
                rk, ok = rs.end[0], os_.end[0]
        if rk != ok:
            diffs.append(Diff('control', path, ro, oo, [str(rs.end)], [str(os_.end)], rs.offs, os_.offs))
            continue
        if rk == 'next':
            work.append((rs.end[1], os_.end[1], path, rc, oc))
        elif rk == 'jcc':
            _, rm, rt, rf, rfpu = rs.end
            _, om, ot, of, ofpu = os_.end
            same, note = None, None
            if rfpu is not None and ofpu is not None:
                if rfpu == ofpu:
                    same = True
                elif rfpu == OUTCOMES - ofpu:
                    same = False
                elif rfpu & ORDERED == ofpu & ORDERED:
                    same, note = True, (rfpu, ofpu)
                elif rfpu & ORDERED == (OUTCOMES - ofpu) & ORDERED:
                    same, note = False, (rfpu, OUTCOMES - ofpu)
            elif rm == om:
                same = True
            elif INVERSE.get(rm) == om:
                same = False
            if note is not None:
                a, b = note
                diffs.append(Diff('nan', path, ro, oo, [f'{rm}: retail takes its branch for {_outcomes(a)}'],
                                  [f'{om}: ours goes the same way for {_outcomes(b)}'], rs.offs, os_.offs))
            if same is None:
                diffs.append(Diff('jcc', path, ro, oo, [rm + (f' on {_outcomes(rfpu)}' if rfpu else '')],
                                  [om + (f' on {_outcomes(ofpu)}' if ofpu else '')], rs.offs, os_.offs))
                work.append((rf, of, path + '/f?', rc, oc))
                work.append((rt, ot, path + '/t?', rc, oc))
            elif same:
                work.append((rf, of, path + '/f', rc, oc))
                work.append((rt, ot, path + '/t', rc, oc))
            else:
                work.append((rf, ot, path + '/f', rc, oc))
                work.append((rt, of, path + '/t', rc, oc))
        elif rk == 'table':
            rt, ot = rs.end[1], os_.end[1]
            if len(rt) != len(ot) or not rt:
                diffs.append(Diff('table', path, ro, oo, [f'{len(rt)} cases'], [f'{len(ot)} cases'],
                                  rs.offs, os_.offs))
            for n, (a, b) in enumerate(zip(rt, ot)):
                work.append((a, b, f'{path}/case{n}', rc, oc))
        elif rk == 'tail' and rs.end[1] != os_.end[1]:
            diffs.append(Diff('tail', path, ro, oo, [rs.end[1]], [os_.end[1]], rs.offs, os_.offs))
        elif rk in ('ret', 'indirect') and rs.end[1] != os_.end[1]:
            diffs.append(Diff('control', path, ro, oo, [rs.end[1]], [os_.end[1]], rs.offs, os_.offs))
    return len(seen), diffs, all_r, all_o


# ---------------------------------------------------------------- tokens

def tokens(text):
    """The tokens of one normalised instruction that carry meaning (none for stack traffic)."""
    mn, _, ops = text.partition(' ')
    if 'esp' in ops or 'ebp' in ops or mn in ('push', 'pop') and ops in ('R', 'R2'):
        return []
    if mn == 'call':
        return ['call ' + ops]
    if mn in ('ret', 'retn'):
        return ['ret ' + ops] if ops else []
    out = []
    depth, cur, parts = 0, '', []
    for ch in ops:                                        # split on commas outside brackets
        if ch == '[':
            depth += 1
        elif ch == ']':
            depth -= 1
        if ch == ',' and not depth:
            parts.append(cur.strip())
            cur = ''
        else:
            cur += ch
    parts.append(cur.strip())
    for op in parts:
        if not op or op in ('L', 'TAB', 'R') or (op[0] == 'R' and op[1:].isdigit()) or 'fs:' in op \
                or op.startswith('st(') or op == '<fpu>':
            continue
        if ':[' in op:
            if mn == 'lea' and not any(c.isdigit() for c in op.split(':[', 1)[1].replace('R*', '')):
                continue                                  # lea R, [R+R*4]: index arithmetic, no field
            size, _, inner = op.partition(':[')
            inner = inner.rstrip(']')
            keep = [p for p in inner.split('+') if p not in ('R', 'S', 'TAB') and not p.startswith('R*')]
            out.append(f'{size}:[{"+".join(keep) or "0"}]')
        elif op[0] in '@=' or not (op[0].isdigit() or op[0] == '-'):
            out.append(op)
        elif op != '0x0':
            out.append('#' + op)
    return out


def one_sided(all_r, all_o):
    """(retail-only tokens, ours-only tokens), sorted."""
    r = {t for x in all_r.values() for t in tokens(x)}
    o = {t for x in all_o.values() for t in tokens(x)}
    return sorted(r - o), sorted(o - r)


def describe_value(t):
    """A value token with its float reading: =4:43360b61 (182.04445)."""
    size, _, h = t[1:].partition(':')
    fmt = {'4': '<f', '8': '<d'}.get(size)
    if fmt is None:
        return t
    raw = bytes.fromhex(h)[::-1]
    x = struct.unpack(fmt, raw)[0]
    for digits in range(6, 18):                     # the shortest spelling that reads back to the same bits
        text = f'{x:.{digits}g}'
        if struct.pack(fmt, float(text)) == raw:
            return f'{t} ({text})'
    return f'{t} ({x!r})'


# ---------------------------------------------------------------- the report

def _hidden(d, balance):
    """A segment that only reorders: its instructions (or those of its whole path) are the same multiset."""
    return not any(balance[d.path].values()) or collections.Counter(d.retail) == collections.Counter(d.ours)


def unbalanced(diffs):
    """One 'value' Diff per path whose differing segments, taken together, carry a token on one side only.
    A token counts as present once however often it occurs (a read-modify-write against a load, an
    operation and a store), and a token one side has on a path and the other side has on an enclosing or
    enclosed path is a value hoisted or sunk (a constant kept in a register), not a difference."""
    r_tok, o_tok, first = collections.defaultdict(set), collections.defaultdict(set), {}
    for d in diffs:
        if d.kind == 'segment':
            first.setdefault(d.path, d)
            r_tok[d.path].update(t for x in d.retail for t in tokens(x))
            o_tok[d.path].update(t for x in d.ours for t in tokens(x))
    only_r = {p: r_tok[p] - o_tok[p] for p in first}
    only_o = {p: o_tok[p] - r_tok[p] for p in first}

    def lineal(p, q):
        return q != p and (q.startswith(p + '/') or p.startswith(q + '/'))

    def other_arm(p, q):
        parent = p.rsplit('/', 1)[0]
        return '/' in p and q.startswith(parent + '/') and not (q == p or q.startswith(p + '/'))

    def excused(p, t, mine, other):
        # the other side has t on an enclosing or enclosed path (hoisted or sunk); or this side has t in
        # both arms of the branch above p and the other side has it in one of them (computed before the
        # branch on one side, in one arm on the other). One arm alone is not excused: an inverted test.
        # An occurrence the other side has on a path where this side has t too is that path's own and
        # accounts for nothing here: retail `add ebx, 0x20` in both arms against ours in one of them is a
        # dropped statement, not a hoist.
        if any(lineal(p, q) and t in other[q] for q in first):
            return True
        return (any(other_arm(p, q) and t in mine[q] for q in first)
                and any(other_arm(p, q) and t in other[q] and t not in mine[q] for q in first))

    out = []
    for p, d in first.items():
        r = sorted(t for t in only_r[p] if not excused(p, t, r_tok, o_tok))
        o = sorted(t for t in only_o[p] if not excused(p, t, o_tok, r_tok))
        if r or o:
            out.append(Diff('value', p, d.ro, d.oo, [' '.join(r) or '-'], [' '.join(o) or '-'], d.roffs, d.ooffs))
    return out


def compare(R, O):
    pairs, diffs, all_r, all_o = walk(R, O)
    only_r, only_o = one_sided(all_r, all_o)
    flagged = [d for d in diffs if d.kind != 'segment'] + unbalanced(diffs)
    return dict(pairs=pairs, diffs=diffs, only_retail=only_r, only_ours=only_o,
                flagged=flagged, all_retail=all_r, all_ours=all_o)


def report_lines(result, header, show_all=False, width=46):
    flagged, diffs = result['flagged'], result['diffs']
    only_r, only_o = result['only_retail'], result['only_ours']
    kinds = collections.Counter('value' if d.kind == 'value' else 'control' for d in flagged)
    lines = [f'{header}: {result["pairs"]} path pairs walked; {kinds["control"]} control/NaN difference(s), '
             f'{kinds["value"]} path(s) with a value on one side, '
             f'{len(only_r) + len(only_o)} token(s) on one side of the whole function']
    for d in sorted(flagged, key=lambda d: (d.ro, d.oo)):
        lines.append(f'{d.kind.upper():8} retail +{d.ro:#x}  ours +{d.oo:#x}  ({d.path})')
        lines.append(f'         retail: {"; ".join(d.retail)}')
        lines.append(f'         ours:   {"; ".join(d.ours)}')
    if only_r or only_o:
        lines.append('one-sided tokens (fields [off], immediates #, addresses @, constants =size:value):')
        lines.append('  retail only: ' + ' '.join(describe_value(t) if t[0] == '=' else t for t in only_r))
        lines.append('  ours only:   ' + ' '.join(describe_value(t) if t[0] == '=' else t for t in only_o))
    balance = collections.defaultdict(collections.Counter)
    for d in diffs:
        if d.kind == 'segment':
            balance[d.path].update(d.retail)
            balance[d.path].subtract(d.ours)
    shown = [d for d in diffs if d.kind == 'segment' and (show_all or not _hidden(d, balance))]
    hidden = sum(1 for d in diffs if d.kind == 'segment') - len(shown)
    if shown or hidden:
        lines.append(f'differing straight-line segments: {len(shown)} shown'
                     + (f', {hidden} that only reorder hidden (--all shows them)' if hidden else ''))
    for d in sorted(shown, key=lambda d: (d.ro, d.oo)):
        lines.append(f'=== retail +{d.ro:#x}  ours +{d.oo:#x}  ({d.path})')
        for k in range(max(len(d.retail), len(d.ours))):
            a = d.retail[k] if k < len(d.retail) else ''
            b = d.ours[k] if k < len(d.ours) else ''
            ra = f'{d.roffs[k]:04x}' if k < len(d.roffs) else '    '
            ob = f'{d.ooffs[k]:04x}' if k < len(d.ooffs) else '    '
            lines.append(f'{"  " if a == b else "!!"} {ra} {a:<{width}} | {ob} {b}')
    return lines


# ---------------------------------------------------------------- from a project

def constant_test(image, code_sections=()):
    """Whether an address is in memory nothing writes: a section without the XBE writable flag (0x1)."""
    def constant(va):
        s = image.section_at(va)
        if s is None:
            return False
        flags = getattr(s, 'flags', None)
        if flags is None:
            return s.name == '.rdata' or s.name in code_sections
        return not flags & 1
    return constant


def sides(project, matcher, unit, verdict):
    """The retail and our Side of a unit's Verdict (match.Matcher.compare)."""
    image = project.image
    obj = verdict.obj
    block = next(b for b in obj.functions() if b.name == verdict.primary)
    size = project.rows[unit.addr]['_size']
    floor, end = image.base, image.end
    constant = constant_test(image, getattr(project, 'code_sections', ()))
    R = Retail('retail', image.read(unit.addr, size), unit.addr, size, floor, end, image.read, constant)
    O = Ours(obj, block, unit.addr, lambda name: matcher.resolve(name, unit), verdict.placement,
             floor, end, image.read, constant)
    return R, O


def run(project, matcher, unit, verdict):
    if not verdict.primary or verdict.obj is None:
        raise ValueError('; '.join(verdict.problems) or 'no function to compare')
    R, O = sides(project, matcher, unit, verdict)
    return compare(R, O)


def main(argv=None):
    p = argparse.ArgumentParser(prog='xbx bisim', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('target', metavar='ADDR|UNIT.cpp', help="a function's address (its unit in the tree) or a unit file")
    p.add_argument('file', nargs='?', metavar='FILE', help='with ADDR: a variant file to check in place of the tree unit')
    p.add_argument('--all', action='store_true', help='also print the segments that only reorder')
    a = p.parse_args(argv)
    from .. import match, project as project_module, toolchain, units
    from ..toolchain import ToolError
    try:
        project = project_module.current()
        if os.path.isfile(a.target):
            path = a.target
            addr = project_module.unit_address(path)
            if addr is None:
                sys.exit(f'error: {path}: not a unit file name (func_XXXXXXXX.cpp)')
        else:
            addr = int(a.target, 16)
            path = a.file
            if path is None:
                path = next((project.unit_path(addr, t) for t in ('matched', 'nonmatching')
                             if os.path.exists(project.unit_path(addr, t))), None)
                if path is None:
                    sys.exit(f'error: no unit for {addr:08X} in the tree; give a file')
        with open(path, encoding='utf-8', errors='replace') as f:
            unit = units.parse(f.read(), path, addr)
        matcher = match.Matcher(project)
        verdict = match.check(project, toolchain.for_project(project), unit, source_path=path, matcher=matcher)
        if 'does not compile' in verdict.problems:
            sys.exit(f'error: {path} does not compile:\n{verdict.output}')
        result = run(project, matcher, unit, verdict)
    except (project_module.ProjectError, ToolError, ValueError) as e:
        sys.exit(f'error: {e}')
    header = f'bisim {addr:08X} {path}' + ('  (MATCH)' if verdict.ok else '')
    print('\n'.join(report_lines(result, header, a.all)))
    return 1 if result['flagged'] or result['only_retail'] or result['only_ours'] else 0


if __name__ == '__main__':
    sys.exit(main())
