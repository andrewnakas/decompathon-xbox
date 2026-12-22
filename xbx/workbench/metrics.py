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
import difflib, functools, re

from .. import lockstep
from . import asm


def aligned(x, y):
    """Opcodes aligning retail instructions x with ours y (texts at level reloc)."""
    sm = difflib.SequenceMatcher(None, [i.text for i in x], [i.text for i in y], autojunk=False)
    return sm.get_opcodes()


@functools.lru_cache(maxsize=8)
def _retail(data, addr, floor):
    """Retail's listing: the same one for every candidate of a function."""
    return asm.decode(data, addr, floor=floor)


@functools.lru_cache(maxsize=4)
def _sides(theirs, addr, data, masked, floor):
    """(retail's listing, ours, aligned): what vector and code_vector both read of a function without tables."""
    x, y = _retail(theirs, addr, floor), asm.ours(data, masked, floor)
    return x, y, aligned(x, y)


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
    x, y, ops = _sides(theirs, addr, bytes(data), frozenset(masked), floor)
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
    code-only measures (cdist, csem: switch tables left out) come first when the vector has them, and
    between equal ones the distance without moved jumps (jdist) decides."""
    big = 10 ** 6
    dist, sem = v.get('dist', big), v.get('sem', big)
    cdist = v.get('cdist')
    if cdist is None:
        cdist, csem = dist, sem
    else:
        csem = v.get('csem', sem)
    return (0 if v.get('match') else 1, cdist, csem, v.get('jdist', cdist), dist, sem, v.get('lock', big))


# ---------------------------------------------------------------- code only (workbench)
#
# `dist` and `sem` above read the whole function, so a function with a switch has its
# jump table (and byte map) decoded as instructions: retail's entries are addresses
# (`jg ADDR`, `adc al, [eax]` ...) and ours are relocation fields, so every function
# with a switch carries sem and dist that no rewrite of the body can remove, and a
# rewrite that moves the table moves those numbers. The search steers by cdist and
# csem instead: the same measures over the instructions before the first table.
# `xbx diff` and the gates keep the numbers above unchanged.

@functools.lru_cache(maxsize=8)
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
    for ins in md.disasm(bytes(data), 0):
        if off >= end:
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
        return dict(cdist=0, csem=0, jdist=0, tables=0)
    theirs = retail_bytes(verdict, size)
    t_end = _code_end(theirs, verdict.addr)
    data = asm.strip_pad(verdict.ours)
    o_end = _ours_code_end(data, verdict.mask)
    if o_end == len(data) and t_end < len(theirs):
        o_end = max(0, len(data) - (len(theirs) - t_end))     # ours not found: assume the same table size
    if o_end == len(data):
        data, masked = bytes(verdict.ours), frozenset(verdict.mask)
    else:
        data, masked = data[:o_end], frozenset(o for o in verdict.mask if o < o_end)
    x, y, ops = _sides(theirs[:t_end], verdict.addr, bytes(data), masked, floor)
    dist = sum(max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in ops if op != 'equal')
    a, c = asm.bag(x), asm.bag(y)
    sem = sum((a - c).values()) + sum((c - a).values())
    return dict(cdist=dist, csem=sem, jdist=without_moved_jumps(x, y), tables=int(t_end < len(theirs)))


JUMP = re.compile(r'(j\w+|loop\w*)\s+L([0-9a-f]+)$')


def without_moved_jumps(x, y):
    """dist, but a jump counts only when it goes elsewhere: not when its target is the same instruction, moved
    because the code before it is longer or shorter. A few bytes too many near the start of a long function
    otherwise make every jump over them a difference."""
    def plain(ins):
        return [JUMP.sub(r'\1', i.text) for i in ins]
    ops = difflib.SequenceMatcher(None, plain(x), plain(y), autojunk=False).get_opcodes()
    dist = sum(max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in ops if op != 'equal')
    pairs = [(x[i1 + k], y[j1 + k]) for op, i1, i2, j1, j2 in ops if op == 'equal' for k in range(i2 - i1)]
    ours_at, retail_at = {a.off: b.off for a, b in pairs}, {b.off: a.off for a, b in pairs}
    for a, b in pairs:
        s, t = JUMP.search(a.text), JUMP.search(b.text)
        if s and t:
            to, went = int(s.group(2), 16), int(t.group(2), 16)
            # a target inside a difference has no counterpart: it is counted there
            dist += ours_at.get(to, went) != went or retail_at.get(went, to) != to
    return dist
