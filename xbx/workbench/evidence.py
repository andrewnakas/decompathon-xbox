"""Retail's evidence outside a function's body.

The strategies here are the ones that matched functions on another Xbox
project after every spelling inside the body had been tried: about half of its
late matches needed an edit outside the function. Each reads something retail
shows plainly and the body's diff does not:

  call_sites()   how every retail caller sets up a callee's arguments: the
                 callee's parameter order, which arguments are narrow, floats,
                 out-pointers or `this`, and who pops the stack.
  call_set()     the call targets of retail's function against ours: a callee
                 retail inlined where ours calls it, or calls where ours
                 inlined it, and how many differing instructions sit around
                 each call (a wrong callee prototype shows up there first).
  frame_cells()  every stack cell retail and ours use, paired through the
                 aligned listing: which locals the frame packer put in another
                 order, and their access sizes and counts.
  global_blocks() globals that one side reaches through a base register
                 (`mov r, offset g; mov [r+8], ...`), which a block of separate
                 globals cannot produce: retail's source had one struct there.

Everything works on bytes and addresses only (no compiler, no project); the
commands in workbench/cli.py feed them from a Verdict and the function table.
"""
import collections, re
import capstone
from capstone import x86

MD = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
MD.detail = True

ARG_REGS = ('ecx', 'edx', 'eax', 'ebx', 'esi', 'edi')
_FAMILY = {'al': 'eax', 'ah': 'eax', 'ax': 'eax', 'bl': 'ebx', 'bh': 'ebx', 'bx': 'ebx', 'cl': 'ecx',
           'ch': 'ecx', 'cx': 'ecx', 'dl': 'edx', 'dh': 'edx', 'dx': 'edx', 'si': 'esi', 'di': 'edi',
           'bp': 'ebp', 'sp': 'esp'}
_SIZE = {1: 'byte', 2: 'word', 4: 'dword', 8: 'qword', 10: 'tbyte', 16: 'oword'}


def family(reg):
    return _FAMILY.get(reg, reg)


def raw(data, base):
    """Capstone instructions (with operand detail) of data loaded at base."""
    return list(MD.disasm(bytes(data), base))


def _mem(i):
    """The memory operands of an instruction as (base, index, scale, disp, size)."""
    out = []
    for op in i.operands:
        if op.type == x86.X86_OP_MEM:
            m = op.mem
            out.append((i.reg_name(m.base) if m.base else None, i.reg_name(m.index) if m.index else None,
                        m.scale, m.disp, op.size))
    return out


def _imm(i):
    return [op.imm & 0xFFFFFFFF for op in i.operands if op.type == x86.X86_OP_IMM]


def _written(i):
    """Registers (32-bit families) an instruction writes."""
    try:
        _, w = i.regs_access()
    except capstone.CsError:
        return set()
    return {family(i.reg_name(r)) for r in w}


def direct_target(i):
    """The target of a direct call or jump, else None."""
    if i.mnemonic.startswith(('call', 'j')) and len(i.operands) == 1 and i.operands[0].type == x86.X86_OP_IMM:
        return i.operands[0].imm & 0xFFFFFFFF
    return None


# ------------------------------------------------------------------ the stack pointer

def pops(data, base):
    """Bytes a function pops on return (`ret N`), from its first ret; 0 for a plain ret, None if none found."""
    for i in raw(data, base):
        if i.mnemonic == 'ret':
            return _imm(i)[0] if _imm(i) else 0
    return None


def track_esp(ins, callee_pops=None):
    """{instruction address: (esp delta, ebp delta or None)} before each instruction: deltas are relative
    to esp at entry (0 = the return address, arguments at +4 and up, locals below 0).

    callee_pops(target) -> bytes a direct call's target pops (None: unknown). An unknown or indirect call
    pops what was pushed since the previous call unless the caller cleans up with `add esp, N` right after.
    Follows branches; code reached only through a jump table starts with the state at the indirect jump."""
    at = {i.address: k for k, i in enumerate(ins)}
    state = {}
    switch = []
    called = [False]

    def run(k, st):
        work = [(k, st)]
        while work:
            k, st = work.pop()
            while k < len(ins):
                i = ins[k]
                if i.address in state:
                    break
                esp, ebp, pending, framed = st
                saving = not called[0]
                state[i.address] = (esp, ebp)
                m, ops = i.mnemonic, i.op_str
                nxt = ins[k + 1] if k + 1 < len(ins) else None
                if m in ('push', 'pushfd'):
                    esp -= 4
                    if not (saving and ops in ('ebx', 'esi', 'edi', 'ebp')):
                        pending += 4              # an argument (before the first call: not a register save)
                elif m == 'pushal':
                    esp -= 32
                elif m in ('pop', 'popfd'):
                    esp += 4; pending = max(0, pending - 4)
                    if ops == 'ebp':
                        ebp = None
                elif m == 'popal':
                    esp += 32
                elif m in ('sub', 'add') and ops.startswith('esp, ') and _imm(i):
                    n = _imm(i)[0]
                    n = n - (1 << 32) if n & 0x80000000 else n
                    if m == 'sub':
                        esp -= n
                        if framed:
                            pending += n          # room for a float or struct argument
                        framed = True
                    else:
                        esp += n; pending = max(0, pending - n)
                elif m == 'mov' and ops == 'ebp, esp':
                    ebp = esp
                elif m == 'mov' and ops == 'esp, ebp' and ebp is not None:
                    esp = ebp
                elif m == 'leave' and ebp is not None:
                    esp = ebp + 4; ebp = None
                elif m == 'lea' and ops.startswith('esp, ') and _mem(i) and _mem(i)[0][0] == 'ebp' \
                        and ebp is not None:
                    esp = ebp + _mem(i)[0][3]
                elif m == 'call':
                    framed = True
                    called[0] = True
                    t = direct_target(i)
                    n = callee_pops(t) if (t is not None and callee_pops) else None
                    if n is None:
                        cleans = nxt is not None and nxt.mnemonic == 'add' and nxt.op_str.startswith('esp, ')
                        n = 0 if cleans else pending
                    esp += n; pending = 0
                elif m == 'ret':
                    break
                if m.startswith('j'):
                    t = direct_target(i)
                    if t is None:                 # a jump table: its cases start with this state
                        switch.append((esp, ebp, pending, framed))
                        break
                    if t in at:
                        work.append((at[t], (esp, ebp, pending, framed)))
                    if m == 'jmp':
                        break
                st = (esp, ebp, pending, framed)
                k += 1

    if ins:
        run(0, (0, None, 0, False))
    k = 0
    while switch and k < len(ins):               # code reached only through a jump table
        if ins[k].address not in state:
            run(k, switch[-1])
        k += 1
    return state


def cells(ins, state):
    """{instruction address: [(cell, size)]}: the stack cells each instruction touches, as offsets from
    esp at entry (negative = locals; the return address is 0)."""
    out = {}
    for i in ins:
        st = state.get(i.address)
        if st is None:
            continue
        esp, ebp = st
        found = []
        for base, index, scale, disp, size in _mem(i):
            if index is not None:
                continue
            if base == 'esp':
                found.append((esp + disp, size))
            elif base == 'ebp' and ebp is not None:
                found.append((ebp + disp, size))
        if found:
            out[i.address] = found
    return out


def cell_name(c):
    if c > 0:
        return f'arg+{c:#x}'
    return f'-{-c:#x}' if c < 0 else 'ret'


def frame_cells(x, y, ops, x_pops=None, y_pops=None):
    """Stack cells of retail (x) and ours (y), raw instruction lists aligned by ops (difflib opcodes over
    the same instructions). Returns dict(pairs=[(retail cell, ours cell, size, retail refs, ours refs,
    votes)], shift=most common ours-minus-retail offset of the locals, retail_only, ours_only, swaps)."""
    sx, sy = track_esp(x, x_pops), track_esp(y, y_pops)
    cx, cy = cells(x, sx), cells(y, sy)
    refs_x, refs_y = collections.Counter(), collections.Counter()
    size_x = {}
    for v in cx.values():
        for c, s in v:
            refs_x[c] += 1; size_x[c] = max(size_x.get(c, 0), s)
    for v in cy.values():
        for c, s in v:
            refs_y[c] += 1
    votes = collections.Counter()
    for op, i1, i2, j1, j2 in ops:
        if op == 'equal' or (op == 'replace' and i2 - i1 == j2 - j1):
            for a, b in zip(x[i1:i2], y[j1:j2]):
                ca, cb = cx.get(a.address, []), cy.get(b.address, [])
                if len(ca) == len(cb):
                    for (p, _), (q, _) in zip(ca, cb):
                        votes[p, q] += 1
    best = {}
    for (p, q), n in votes.most_common():
        best.setdefault(p, (q, n))
    shifts = collections.Counter()
    for p, (q, n) in best.items():
        if p < 0:
            shifts[q - p] += n
    shift = min(shifts, key=lambda s: (-shifts[s], abs(s))) if shifts else 0
    pairs = sorted(((p, q, size_x.get(p, 0), refs_x[p], refs_y[q], n) for p, (q, n) in best.items()),
                   key=lambda r: r[0])
    taken = {q for _, (q, _) in best.items()}
    swaps = []                                   # p and p2 exchanged: each sits where the other does, one shift apart
    local = {p: q for p, (q, _) in best.items() if p < 0}
    for p, q in local.items():
        for p2, q2 in local.items():
            if p < p2 and q != q2 and q - p2 == q2 - p and q - p != q2 - p2:
                swaps.append((p, p2))
    return dict(pairs=pairs, shift=shift, swaps=swaps,
                retail_only=sorted(c for c in refs_x if c not in best),
                ours_only=sorted(c for c in refs_y if c not in taken))


# ------------------------------------------------------------------ call sites

def _describe_def(i, floor, in_image):
    """What a register's last definition says about the value it holds."""
    if i is None:
        return 'a value from before (a parameter or a long-lived register)'
    m = i.mnemonic
    mem = _mem(i)
    if m == 'lea' and mem:
        base, index, _, disp, _ = mem[0]
        if base in ('esp', 'ebp'):
            return 'address of a local'
        if base is None and disp & 0xFFFFFFFF >= floor:
            return f'address {disp & 0xFFFFFFFF:#x}'
        return f'address of a member (+{disp:#x})' if base else 'computed address'
    if m in ('movzx', 'movsx') and mem:
        return f"{'unsigned' if m == 'movzx' else 'signed'} {_SIZE.get(mem[0][4], '?')} (a narrow parameter)"
    if m in ('movzx', 'movsx'):
        return f"{'unsigned' if m == 'movzx' else 'signed'} narrow value (a narrow parameter)"
    if m == 'xor' and i.op_str.split(', ')[0] == i.op_str.split(', ')[-1]:
        return 'constant 0'
    if m == 'mov' and _imm(i):
        return _describe_imm(_imm(i)[0], floor, in_image)
    if m == 'mov' and mem:
        base, index, _, disp, size = mem[0]
        if base in ('esp', 'ebp'):
            return 'a stack value (local or the caller\'s own argument)'
        if base is None:
            return f'global at {disp & 0xFFFFFFFF:#x}'
        return f'member +{disp:#x} of a pointer'
    if m == 'call':
        return 'return value of a call'
    if m.startswith('set'):
        return 'bool from a compare'
    return f'computed ({m})'


def _describe_imm(v, floor, in_image):
    if v >= floor and in_image(v):
        return f'address {v:#x}'
    if v == 0:
        return 'constant 0'
    e = (v >> 23) & 0xFF
    if v > 0x00FFFFFF and 0x60 <= e <= 0xA0:
        import struct
        f = struct.unpack('<f', struct.pack('<I', v))[0]
        return f'constant {v:#x} (float {f:g}?)'
    return f'constant {v - (1 << 32) if v & 0x80000000 else v}'


def _prologue(i):
    """An instruction of a function's opening sequence: saving callee-saved registers, setting up ebp,
    reserving or aligning the frame."""
    if i.mnemonic == 'push' and i.op_str in ('ebp', 'ebx', 'esi', 'edi'):
        return True
    if i.mnemonic == 'mov' and i.op_str == 'ebp, esp':
        return True
    return i.mnemonic in ('sub', 'and') and i.op_str.startswith('esp, ')


def call_args(ins, call_addr, floor, in_image=lambda v: False):
    """The argument setup of the call at call_addr in a decoded caller: (stack args first to last,
    register setups {reg: description}, caller cleans up N bytes or 0). Each stack argument is a
    description. Straight-line view back to the previous call or branch target."""
    k = next(n for n, i in enumerate(ins) if i.address == call_addr)
    start = k
    while start > 0 and ins[start - 1].mnemonic != 'call' and k - start < 40:
        start -= 1
    if start == 0:                                   # the first call: skip the prologue
        while start < k and _prologue(ins[start]):
            start += 1
    lastdef = {}
    pushes = []
    regs = {}
    for i in ins[start:k]:
        m = i.mnemonic
        if m == 'push':
            op = i.operands[0]
            if op.type == x86.X86_OP_IMM:
                pushes.append(_describe_imm(op.imm & 0xFFFFFFFF, floor, in_image))
            elif op.type == x86.X86_OP_REG:
                r = family(i.reg_name(op.reg))
                pushes.append(_describe_def(lastdef.get(r), floor, in_image))
            else:
                base, index, _, disp, size = _mem(i)[0]
                if base is None:
                    pushes.append(f'value of the global at {disp & 0xFFFFFFFF:#x}')
                elif base in ('esp', 'ebp'):
                    pushes.append("a stack value (local or the caller's own argument)")
                else:
                    pushes.append(f'member +{disp:#x} of a pointer')
            continue
        if m == 'sub' and i.op_str.startswith('esp, ') and _imm(i):
            pushes.append(f'{_imm(i)[0]}-byte slot (filled below)')
            continue
        if m.startswith(('fstp', 'movss', 'movsd', 'movq')) and _mem(i) and _mem(i)[0][0] == 'esp' \
                and _mem(i)[0][3] == 0 and pushes:
            size = _mem(i)[0][4]
            pushes[-1] = 'float' if size == 4 else ('double' if size == 8 else f'{size}-byte value')
            continue
        for r in _written(i):
            lastdef[r] = i
    for r in ARG_REGS:
        if r in lastdef:
            regs[r] = _describe_def(lastdef[r], floor, in_image)
    nxt = ins[k + 1] if k + 1 < len(ins) else None
    cleans = _imm(nxt)[0] if (nxt is not None and nxt.mnemonic == 'add' and nxt.op_str.startswith('esp, ')
                              and _imm(nxt)) else 0
    return list(reversed(pushes)), regs, cleans


def call_sites(callers, callee, floor, in_image=lambda v: False):
    """callers: {caller address: (bytes, base)}. Every direct call of callee in them, with its setup:
    [(caller, call address, stack args, register setups, caller cleanup)]."""
    out = []
    for caller, (data, base) in sorted(callers.items()):
        ins = raw(data, base)
        for i in ins:
            if i.mnemonic == 'call' and direct_target(i) == callee:
                args, regs, cleans = call_args(ins, i.address, floor, in_image)
                out.append((caller, i.address, args, regs, cleans))
    return out


def _kind(desc):
    """A coarse class of an argument description, for the per-slot summary."""
    for key in ('float', 'double', 'narrow', 'address of a local', 'address of a member', 'address 0x',
                'constant', 'bool', 'return value', 'global', 'member', 'stack value'):
        if key in desc:
            return key.replace('address 0x', 'address of a global')
    return 'value'


def summarise_sites(sites, callee_pops=None):
    """Per-slot consensus over the call sites: [(slot, Counter of kinds)], register usage, verdict lines."""
    slots = collections.defaultdict(collections.Counter)
    regs = collections.defaultdict(collections.Counter)
    counts = collections.Counter()
    cleanups = collections.Counter()
    for _, _, args, r, cleans in sites:
        counts[len(args)] += 1
        cleanups[cleans] += 1
        for n, a in enumerate(args):
            slots[n][_kind(a)] += 1
        for name, d in r.items():
            regs[name][_kind(d)] += 1
    lines = []
    if sites:
        nargs = counts.most_common(1)[0][0]
        if callee_pops:
            lines.append(f'the callee pops {callee_pops} bytes on return: {callee_pops // 4} stack argument(s), '
                         '__stdcall or __thiscall (a member function takes `this` in ecx)')
        elif cleanups and cleanups.most_common(1)[0][0]:
            lines.append(f'callers clean up {cleanups.most_common(1)[0][0]} bytes after the call: __cdecl')
        if len(counts) > 1:
            lines.append('callers push different numbers of arguments: ' +
                         ', '.join(f'{k} at {n} site(s)' for k, n in sorted(counts.items())) +
                         ' (variadic, or some pushes belong to an earlier statement)')
        for n in range(nargs):
            c = slots[n]
            top, k = c.most_common(1)[0]
            if top == 'narrow' and k == sum(c.values()):
                lines.append(f'argument {n + 1} is widened from a byte or short at every site: a narrow '
                             'parameter (bool, char, short)')
            if top in ('float', 'double') and k == sum(c.values()):
                lines.append(f'argument {n + 1} is a {top} at every site')
            if top == 'address of a local' and k == sum(c.values()):
                lines.append(f'argument {n + 1} is a local\'s address at every site: an out-parameter '
                             'or a struct passed by pointer')
        if 'ecx' in regs:
            lines.append('ecx is set before every call' if sum(regs['ecx'].values()) == len(sites) else
                         f"ecx is set before {sum(regs['ecx'].values())} of {len(sites)} calls")
    return slots, regs, lines


# ------------------------------------------------------------------ call sets

UNRESOLVED = 'unresolved'     # the target of a call whose relocation the match could not resolve


class Indirect(collections.namedtuple('Indirect', 'kind value')):
    """The target of an indirect call, as precise as the instruction tells it:
    ('slot', d)   call [reg+d]: a virtual call through vtable slot d (or a function pointer member at d)
    ('global', a) call [a]: a function pointer in a global (an import, or a hook)
    ('table', a)  call [reg*n+a]: an entry of the function pointer table at a
    ('local', 0)  call [esp+d] or [ebp+d]: a function pointer in a local
    ('reg', 0)    call reg: a function pointer already in a register"""
    __slots__ = ()

    def __str__(self):
        if self.kind == 'slot':
            return f'[slot {self.value:+#x}]'
        if self.kind in ('global', 'table'):
            return f'[{self.kind} {self.value:#x}]'
        return f'[{self.kind}]'


def indirect(i):
    """The Indirect target of an indirect call instruction."""
    m = _mem(i)
    if not m:
        return Indirect('reg', 0)
    base, index, scale, disp, _ = m[0]
    disp &= 0xFFFFFFFF
    if base in ('esp', 'ebp'):
        return Indirect('local', 0)
    if index:
        return Indirect('table', disp)
    if base:
        return Indirect('slot', disp)
    return Indirect('global', disp)


def calls(ins):
    """[(index, target)] of calls: the address of a direct call, UNRESOLVED for a call to the next
    instruction (ours, when the object's relocation names a symbol with no address), an Indirect for
    an indirect call (vtable slots and pointer globals counted apart)."""
    out = []
    for k, i in enumerate(ins):
        if i.mnemonic == 'call':
            t = direct_target(i)
            out.append((k, call_target(i)))
    return out


def call_target(i):
    """What calls() keys a call instruction on."""
    t = direct_target(i)
    if t is None:
        return indirect(i)
    return UNRESOLVED if t == i.address + i.size else t


def call_set(x, y, ops, window=8, is_code=None):
    """Call targets of retail (x) against ours (y): {target: dict(retail=n, ours=n, blame=differing
    retail instructions within `window` before and after any of retail's calls of it, each counted once,
    setup='order' when the arguments of a paired call are the same values pushed in another order,
    'schedule' when the instructions setting it up are retail's in another order but the arguments go
    in the same order, 'differs' otherwise)}. is_code(address): when given, a direct call whose target
    fails it is skipped: bytes of a switch table after the code that decode as a call."""
    differing = differing_retail(ops)
    pair = {}
    for op, i1, i2, j1, j2 in ops:
        if op == 'equal' or (op == 'replace' and i2 - i1 == j2 - j1):
            for d in range(i2 - i1):
                pair[i1 + d] = j1 + d
    out = collections.defaultdict(lambda: dict(retail=0, ours=0, blame=0, setup=''))
    near = collections.defaultdict(set)
    def real(side):
        return [(k, t) for k, t in calls(side) if is_code is None or not isinstance(t, int) or is_code(t)]

    for k, t in real(x):
        e = out[t]
        e['retail'] += 1
        near[t].update(n for n in range(max(0, k - window), min(len(x), k + window + 1)) if n in differing)
        j = pair.get(k)
        if j is not None and y[j].mnemonic == 'call' and call_target(y[j]) == t:
            a = _setup(x, k)
            b = _setup(y, j)
            if a == b:
                continue
            if sorted(a) == sorted(b):
                va, vb = _arg_values(x, k), _arg_values(y, j)
                setup = 'order' if va != vb and sorted(va) == sorted(vb) else 'schedule'
            else:
                setup = 'differs'
            rank = ('', 'schedule', 'differs', 'order')
            if rank.index(setup) > rank.index(e['setup']):
                e['setup'] = setup
    for t, ks in near.items():
        out[t]['blame'] = len(ks)
    for k, t in real(y):
        out[t]['ours'] += 1
    return dict(out)


def differing_retail(ops):
    """Indices of retail's instructions in the non-equal blocks of an alignment."""
    out = set()
    for op, i1, i2, j1, j2 in ops:
        if op != 'equal':
            out.update(range(i1, i2))
    return out


def _mask(i):
    t = re.sub(r'\b(e?[abcd]x|[abcd][lh]|e?[sd]i|ebp)\b', 'R', i.mnemonic + ' ' + i.op_str)
    return re.sub(r'0x[0-9a-f]{5,}', 'ADDR', t)


def _setup_start(ins, k):
    n = k - 1
    while n >= 0 and not ins[n].mnemonic.startswith(('call', 'j', 'ret')) and k - n <= 12:
        n -= 1
    return n + 1


def _setup(ins, k):
    """Masked texts of the instructions from the previous call (or branch) up to the call at k."""
    return [_mask(i) for i in ins[_setup_start(ins, k):k]]


def _arg_values(ins, k):
    """The values the setup of the call at k passes on the stack, in the order they are placed: a push
    of a register is named by the instruction that last wrote it in the setup (masked), any other push
    or store to [esp...] by its own masked text. Two setups with equal lists pass the same arguments in
    the same order, whatever else moved between them."""
    start = _setup_start(ins, k)
    out = []
    for n in range(start, k):
        i = ins[n]
        value = None
        if i.mnemonic == 'push':
            op = i.operands[0]
            if op.type == x86.X86_OP_REG:
                r = family(i.reg_name(op.reg))
                src = next((ins[m] for m in range(n - 1, start - 1, -1) if r in _written(ins[m])), None)
                value = _mask(src) if src is not None else 'R'
            else:
                value = _mask(i)
        elif any(b == 'esp' for b, *_ in _mem(i)) and i.operands and i.operands[0].type == x86.X86_OP_MEM:
            value = _mask(i)
        if value is not None:
            out.append(value)
    return out


# ------------------------------------------------------------------ global blocks

def global_blocks(ins, is_data, span=0x400):
    """Globals reached through a base register: {base address: sorted displacements} for every register
    loaded with a data address (`mov r, imm` / `lea r, [imm]`) and then used as `[r+disp]` before it is
    written again. A struct global (or an array of them) gives this shape; separate globals cannot."""
    base_of = {}
    found = collections.defaultdict(set)
    for i in ins:
        for b, index, scale, disp, size in _mem(i):
            if b in base_of and index is None and 0 < disp < span:
                found[base_of[b]].add(disp)
        written = _written(i)
        loaded = None
        if i.mnemonic == 'mov' and len(i.operands) == 2 and i.operands[0].type == x86.X86_OP_REG \
                and i.operands[1].type == x86.X86_OP_IMM:
            loaded = i.operands[1].imm & 0xFFFFFFFF
        elif i.mnemonic == 'lea' and _mem(i) and _mem(i)[0][0] is None and _mem(i)[0][1] is None:
            loaded = _mem(i)[0][3] & 0xFFFFFFFF
        for r in written:
            base_of.pop(r, None)
        if loaded is not None and is_data(loaded):
            base_of[family(i.reg_name(i.operands[0].reg))] = loaded
        if i.mnemonic.startswith(('j', 'call', 'ret')):
            if i.mnemonic == 'call':
                for r in ('eax', 'ecx', 'edx'):
                    base_of.pop(r, None)
    return {b: sorted(d) for b, d in found.items()}


def absolute_globals(ins, is_data):
    """Data addresses an instruction names directly ([imm] operands and immediates)."""
    out = collections.Counter()
    for i in ins:
        for b, index, scale, disp, size in _mem(i):
            if b is None and index is None and is_data(disp & 0xFFFFFFFF):
                out[disp & 0xFFFFFFFF] += 1
    return out
