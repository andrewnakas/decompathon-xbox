"""The matching workbench (docs/WORKBENCH.md has one example per command; ADDR is hex, with or without 0x).

    xbx score ADDR [FILE...]         metric vector of the tree's unit, or of each variant file
    xbx diff ADDR [FILE]             diagnosis + aligned side-by-side (retail left)
    xbx triage [ADDR|FILE...]        the diff header of every unit of the non-matching tier, best first
    xbx try ADDR VARIANTS.txt        variants separated by a line of =====, one line each
    xbx history ADDR                 best variants recorded in the ledger
    xbx exemplars ADDR [FILE]        matched functions containing retail's idiom at each divergent region
    xbx idiom ADDR [FILE]            each retail-only instruction looked up in matched code of the same owner
    xbx search ADDR                  structural beam search over the source mutators (workbench/search.py)
    xbx search-all --list FILE       a search per function of a list, then a ranked summary

Retail's evidence outside the body (workbench/evidence.py; docs/WORKBENCH.md, "Strategies outside the body"):
    xbx callsites ADDR               how every retail caller sets up this function's arguments
    xbx calls ADDR [FILE]            call targets retail against ours, and the differences around each call
    xbx calls --all                  every non-matching unit whose call counts differ, one line each
    xbx frame ADDR [FILE]            stack cells retail against ours: locals the frame packer ordered differently
    xbx blocks ADDR [FILE]           globals one side reaches through a base register (a struct in the source)

A variant is the full text of a unit file. Nothing in the tree is ever edited:
variants are compiled from <XBX_OUT>/<addr>/ and recorded in <XBX_OUT>/xbx.db.
"""
import argparse, collections, os, re, sys

from .. import project as project_module
from ..toolchain import ToolError
from . import classify, corpus, evidence, ledger, metrics, scorer

SEPARATOR = re.compile(r'^={5,}[ \t]*\n?', re.M)


def address(text):
    return int(text, 16)


def fmt(v):
    if 'error' in v:
        lines = v['error'].strip().splitlines() or ['']
        line = next((l for l in lines if ' error ' in l), lines[-1]).strip()
        return 'ERROR ' + re.sub(r'^.*[\\/](?=[^\\/]*\(\d+\))', '', line)[:120]   # file(line), without its directory
    if v['match']:
        return 'MATCH'
    first = f"+{v['first']:#x}" if v['first'] >= 0 else '-'
    moved = f"  without moved jumps {v['jdist']}" if v.get('jdist') is not None and v['jdist'] < v['dist'] else ''
    return f"lock {v['lock']:4d}  dist {v['dist']:4d}  sem {v['sem']:3d}  frame {v['frame']:+d}  first {first}{moved}"


def why(v, indent='    '):
    """The lines under a vector that say why it is not a match."""
    if v.get('match'):
        return []
    if 'error' in v and v.get('problems') == ['does not compile']:
        return [indent + '  ' + l for l in v['error'].strip().splitlines()[:12]]
    return [f'{indent}! {p}' for p in v.get('problems') or ()]


def show(path):
    """A path as the user would type it: relative to where they are when it is below it."""
    rel = os.path.relpath(path)
    return path if rel.startswith('..') else rel


def known(addr):
    project = scorer.session()[0]
    if addr not in project.rows:
        sys.exit(f'error: {addr:08X} is not a function start in {project.relative(project.functions_csv)}')
    return addr


def unit_file(addr):
    project = scorer.session()[0]
    path = scorer.tree_unit(known(addr))
    if path is None:
        sys.exit(f'error: no unit for {addr:08X} in the tree (it would be '
                 f'{project.relative(project.unit_path(addr, "nonmatching"))} while it is open); give a file')
    return path


def source(a):
    """The file a command works on: the one given, else the tree's unit."""
    return a.file if known(a.addr) and a.file else unit_file(a.addr)


def cmd_score(a):
    for f in a.files or [unit_file(a.addr)]:
        v = scorer.score_text(known(a.addr), scorer.read(f), origin='file', note=os.path.basename(f))
        print('\n'.join([f'{fmt(v)}  {show(f)}'] + ([] if a.quiet else why(v))))


def report(addr, path, full=True):
    """(vector, diagnosis or None, lines) for the variant in the file at path."""
    project = scorer.session()[0]
    row = project.rows[addr]
    verdict, v = scorer.examine(addr, scorer.read(path), origin='file', note=os.path.basename(path))
    lines = [f'{addr:08X} {show(path)} size {row["_size"]}  {fmt(v)}']
    if 'error' in v:
        return v, None, lines + (why(v, '  ') if full else [])
    d = classify.diagnose(verdict, project.image.base, row)
    if v['match']:
        return v, d, lines
    lines.append(f'  classes: {" ".join(d["classes"])}   frame retail {d["frame"][0]:#x} ours {d["frame"][1]:#x}'
                 + (f'   REGISTER INPUTS {d["convention"]}' if d['convention'] else ''))
    lines += why(v, '  ')
    if d['missing']:
        lines.append('  retail only: ' + '; '.join(f'{k} x{n}' for k, n in d['missing'][:8]))
    if d['extra']:
        lines.append('  ours only:   ' + '; '.join(f'{k} x{n}' for k, n in d['extra'][:8]))
    if d['reg_map']:
        lines.append('  registers (retail->ours): ' + '  '.join(
            f'{r}->' + '/'.join(f'{o}x{n}' for o, n in c) for r, c in sorted(d['reg_map'].items())))
    for h in d['hints']:
        lines.append('  HINT: ' + h)
    if full:
        lines += classify.side_by_side(d)
    return v, d, lines


def cmd_diff(a):
    _, _, lines = report(a.addr, source(a))
    print('\n'.join(lines))


def cmd_triage(a):
    project = scorer.session()[0]
    targets = []
    for item in a.items:
        if os.path.isfile(item):
            addr = project_module.unit_address(item)
            if addr is None:
                sys.exit(f'error: {item}: not a unit file name (func_XXXXXXXX.cpp)')
            targets.append((addr, item))
        else:
            try:
                addr = address(item)
            except ValueError:
                sys.exit(f'error: {item}: neither a file nor a hex address')
            targets.append((addr, unit_file(addr)))
    if not a.items:
        targets = [(addr, path) for addr, path in project.units('nonmatching')
                   if addr in project.rows and (not a.owner or project.rows[addr]['owner'].startswith(a.owner))]
        if not targets:
            print(f'no units in {project.relative(project.nonmatching_dir)}'
                  + (f' owned by {a.owner}' if a.owner else ''))
    if a.limit:
        targets = targets[:a.limit]
    res = []
    for addr, path in targets:
        if addr not in project.rows:
            res.append((addr, (dict(error='not in the function table'), None,
                               [f'{addr:08X} {show(path)} ERROR not a function start in the function table'])))
            continue
        try:
            res.append((addr, report(addr, path, full=False)))
        except (ToolError, OSError, ValueError) as e:
            res.append((addr, (dict(error=str(e)[-300:]), None,
                               [f'{addr:08X} {show(path)} ERROR {(str(e).strip().splitlines() or [""])[-1][:150]}'])))
    res.sort(key=lambda r: metrics.key(r[1][0]) if 'error' not in r[1][0] else (9,))
    for addr, (v, d, lines) in res:
        print('\n'.join(lines))
        if d and not v.get('match'):
            ledger.set_fact(addr, 'classes', d['classes'])


def cmd_try(a):
    from . import mutators
    base_path = a.start or scorer.tree_unit(known(a.addr))
    base = scorer.read(base_path) if base_path else None
    if base is not None:
        print(f'base: {fmt(scorer.score_text(a.addr, base, origin="file", note=os.path.basename(base_path)))}'
              f'  {show(base_path)}')
    name = os.path.basename(a.files[0])
    for k, var in enumerate(SEPARATOR.split(scorer.read(a.files[0]))):
        if not var.strip():
            continue
        if a.start:                                    # a replacement for the function's body
            body = var.strip('\n')
            if body.lstrip().startswith('{') and body.rstrip().endswith('}'):
                body = body.strip()[1:-1].strip('\n')
            try:
                text = mutators.splice(base, a.addr, '\n' + body + '\n')
            except ValueError as e:
                sys.exit(f'error: {a.start}: {e}')
        else:                                          # a complete unit
            text = var.strip('\n') + '\n'
        v = scorer.score_text(a.addr, text, origin='try', note=f'{name}#{k}')
        print('\n'.join([f'{k:3d}: {fmt(v)}'] + (why(v, '       ') if a.verbose else [])))


def cmd_history(a):
    rows = ledger.history(a.addr, a.top)
    if not rows:
        print(f'no variant of {a.addr:08X} is recorded yet')
    for h, origin, note, match, lock, dist, sem, frame, path, t in rows:
        # a row is keyed by its text and the settings it was scored under (scorer.salt)
        old = bool(path) and os.path.exists(path) and scorer.digest(scorer.read(path)) != h
        print(f'{"MATCH" if match else f"dist {dist:4d} lock {lock:4d} sem {sem:3d}"}  {origin:10} {note or ""}  '
              f'{show(path) if path else h}' + ('  (scored before the flags, headers or tables changed)' if old else ''))


def cmd_exemplars(a):
    project = scorer.session()[0]
    v, d, lines = report(a.addr, source(a), full=False)
    if d is None:
        sys.exit('\n'.join(lines))
    rows, units = project.rows, corpus.matched()
    for level in ('stack', 'loose'):
        print(f'== retail idioms of the divergent regions found in matched functions (level {level})')
        for e in corpus.exemplars(d, level, skip=a.addr):
            if not e['hits']:
                continue
            print(f'+{e["r0"]:#x}: ' + ' ; '.join(e['seq']))
            for addr, pos in e['hits']:
                print(f'      {addr:08X} {show(units[addr])} (instruction {pos})')
    print('== nearest matched functions')
    for sc, addr in corpus.nearest(a.addr, owner=None):
        print(f'  {sc:6.1f} {addr:08X} {show(units[addr])} size {rows[addr]["_size"]}')


def cmd_idiom(a):
    """Each instruction only retail has, looked up in matched code of the same owner."""
    from . import asm
    project = scorer.session()[0]
    v, d, lines = report(a.addr, source(a), full=False)
    if d is None:
        sys.exit('\n'.join(lines))
    rows, units = project.rows, corpus.matched()
    owner = rows[a.addr]['owner']
    seqs, _ = corpus.load('loose')
    x = d['x']
    ours = {asm.mask(i.text, 'loose') for i in d['y']}
    seen = set()
    for k, i in enumerate(x):
        t = asm.mask(i.text, 'loose')
        if t in ours or t in seen:
            continue
        seen.add(t)
        hits = []
        for addr, s in seqs.items():
            if addr == a.addr or not rows[addr]['owner'].startswith(owner):
                continue
            for n, u in enumerate(s):
                if u == t:
                    ctx = s[max(0, n - 2):n + 3]
                    near = [asm.mask(j.text, 'loose') for j in x[max(0, k - 2):k + 3]]
                    hits.append((-len(set(ctx) & set(near)), len(s), addr, ' ; '.join(ctx)))
                    break
        hits.sort()
        print(f'+{i.off:#x} {i.text}   [{t}]  in {len(hits)} matched functions')
        for sc, n, addr, ctx in hits[:a.top]:
            print(f'    {addr:08X} {show(units[addr])} ({n} insns, {-sc} shared): {ctx}')


# ------------------------------------------------------------------ retail's evidence outside the body

def _in_image(project):
    return lambda v: project.image.section_at(v) is not None


def _is_data(project):
    def is_data(v):
        s = project.image.section_at(v)
        return s is not None and s.name not in project.code_sections
    return is_data


def _pops(project):
    """callee address -> bytes it pops on return, from retail (None when it is not a function start)."""
    cache = {}

    def pops(t):
        if t not in cache:
            row = project.rows.get(t)
            cache[t] = evidence.pops(project.retail(t), t) if row and row.get('kind', 'func') == 'func' else None
        return cache[t]
    return pops


_TREE_SYMBOLS = {}


def tree_symbols():
    """{decorated name: address} from every /* sym: */ line of the tree's units (both tiers; the first
    line read wins) and the shared symbol table: names a unit uses without mapping them itself."""
    project = scorer.session()[0]
    key = project.root
    if key not in _TREE_SYMBOLS:
        from .. import units
        out = {}
        for tier in ('matched', 'nonmatching'):
            for _, path in project.units(tier):
                for m in units.SYM.finditer(scorer.read(path)):
                    out.setdefault(m.group(1), int(m.group(2), 16))
        out.update(project.shared_symbols)
        _TREE_SYMBOLS[key] = out
    return _TREE_SYMBOLS[key]


def guessed(verdict):
    """Names ours calls or uses whose address only retail's bytes at the same place gave (no mapping in the
    unit, the shared table or any unit's sym line): what the listing shows there is retail's, not evidence."""
    tree = tree_symbols()
    return sorted(n for n in verdict.assumed if n not in tree)


def _named(verdict, name):
    """The address a symbol's name maps to (the unit, the shared table, any unit's sym line, or the address
    in the name itself), or None. Never an address the match only took from retail."""
    from .. import units
    known = verdict.links.get(name)
    if known is None:
        known = tree_symbols().get(name)
    if known is None:
        hit = units.placeholder(name)
        known = hit[1] if hit else None
    return known


def linked_ours(verdict):
    """Our function's bytes as the linker would place them at retail's address: every relocation field
    holds the address its symbol resolved to (the field is left as it is when nothing resolves it), and
    trailing padding is dropped. Decoding these gives our call targets and global addresses."""
    from .. import coff, units
    from . import asm
    size = len(asm.strip_pad(asm.apply_mask(verdict.ours, verdict.mask)))
    data = bytearray(verdict.ours)
    obj = verdict.obj
    block = next((b for b in obj.functions() if b.name == verdict.primary), None) if obj else None
    if block is None:
        return bytes(data[:size])
    for r in block.relocations:
        k = r.offset - block.start
        if k + 4 > len(data) or r.type not in (coff.REL_DIR32, coff.REL_REL32):
            continue
        sym = obj.symbol(r.symbol)
        addend = int.from_bytes(data[k:k + 4], 'little', signed=True)
        target = None
        if sym.section > 0:
            section_symbol = obj._is_section_symbol(sym)
            offset = sym.value + (addend if section_symbol else 0)
            b = obj.block_at(sym.section, offset)
            # a block's own name first: the match places a block where retail's bytes at the same offset point,
            # and those are unrelated bytes once the code before them differs in length
            base = _named(verdict, b.name) if b is not None else None
            if base is None and b is not None:
                base = verdict.placement.get(b.key)
            if base is not None:
                target = base + offset - b.start + (0 if section_symbol else addend)
        else:
            known = verdict.links.get(sym.name)
            if known is None:
                # a name the unit does not map: another unit's sym line, before the address the match took
                # from retail at the same place (which would make a wrong callee look right)
                known = tree_symbols().get(sym.name, verdict.assumed.get(sym.name))
            hit = units.placeholder(sym.name)
            known = known if known is not None else (hit[1] if hit else None)
            if known is not None:
                target = known + addend
        if target is None:
            continue
        if r.type == coff.REL_REL32:
            target -= verdict.addr + k + 4
        data[k:k + 4] = (target & 0xFFFFFFFF).to_bytes(4, 'little')
    return bytes(data[:size])


def _sides(addr, path):
    """(verdict, vector, retail raw, ours raw, opcodes) of a unit, or exits with why it has no code."""
    from . import asm
    project = scorer.session()[0]
    row = project.rows[addr]
    verdict, v = scorer.examine(addr, scorer.read(path), origin='file', note=os.path.basename(path))
    if 'error' in v:
        sys.exit('\n'.join([f'{addr:08X} {show(path)}  {fmt(v)}'] + why(v, '  ')))
    theirs = metrics.retail_bytes(verdict, row['_size'])
    floor = project.image.base
    x, y = asm.decode(theirs, addr, floor=floor), asm.ours(verdict.ours, verdict.mask, floor)
    rx = evidence.raw(theirs, addr)
    # ours: decoded from the masked bytes, as the aligned listing is (a switch table after the code decodes
    # differently once its fields are filled in), with each instruction taken from the linked bytes where
    # those decode to an instruction of the same size at the same place
    linked = {i.address: i for i in evidence.raw(linked_ours(verdict), addr)}
    ry = [linked[i.address] if i.address in linked and linked[i.address].size == i.size else i
          for i in evidence.raw(asm.strip_pad(asm.apply_mask(verdict.ours, verdict.mask)), addr)]
    if len(rx) != len(x) or len(ry) != len(y):
        sys.exit(f'error: {addr:08X}: the two decodings of a listing disagree; this is a bug in xbx')
    print(f'{addr:08X} {show(path)} size {row["_size"]}  {fmt(v)}')
    return verdict, v, rx, ry, metrics.aligned(x, y)


def _name(project, a):
    if isinstance(a, evidence.Indirect):
        if a.kind == 'global' or a.kind == 'table':
            s = project.image.section_at(a.value)
            if s is not None and s.name not in project.code_sections:
                return f'[{a.kind} data_{a.value:08X}]'
        return str(a)
    if a == evidence.UNRESOLVED:
        return '(no address)'
    row = project.rows.get(a)
    if row is not None:
        return f'func_{a:08X}'
    s = project.image.section_at(a)
    if s is not None and s.name not in project.code_sections:
        return f'data_{a:08X}'
    return f'{a:#x}'


def _declaration(project, addr):
    """The first declaration of func_ADDR found in the tree's units, or ''."""
    want = re.compile(r'^[^/\n]*\bfunc_%08X\s*\([^;{]*\)\s*;' % addr, re.M | re.I)
    for tier in ('matched', 'nonmatching'):
        for _, path in project.units(tier):
            text = scorer.read(path)
            if f'{addr:08X}'.lower() in text.lower():
                m = want.search(text)
                if m:
                    return f'{m.group(0).strip()}   ({show(path)})'
    return ''


def cmd_callsites(a):
    project = scorer.session()[0]
    callee = known(a.addr)
    want = f'{callee:08x}'
    callers = {c: (project.retail(c), c) for c, r in project.rows.items() if want in r.get('calls', '').split()}
    if not callers:
        sys.exit(f'{callee:08X}: no direct caller in the function table (called through a pointer or a vtable)')
    floor = project.image.base
    sites = evidence.call_sites(callers, callee, floor, _in_image(project))
    pops = _pops(project)(callee)
    decl = _declaration(project, callee)
    conv = project.rows[callee].get('conv', '')
    print(f'{callee:08X}: {len(sites)} call site(s) in {len(callers)} function(s); returns with '
          + (f'ret {pops:#x}' if pops else 'ret') + (f'; register arguments at entry: {conv}' if conv else ''))
    if decl:
        print(f'  declared: {decl}')
    slots, regs, lines = evidence.summarise_sites(sites, pops)
    for line in lines:
        print('  ' + line)
    for n in sorted(slots):
        print(f'  arg {n + 1}: ' + ', '.join(f'{k} x{c}' for k, c in slots[n].most_common()))
    for r in sorted(regs):
        print(f'  {r}: ' + ', '.join(f'{k} x{c}' for k, c in regs[r].most_common()))
    print('sites (arguments first to last; registers set since the previous call):')
    for caller, at, args, r, cleans in sites[:a.top]:
        unit = scorer.tree_unit(caller)
        mark = 'matched' if unit and project.relative(unit).startswith(project.relative(project.matched_dir)) \
            else 'open'
        print(f'  {caller:08X}+{at - caller:#x} ({mark}): (' + '; '.join(args) + ')'
              + (''.join(f'  {k}={d}' for k, d in sorted(r.items()) if k in ('ecx', 'edx')))
              + (f'  caller pops {cleans:#x}' if cleans else ''))
    if len(sites) > a.top:
        print(f'  ... {len(sites) - a.top} more (--top)')
    print('Read the order of the arguments off the matched callers: a matched caller shows how the source wrote '
          'the call. When the prototype changes, change the definition and every call site the same way.')


def cmd_calls(a):
    if a.all:
        return _calls_all(a)
    if a.addr is None:
        sys.exit('error: give ADDR, or --all')
    project = scorer.session()[0]
    verdict, v, rx, ry, ops = _sides(a.addr, source(a))
    found = evidence.call_set(rx, ry, ops, a.window, code_target(project))
    if not found:
        print('no calls on either side')
        return
    rank = sorted(found.items(), key=lambda kv: (-(kv[1]['retail'] != kv[1]['ours']), -kv[1]['blame'],
                                                  _name(project, kv[0])))
    width = max(16, max(len(_name(project, t)) for t in found))
    print(f'{"target":<{width}} retail ours  differing-around  setup')
    for t, e in rank:
        print(f'{_name(project, t):<{width}} {e["retail"]:>6} {e["ours"]:>4}  {e["blame"]:>16}  {e["setup"]}')
    print()
    for name in guessed(verdict):
        print(f'- {name}: nothing maps it (not the unit, the shared table or any unit\'s sym line), so its address '
              'is the one retail has at the same place: calls of it agree with retail by construction.')
    for t, e in rank:
        n = _name(project, t)
        if t == evidence.UNRESOLVED:
            print(f'- ours calls {e["ours"]}x a symbol the match gives no address (the problems of `xbx score` name '
                  'it): declare it as the tree does, or map it, before reading anything else here.')
            continue
        if isinstance(t, evidence.Indirect):
            if e['retail'] != e['ours']:
                print(f'- indirect {n}: called {e["retail"]}x by retail and {e["ours"]}x by ours: identical call '
                      'blocks merged on one side and kept apart on the other, or a call through another slot.')
            if e['setup'] == 'order':
                print(f'- indirect {n}: set up with retail\'s instructions in another order: the argument order '
                      'of that call, or of the expression that fetches its target.')
            continue
        if e['retail'] and not e['ours']:
            print(f'- {n}: retail calls it {e["retail"]}x, ours never: our compile expanded it inline (its body '
                  'is visible here: defined in this unit, or `inline` in a header), or the call is missing. '
                  'Make the compiler see only its declaration.')
        elif e['ours'] and not e['retail']:
            print(f'- {n}: ours calls it {e["ours"]}x, retail never: retail expanded it here. Write it as an '
                  'inline helper the compiler can see (and check that retail\'s code at that point is its body), '
                  'or spell its body out in place.')
        elif e['retail'] != e['ours']:
            print(f'- {n}: called {e["retail"]}x by retail and {e["ours"]}x by ours: one call site is inlined on one '
                  'side, or a branch is duplicated or merged.')
        if e['setup'] == 'order':
            print(f'- {n}: the instructions setting up a call are retail\'s, in another order: the argument order '
                  f'of the call (see `xbx callsites {t:08X}`) or of an expression inside it.')
    top = [(t, e) for t, e in rank if isinstance(t, int) and e['retail'] and e['ours'] and e['blame']]
    if top:
        t, e = max(top, key=lambda kv: kv[1]['blame'])
        print(f'- most differing instructions around the calls of {_name(project, t)} ({e["blame"]}): when the body '
              f'around them already reads right, the callee\'s prototype is the suspect: `xbx callsites {t:08X}`.')


def code_target(project):
    """is_code for evidence.call_set: whether an address is in one of the image's code sections."""
    def is_code(t):
        sec = project.image.section_at(t)
        return sec is not None and sec.name in project.code_sections
    return is_code


def call_gaps(found):
    """[(target, retail count, ours count)] of the targets the two sides call a different number of times."""
    return [(t, e['retail'], e['ours']) for t, e in found.items() if e['retail'] != e['ours']]


def _calls_all(a):
    """One line per non-matching unit whose call counts differ: the targets, retail/ours."""
    import contextlib, io
    project = scorer.session()[0]
    items = [(addr, path) for addr, path in project.units('nonmatching')
             if addr in project.rows]
    shown = 0
    for addr, path in items:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                verdict, v, rx, ry, ops = _sides(addr, path)
        except SystemExit as e:
            print(f'{addr:08X} skipped: {str(e.code).splitlines()[-1].strip() if e.code else "no code"}')
            continue
        except ToolError as e:
            print(f'{addr:08X} skipped: {str(e).splitlines()[0] if str(e) else "the compile failed"}')
            continue
        found = evidence.call_set(rx, ry, ops, a.window, code_target(project))
        gaps = sorted(call_gaps(found), key=lambda g: _name(project, g[0]))
        guess = guessed(verdict)
        if gaps or guess:
            shown += 1
            total = lambda side: sum(e[side] for e in found.values())
            print(f'{addr:08X} {total("retail")} {total("ours")} '
                  + ' '.join(f'{_name(project, t)}:{r}/{o}' for t, r, o in gaps)
                  + (f'  guessed: {" ".join(guess)}' if guess else ''))
    print(f'{shown} of {len(items)} units call some target a different number of times (retail/ours), or use '
          'a name only retail\'s bytes give an address; `xbx calls ADDR` reads one.')


def cmd_frame(a):
    verdict, v, rx, ry, ops = _sides(a.addr, source(a))
    project = scorer.session()[0]
    pops = _pops(project)
    f = evidence.frame_cells(rx, ry, ops, pops, pops)
    from . import asm
    print(f'frame: retail sub esp {asm.frame(asm.decode(bytes(verdict.retail), a.addr, floor=project.image.base)):#x}'
          f', ours {asm.frame(asm.ours(verdict.ours, verdict.mask, project.image.base)):#x}; '
          f'most locals sit at ours = retail {f["shift"]:+#x}')
    print(f'{"retail":>9} {"ours":>9}  size   refs r/o  votes')
    for p, q, size, nr, no, votes in f['pairs']:
        flag = '' if (q - p == f['shift'] or p >= 0) else '  MOVED'
        if p >= 0 and q != p:
            flag = '  ARGUMENT CELL DIFFERS'
        print(f'{evidence.cell_name(p):>9} {evidence.cell_name(q):>9}  {size:>4}  {nr:>3}/{no:<3}  {votes:>4}{flag}')
    if f['retail_only']:
        print('only retail uses: ' + ' '.join(evidence.cell_name(c) for c in f['retail_only']))
    if f['ours_only']:
        print('only ours uses:   ' + ' '.join(evidence.cell_name(c) for c in f['ours_only']))
    for p, p2 in f['swaps']:
        print(f'- retail {evidence.cell_name(p)} and {evidence.cell_name(p2)} are exchanged in ours.')
    if any(q - p != f['shift'] for p, q, *_ in f['pairs'] if p < 0) or f['retail_only'] or f['ours_only']:
        print('How MSVC 7.1 was seen to lay out a frame (check it on your compiler): locals are packed in order of '
              'size (smaller first), then use count (more uses first), then declaration order; a local whose '
              'lifetime does not overlap an earlier one reuses its slot (a block scope makes that possible); '
              'past about 0x80 bytes of locals the slots are sorted by uses per byte. So to move a local: give '
              'it more or fewer uses (a value read twice against held in a local), narrow or widen its scope, '
              'change its type size, or merge two locals that hold the same thing.')


def cmd_blocks(a):
    verdict, v, rx, ry, ops = _sides(a.addr, source(a))
    project = scorer.session()[0]
    is_data = _is_data(project)
    bx, by = evidence.global_blocks(rx, is_data), evidence.global_blocks(ry, is_data)
    gx, gy = evidence.absolute_globals(rx, is_data), evidence.absolute_globals(ry, is_data)
    if not bx and not by:
        print('neither side reaches a global through a base register')
    for side, blocks, other_abs, other_blocks in (('retail', bx, gy, by), ('ours', by, gx, bx)):
        for base, disps in sorted(blocks.items()):
            end = base + max(disps) + 4
            direct = sorted(g for g in other_abs if base <= g < end)
            print(f'{side}: base {_name(project, base)} in a register, fields +' + ' +'.join(f'{d:#x}' for d in disps)
                  + (f'; the other side names {len(direct)} of these addresses directly' if direct else ''))
            if side == 'retail' and base not in other_blocks:
                print(f'- retail treats {base:#x}..{end:#x} as one object: declare one struct (or array) global '
                      f'covering the whole block at data_{base:08X} and reach the fields through it, in place of '
                      'separate globals; if the project already declares them separately, fold them all.')
            if side == 'ours' and base not in other_blocks:
                print(f'- ours reaches {base:#x}.. through a register where retail names each address: retail '
                      'read these as separate globals (or through a constant address the compiler folded).')
    near = collections.Counter()
    for g in sorted(set(gx) | set(gy)):
        near[g & ~0xFF] += 1
    groups = [k for k, n in near.items() if n >= 3]
    if groups:
        print('globals retail or ours name directly, grouped by 0x100: ' + ', '.join(
            f'{k:#x} ({near[k]})' for k in sorted(groups)))


def cmd_search(a):
    if getattr(a, 'fakematch', False):
        from . import mutators
        mutators.FAKEMATCH = True
    from . import search
    only = set(a.only.split(',')) if a.only else None
    try:
        s = search.Search(known(a.addr), a.start, a.time_limit, a.beam, a.seed, only, also=a.also or (),
                          ancestors=a.ancestors, pairs=a.pairs, stall=a.stall)
    except ValueError as e:
        sys.exit(f'error: {e}')
    best = s.run()
    if best is not None:
        print(f'best: {s.show(best)}  (files and log in {show(s.out)})')


def list_line(line):
    """One line of a search-all list: ADDR [START_FILE [ALSO_FILE...]] -> (addr, start, [also])."""
    parts = line.split()
    return address(parts[0]), (parts[1] if len(parts) > 1 else None), parts[2:]


def search_result(text):
    """What a search's output says: start, best (with its tags), candidates, last file written, the
    outside-the-body hint, declaration conflicts, and the last line when there is no result line."""
    m = re.search(r'== done \S+: start (.*?) -> best (.*?) in (\d+)s, (\d+) candidates', text)
    files = re.findall(r'^(?:\S+ )?(best_\d+\.\w+|flag_\d+\.\w+): ', text, re.M)    # the log file's lines start with the time
    hint = re.search(r'HINT: (the difference points outside.*)', text)
    conflicts = re.findall(r'^\s*CONFLICT: (.*)$', text, re.M)
    r = dict(start=m.group(1) if m else None, best=m.group(2) if m else None,
             candidates=int(m.group(4)) if m else 0, file=files[-1] if files else None,
             note='', outside=hint.group(1) if hint else '', conflicts=conflicts)
    if not m and re.search(r'^\S+: the start is already a MATCH', text, re.M):
        r['start'] = r['best'] = 'MATCH' + (' CONFLICT' if conflicts else '')
    elif not m:
        r['note'] = (text.strip().splitlines() or ['no output'])[-1][:200]
    return r


def cmd_search_all(a):
    """Works a park list: one search per address (each in its own process, up to --workers
    at a time, each started through --wrap when given), then a ranked summary."""
    import json, shlex, subprocess, time
    from concurrent.futures import ThreadPoolExecutor
    project = scorer.session()[0]
    jobs = []
    with open(a.list, encoding='utf-8') as f:
        for line in f:
            line = line.split('#')[0].strip()
            if not line:
                continue
            addr, start, also = list_line(line)
            if start is None and scorer.tree_unit(addr) is None:
                print(f'{addr:08X}: no unit in the tree and no start file given; skipped', file=sys.stderr)
                continue
            jobs.append((addr, start, also))
    out = os.path.join(project.out, 'search-all')
    os.makedirs(out, exist_ok=True)
    wrap = shlex.split(a.wrap) if a.wrap else []

    def one(job):
        addr, start, also = job
        cmd = wrap + [sys.executable, '-m', 'xbx.cli', 'search', f'{addr:08X}', '--time-limit', str(a.budget)]
        if start:
            cmd += ['--start', start]
        if also:
            cmd += ['--also'] + also
        t0 = time.time()
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=a.budget * 4 + 600)
        text = p.stdout + p.stderr
        with open(os.path.join(out, f'{addr:08X}.log'), 'w', encoding='utf-8') as f:
            f.write(text)
        r = search_result(text)
        r.update(addr=f'{addr:08X}', seconds=round(time.time() - t0),
                 file=os.path.join(project.workdir(addr), 'search', r['file']) if r['file'] else None)
        print(f"{r['addr']}  {r['start'] or '-'}  ->  {r['best'] or r['note']}", flush=True)
        return r

    with ThreadPoolExecutor(max(1, a.workers)) as ex:
        results = list(ex.map(one, jobs))

    def rank(r):
        b = r['best'] or ''
        if b.startswith('MATCH'):
            return (0, len(b))                  # a MATCH with no tag first
        g = re.search(r'dist (\d+)', b)
        g0 = re.search(r'dist (\d+)', r['start'] or '')
        gain = (int(g0.group(1)) - int(g.group(1))) if g and g0 else 0
        return (1, -gain, int(g.group(1)) if g else 10 ** 6)
    results.sort(key=rank)
    matches = [r for r in results if (r['best'] or '').startswith('MATCH')]
    tagged = collections.Counter(t for r in matches for t in r['best'].split()[1:])
    lines = [f'{len(results)} functions, {len(matches)} MATCH'
             + ''.join(f', {n} of them {t}' for t, n in sorted(tagged.items()))
             + f', budget {a.budget:.0f}s each', '']
    if tagged:
        lines += ['UNCHECKED: the equivalence check could not read the start, so only the text rules held the '
                  'candidates back: read the MATCH against the start. CONFLICT: it declares an address otherwise '
                  'than a matched unit (xbx match --strict refuses it). UNLISTED: it uses a steering form that '
                  'is not on the owner\'s fakematch list by name: report it before opening a PR.', '']
    for r in results:
        lines.append(f"{r['addr']}  {r['start'] or '-':>36}  ->  {r['best'] or r['note']}"
                     + (f"   {show(r['file'])}" if r['file'] else '')
                     + (f"\n          {r['outside']}" if r['outside'] else '')
                     + ''.join(f"\n          CONFLICT: {c}" for c in r['conflicts']))
    with open(os.path.join(out, 'summary.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    with open(os.path.join(out, 'summary.json'), 'w', encoding='utf-8') as f:
        json.dump(results, f, indent=1)
    print('\n'.join([''] + lines + ['', f'summary in {show(os.path.join(out, "summary.txt"))}']))


def parser():
    p = argparse.ArgumentParser(prog='xbx', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    for name in ('score', 'diff', 'try', 'history', 'exemplars', 'idiom'):
        q = sub.add_parser(name)
        q.add_argument('addr', type=address, metavar='ADDR')
        if name == 'score':
            q.add_argument('files', nargs='*', metavar='FILE', help='variant files (default: the unit in the tree)')
            q.add_argument('-q', '--quiet', action='store_true', help='one line per file')
        elif name == 'try':
            q.add_argument('files', nargs=1, metavar='VARIANTS.txt')
            q.add_argument('--start', metavar='BASE.cpp',
                           help='each variant is a function body, put into this unit (default: each is a complete unit)')
            q.add_argument('-v', '--verbose', action='store_true', help='the problems of each variant')
        elif name == 'history':
            q.add_argument('--top', type=int, default=40, help='how many variants')
        else:
            q.add_argument('file', nargs='?', metavar='FILE', help='a variant file (default: the unit in the tree)')
            if name == 'idiom':
                q.add_argument('--top', type=int, default=5, help='matched functions shown per instruction')
    q = sub.add_parser('triage')
    q.add_argument('items', nargs='*', metavar='ADDR|FILE', help='addresses or unit files (default: the non-matching tier)')
    q.add_argument('--owner', help='owner prefix of the units to triage (e.g. game)')
    q.add_argument('--limit', type=int, default=0, help='only the first N units')
    q = sub.add_parser('callsites')
    q.add_argument('addr', type=address, metavar='ADDR')
    q.add_argument('--top', type=int, default=30, help='call sites listed (default 30)')
    for name in ('calls', 'frame', 'blocks'):
        q = sub.add_parser(name)
        q.add_argument('addr', type=address, metavar='ADDR', nargs='?' if name == 'calls' else None)
        q.add_argument('file', nargs='?', metavar='FILE', help='a variant file (default: the unit in the tree)')
        if name == 'calls':
            q.add_argument('--window', type=int, default=8, help='instructions counted before and after a call')
            q.add_argument('--all', action='store_true',
                           help='every non-matching unit: one line each where the call counts differ')
    q = sub.add_parser('search')
    q.add_argument('addr', type=address, metavar='ADDR')
    q.add_argument('--start', metavar='FILE', help='the unit to start from (default: the unit in the tree)')
    q.add_argument('--time-limit', type=float, default=1200, metavar='S', help='seconds (default 1200)')
    q.add_argument('--beam', type=int, default=6, metavar='N')
    q.add_argument('--seed', type=int, default=0)
    q.add_argument('--pairs', type=float, metavar='P',
                   help='share of candidates that get two mutations before they are scored (default 0.3)')
    q.add_argument('--stall', type=int, metavar='N',
                   help='candidates without a gain before starting again from varied states (default 400; 0 never)')
    q.add_argument('--only', help='comma-separated mutator names (workbench/mutators.py NAMES)')
    q.add_argument('--also', nargs='+', metavar='FILE', help='more starting points (other drafts of the same unit)')
    q.add_argument('--ancestors', type=int, default=4, metavar='N',
                   help='also start from the N best variants of the function in the ledger (default 4)')
    q.add_argument('--fakematch', action='store_true',
                   help='also make and keep steering variants (steering.py: one-pass loops, volatile reads, copies); '
                        'a result needs a // FAKEMATCH: note and a project that allows it')
    q = sub.add_parser('search-all')
    q.add_argument('--list', required=True, metavar='FILE',
                   help='one function per line: ADDR [START_FILE [ALSO_FILE...]] (the extra files go to --also); # starts a comment')
    q.add_argument('--budget', type=float, default=300, metavar='S', help='seconds per function (default 300)')
    q.add_argument('--workers', type=int, default=1, metavar='N', help='searches at a time (default 1)')
    q.add_argument('--wrap', metavar='CMD', help="a command prefix for each search, e.g. a memory gate: "
                   "--wrap 'memgate --need 1 --'")
    return p


def main(argv=None):
    a = parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        globals()['cmd_' + a.cmd.replace('-', '_')](a)
    except (project_module.ProjectError, ToolError) as e:
        sys.exit(f'error: {e}')
    except BrokenPipeError:
        pass
    except OSError as e:                               # a variant file that is not there
        sys.exit(f'error: {e.filename}: {e.strerror}' if e.filename else f'error: {e}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
