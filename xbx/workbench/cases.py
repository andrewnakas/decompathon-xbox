"""Are the case bodies where retail has them? `xbx cases ADDR|UNIT.cpp [FILE]`: the order of a unit's
switch case bodies against retail's.

The compiler lays out the bodies of a switch in source order, so the address order of a jump table's targets
shows the order the cases were written in. Every `jmp dword ptr [R*4 + T]` (through a byte table when the
index comes from `movzx R, byte ptr [R + T2]`) is read case by case on both sides; each distinct target is a
body, known by the set of cases it serves, and the bodies are put in address order. Bodies out of retail's
order in ours (the fewest that explain the difference) are listed as placed differently: their cases sit
elsewhere in the source. Bodies serving a set of cases that only one side has a body for are listed per side:
a whole run of them off by one is a wrong set of case labels; two cases sharing a body on one side only are
merged or split differently. Case values are table indexes plus the bias subtracted before the jump (`dec`,
`sub`, `add -N`). Switches compiled to compare sequences have no table and are not listed.

Exit status 1 when the order differs (or the number of switches or cases does), else 0.
"""
import argparse, os, sys

from capstone import x86

from . import bisim


def _bias(side, before):
    """The value subtracted from the switch value before the bound test (`dec R`, `sub R, N`, `add R, -N`,
    `lea R, [X - N]` writing the register the last `cmp R, ...` tests), or 0."""
    window = before[-10:]
    cmp_at = next((k for k in range(len(window) - 1, -1, -1) if side.insn(window[k]).mnemonic == 'cmp'), None)
    if cmp_at is None or side.insn(window[cmp_at]).operands[0].type != x86.X86_OP_REG:
        return 0
    reg = side.insn(window[cmp_at]).operands[0].reg
    for p in reversed(window[:cmp_at]):
        i = side.insn(p)
        if not i.operands or i.operands[0].type != x86.X86_OP_REG or i.operands[0].reg != reg:
            continue
        if i.mnemonic == 'dec':
            return 1
        if i.mnemonic in ('sub', 'add') and len(i.operands) == 2 and i.operands[1].type == x86.X86_OP_IMM:
            v = i.operands[1].imm & 0xFFFFFFFF
            v = v - (1 << 32) if v >= 0x80000000 else v
            return v if i.mnemonic == 'sub' else -v
        if i.mnemonic == 'lea' and i.operands[1].mem.index == 0:
            return -i.operands[1].mem.disp
        if i.mnemonic in ('mov', 'movzx', 'movsx', 'and'):
            return 0
        return 0
    return 0


def switches(side):
    """[(offset of the table jump, bias, [target offset of case 0, 1, ...])] in code order. The code is
    decoded linearly up to the first table."""
    out, before, off, stop, starts = [], [], 0, side.size, []
    while off < stop:
        try:
            i = side.insn(off)
        except bisim.Unreadable:
            break
        if i.mnemonic == 'jmp' and i.operands[0].type == x86.X86_OP_MEM:
            m = i.operands[0].mem
            if m.scale == 4 and m.index != 0 and m.base == 0:
                bound = None
                for q in reversed(before[-8:]):
                    qi = side.insn(q)
                    if qi.mnemonic == 'cmp' and qi.operands[1].type == x86.X86_OP_IMM:
                        bound = qi.operands[1].imm
                        break
                entries = bisim.table(side, i, before, bound)
                t = side.ref(off + i.disp_offset, m.disp)
                if t is not None and t.local is not None:
                    stop = min(stop, t.local)
                for p in reversed(before[-6:]):
                    pi = side.insn(p)
                    if pi.mnemonic == 'movzx' and pi.operands[1].type == x86.X86_OP_MEM and pi.disp_offset:
                        b = side.ref(p + pi.disp_offset, pi.operands[1].mem.disp)
                        if b is not None and b.local is not None:
                            stop = min(stop, b.local)
                        break
                out.append((off, _bias(side, before), entries))
                starts.append((t.local if t is not None else None, bound is not None))
        before.append(off)
        off += i.size
    # a table read without a bound runs until its entries stop, which can be inside the next table
    tables = sorted(t for t, _ in starts if t is not None)
    for k, (t, bounded) in enumerate(starts):
        later = [u for u in tables if t is not None and u > t]
        if not bounded and later:
            o, b, entries = out[k]
            out[k] = (o, b, entries[:(later[0] - t) // 4])
    return out


def bodies(found):
    """The case bodies in address order, each as the set of (switch number, case value) it serves (a body
    that several cases or switches reach, a shared default for one, is one entry)."""
    serves = {}
    for k, (_, bias, entries) in enumerate(found):
        for n, t in enumerate(entries):
            if t is not None:
                serves.setdefault(t, set()).add((k, n + bias))
    return [frozenset(serves[t]) for t in sorted(serves)]


def _common(a, b):
    """A longest common subsequence of two lists (as a set of its items; the items are distinct)."""
    m, n = len(a), len(b)
    L = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        for j in range(n - 1, -1, -1):
            L[i][j] = L[i + 1][j + 1] + 1 if a[i] == b[j] else max(L[i + 1][j], L[i][j + 1])
    out, i, j = set(), 0, 0
    while i < m and j < n:
        if a[i] == b[j]:
            out.add(a[i])
            i, j = i + 1, j + 1
        elif L[i + 1][j] >= L[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def compare(R, O):
    """{'retail', 'ours': the switches; 'order_r', 'order_o': the bodies in address order; 'moved': bodies
    both sides have that are out of retail's order in ours (the fewest that explain it); 'only_r', 'only_o':
    bodies that serve a set of cases the other side has no body for; 'same': bool}."""
    sr, so = switches(R), switches(O)
    br, bo = bodies(sr), bodies(so)
    shared = set(br) & set(bo)
    kept = _common([x for x in br if x in shared], [x for x in bo if x in shared])
    moved = [x for x in br if x in shared and x not in kept]
    only_r = [x for x in br if x not in shared]
    only_o = [x for x in bo if x not in shared]
    same = (len(sr) == len(so) and all(len(x[2]) == len(y[2]) for x, y in zip(sr, so))
            and not moved and not only_r and not only_o)
    return dict(retail=sr, ours=so, order_r=br, order_o=bo, moved=moved, only_r=only_r, only_o=only_o, same=same)


def name(body, several):
    """`0x20`, `2:0x20` with several switches, `0x11..0x7f (105)` for a run of cases sharing a body."""
    out = []
    for k in sorted({k for k, _ in body}):
        vals = sorted(v for kk, v in body if kk == k)
        text = f'{vals[0]:#x}' if len(vals) == 1 else f'{vals[0]:#x}..{vals[-1]:#x} ({len(vals)})'
        out.append(f'{k + 1}:{text}' if several else text)
    return '+'.join(out)


def report_lines(result, header):
    sr, so = result['retail'], result['ours']
    several = max(len(sr), len(so)) > 1
    verdict = 'same order' if result['same'] else 'order differs'
    out = [f'{header}: {len(sr)} switch(es) in retail, {len(so)} in ours; {verdict}']
    for k in range(max(len(sr), len(so))):
        r = sr[k] if k < len(sr) else None
        o = so[k] if k < len(so) else None
        where = ' / '.join(f'+{s[0]:#x}' if s else '-' for s in (r, o))
        n = ' / '.join(str(len(s[2])) if s else '-' for s in (r, o))
        out.append(f'  switch {k + 1} at {where} (retail / ours), {n} case(s)')
    if result['moved']:
        out.append('  placed differently: ' + ', '.join(name(x, several) for x in result['moved']))
    for key, label in (('only_r', 'retail only'), ('only_o', 'ours only')):
        if result[key]:
            out.append(f'  bodies {label}: ' + ', '.join(name(x, several) for x in result[key]))
    if not result['same']:
        out.append('  retail bodies: ' + ' '.join(name(x, several) for x in result['order_r']))
        out.append('  ours bodies:   ' + ' '.join(name(x, several) for x in result['order_o']))
    return out


def main(argv=None):
    p = argparse.ArgumentParser(prog='xbx cases', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('target', metavar='ADDR|UNIT.cpp', help="a function's address (its unit in the tree) or a unit file")
    p.add_argument('file', nargs='?', metavar='FILE', help='with ADDR: a variant file to check in place of the tree unit')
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
        if not verdict.primary or verdict.obj is None:
            sys.exit('error: ' + ('; '.join(verdict.problems) or 'no function to compare'))
        R, O = bisim.sides(project, matcher, unit, verdict)
        result = compare(R, O)
    except (project_module.ProjectError, ToolError, ValueError) as e:
        sys.exit(f'error: {e}')
    print('\n'.join(report_lines(result, f'cases {addr:08X} {path}')))
    return 0 if result['same'] else 1


if __name__ == '__main__':
    sys.exit(main())
