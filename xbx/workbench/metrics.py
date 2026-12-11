"""Every variant gets a vector, not one number.

match  1 only when the unit is a proven match: match.check's Verdict is ok
       (every byte equal and every relocation resolved against retail), not a
       byte compare with the address fields masked
lock   lockstep count (xbx.lockstep) plus the length difference in bytes
dist   aligned instruction distance (difflib), registers kept
sem    multiset distance with registers/stack/labels masked (order ignored)
frame  ours - retail prologue `sub esp` bytes
first  retail offset of the first aligned difference; when the listings align
       everywhere, the Verdict's first differing byte (-1 if none)

vector() takes a Verdict or anything with its fields: ok, addr, ours (our
function's bytes), mask (offsets of relocation bytes in ours), retail, first.
"""
import difflib

from .. import lockstep
from . import asm


def aligned(x, y):
    """Opcodes aligning retail instructions x with ours y (texts at level reloc)."""
    sm = difflib.SequenceMatcher(None, [i.text for i in x], [i.text for i in y], autojunk=False)
    return sm.get_opcodes()


def retail_bytes(verdict, size=None):
    """Retail's function: the Verdict holds max(table size, our size) bytes, the
    function is the first `size` (its row in the function table)."""
    return bytes(verdict.retail if size is None else verdict.retail[:size])


def vector(verdict, floor, size=None):
    """floor: the image's base address (asm.decode). size: the function's size in
    the function table, when the Verdict's retail bytes run past it."""
    if verdict.ok:
        return dict(match=1, lock=0, dist=0, sem=0, frame=0, first=-1)
    data, masked, addr = verdict.ours, verdict.mask, verdict.addr
    theirs = retail_bytes(verdict, size)
    b = asm.strip_pad(data)
    count, _, _ = lockstep.differing_instructions(b, 0, theirs, addr, {o for o in masked if o < len(b)})
    x, y = asm.decode(theirs, addr, floor=floor), asm.ours(data, masked, floor)
    ops = aligned(x, y)
    dist = sum(max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in ops if op != 'equal')
    first = next((x[i1].off if i1 < len(x) else len(theirs) for op, i1, i2, j1, j2 in ops if op != 'equal'), -1)
    if first < 0:
        first = getattr(verdict, 'first', -1)          # same listing: a wrong target, encoding or constant block
    a, c = asm.bag(x), asm.bag(y)
    sem = sum((a - c).values()) + sum((c - a).values())
    return dict(match=0, lock=count + abs(len(b) - len(theirs)), dist=dist, sem=sem,
                frame=asm.frame(y) - asm.frame(x), first=first)


def key(v):
    """Search order: a match first, then aligned distance, then semantic, then lockstep. The
    code-only measures (cdist, csem: switch tables left out) come first when the vector has them."""
    big = 10 ** 6
    dist, sem = v.get('dist', big), v.get('sem', big)
    cdist = v.get('cdist')
    if cdist is None:
        cdist, csem = dist, sem
    else:
        csem = v.get('csem', sem)
    return (0 if v.get('match') else 1, cdist, csem, dist, sem, v.get('lock', big))


# ---------------------------------------------------------------- code only (workbench)
#
# `dist` and `sem` above read the whole function, so a function with a switch has its
# jump table (and byte map) decoded as instructions: retail's entries are addresses
# (`jg ADDR`, `adc al, [eax]` ...) and ours are relocation fields, so every function
# with a switch carries sem and dist that no rewrite of the body can remove, and a
# rewrite that moves the table moves those numbers. The search steers by cdist and
# csem instead: the same measures over the instructions before the first table.
# `xbx diff` and the gates keep the numbers above unchanged.

def _code_end(data, base):
    """Offset where data's instructions end and its switch tables begin (len(data) if none)."""
    import capstone
    from ..code import table_start
    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
    md.detail = True
    end, _ = table_start(md, bytes(data), base)
    return end


def _ours_code_end(data, masked):
    """The same for our object's bytes: a table operand of ours is a relocation, so its
    field holds the table's offset in the section (the addend) rather than an address."""
    import capstone
    from capstone import x86 as cs_x86
    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
    md.detail = True
    end, off = len(data), 0
    while off < end:
        ins = next(md.disasm(bytes(data[off:off + 16]), off, count=1), None)
        if ins is None:
            break
        for op in ins.operands:
            if op.type == cs_x86.X86_OP_MEM and op.mem.base == 0 and op.mem.index and op.mem.disp:
                t = op.mem.disp & 0xFFFFFFFF
                if off < t < end:
                    end = t
        off += ins.size
    return end


def code_vector(verdict, floor, size=None):
    """dict(cdist, csem, tables): dist and sem over the instructions before the switch tables
    of each side (retail's tables found from its own operands, ours from the addends of the
    table relocations). A match is 0, 0."""
    if verdict.ok:
        return dict(cdist=0, csem=0, tables=0)
    theirs = retail_bytes(verdict, size)
    t_end = _code_end(theirs, verdict.addr)
    data = asm.strip_pad(verdict.ours)
    o_end = _ours_code_end(data, verdict.mask)
    if o_end == len(data) and t_end < len(theirs):
        o_end = max(0, len(data) - (len(theirs) - t_end))     # ours not found: assume the same table size
    x = asm.decode(theirs[:t_end], verdict.addr, floor=floor)
    y = asm.ours(data[:o_end], {o for o in verdict.mask if o < o_end}, floor)
    ops = aligned(x, y)
    dist = sum(max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in ops if op != 'equal')
    a, c = asm.bag(x), asm.bag(y)
    sem = sum((a - c).values()) + sum((c - a).values())
    return dict(cdist=dist, csem=sem, tables=int(t_end < len(theirs)))
