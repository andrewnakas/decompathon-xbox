"""Measures link-time code generation (LTCG) in an XBE's .text.

    xbx ltcg-probe <default.xbe>

Counts the direct call targets whose first instructions read eax, ebx, esi or
edi (as data, not by saving them with push) before writing them. MSVC's
standard conventions (cdecl, stdcall, fastcall, thiscall) never pass
arguments in those registers; LTCG's custom conventions for internal
functions do.

Derived from tools/ltcg_probe.py of the halo2-decompiled project (GPL-3.0-or-later).
"""
import collections
import sys

from capstone import CS_ARCH_X86, CS_MODE_32, Cs
from capstone import x86

from .xbe import load

WATCH = {'eax', 'ebx', 'esi', 'edi'}
PARTS = {'al': 'eax', 'ah': 'eax', 'ax': 'eax', 'bl': 'ebx', 'bh': 'ebx', 'bx': 'ebx',
         'si': 'esi', 'di': 'edi'}


def overwrites(mnemonic, ops):
    """An instruction that names its register as a source but whose result does
    not depend on it: xor/sub r, r (0), sbb r, r (0 or -1 from the carry flag),
    or r, -1 and and r, 0."""
    if len(ops) != 2 or ops[0].type != x86.X86_OP_REG:
        return False
    if ops[1].type == x86.X86_OP_REG:
        return mnemonic in ('xor', 'sub', 'sbb') and ops[0].reg == ops[1].reg
    if ops[1].type == x86.X86_OP_IMM:
        imm = ops[1].imm & 0xFFFFFFFF
        return (mnemonic, imm) in (('or', 0xFFFFFFFF), ('and', 0))
    return False


def entry_register_args(md, code, va):
    """The watched registers the function at va reads before writing."""
    written = set()
    for n, ins in enumerate(md.disasm(code, va)):
        if (n >= 40 or ins.id == 0  # data, not an instruction
                or ins.mnemonic in ('ret', 'call') or ins.mnemonic.startswith('j')):
            break
        read, write = ({PARTS.get(name, name) for name in map(md.reg_name, regs)} for regs in ins.regs_access())
        ops = ins.operands
        if ins.mnemonic == 'mov' and len(ops) == 2 and ops[0].type == ops[1].type == x86.X86_OP_REG \
                and ops[0].reg == ops[1].reg:
            continue                    # mov edi, edi: a two-byte no-op (padding), neither a read nor a write
        if ins.mnemonic == 'lea' and len(ops) == 2 and ops[0].type == x86.X86_OP_REG \
                and ops[1].type == x86.X86_OP_MEM and ops[1].mem.base == ops[0].reg \
                and ops[1].mem.index == 0 and ops[1].mem.disp == 0:
            continue                    # lea ebx, [ebx]: alignment padding, neither a read nor a write
        if ins.mnemonic == 'push' or overwrites(ins.mnemonic, ops):
            read = set()
        used = (read & WATCH) - written
        if used:
            return used
        written |= write
    return set()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        sys.exit('usage: xbx ltcg-probe <default.xbe>')
    xbe = load(argv[0])
    text = xbe.section('.text')
    code = xbe.section_bytes(text)
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    md.detail = True
    md.skipdata = True

    # the sweep needs no operand detail, and is much faster without it
    targets = set()
    for _, _, mnemonic, op_str in md.disasm_lite(code, text.va):
        if mnemonic == 'call' and op_str.startswith('0x'):
            t = int(op_str, 16)
            if text.va <= t < text.va + text.vsize:
                targets.add(t)

    examples = collections.defaultdict(list)
    users = 0
    for t in sorted(targets):
        off = t - text.va
        used = entry_register_args(md, code[off:off + 200], t)
        users += bool(used)
        for r in used:
            examples[r].append(t)
    print(f'direct call targets in .text: {len(targets)}')
    # no direct calls (none, or only indirect) is 0%, not a divide by zero
    pct = 100 * users / len(targets) if targets else 0
    print(f'reading eax/ebx/esi/edi at entry: {users} ({pct:.1f}%)')
    for r, ts in sorted(examples.items(), key=lambda item: len(item[1]), reverse=True):
        print(f'  {r}: {len(ts)}, e.g. {", ".join(hex(v) for v in ts[:3])}')


if __name__ == '__main__':
    main()
