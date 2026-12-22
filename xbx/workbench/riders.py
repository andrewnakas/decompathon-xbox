"""`xbx riders`: which open functions need the body of a function they call.

VC7 uses what it can see of a callee in the same source file: whether it keeps
a pointer it is given, which registers and globals it leaves alone. A function
whose callee sat in its own source file can therefore be out of reach until
the callee's body is in the unit too (a rider). This probe shows the compiler
the body of each callee that has a unit, one at a time and then all together,
with the callee's own callees behind it, and measures what that changes.

    xbx riders [ADDR...]             default: every unit of the non-matching tier
    xbx riders --show ADDR CALLEE... print a composed source

Every unit declares its own types, so a callee's whole text goes into a
namespace of its own and a forwarder with the caller's declaration calls it.
That makes the composed text a probe and never a unit: write a hit by hand,
with one set of types, and prove it with `xbx match --strict`. A constructor or
destructor (a callee both units give the address by a sym line) is also tried
as a unit would have it, its definition behind the caller's own classes. A callee marked
`n` has no matched unit yet: it has to match before it may ride along.
"""
import argparse, multiprocessing, os, re, sys

from ..toolchain import ToolError
from . import scorer

WORD = r'(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])'
SCALAR = re.compile(r'^(const\s+)?(unsigned\s+|signed\s+)?(int|long|short|char|float|double|bool|__int64|unsigned|signed)'
                    r'(\s+(int|long|short|char))?(\s+const)?$')


class No(Exception):
    pass


def blank(s):
    """The text with comments and literals blanked, same length."""
    return re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'',
                  lambda m: re.sub(r'[^\n]', ' ', m.group(0)), s, flags=re.S)


def close(b, i, o='(', c=')'):
    d = 0
    for j in range(i, len(b)):
        d += (b[j] == o) - (b[j] == c)
        if d == 0:
            return j
    raise No('unbalanced')


def declarations(src, name):
    """Every declaration or definition of `name`: dict(cls, ret, conv, params, start, end, body)."""
    b, out, stack, start = blank(src), [], [], 0
    i = 0
    while i < len(b):
        ch = b[i]
        if ch == '{':
            head = b[start:i]
            m = re.search(r'\b(?:struct|class)\s+(\w+)\s*(?::[^{;]*)?$', head)
            if m or re.search(r'\bextern\s*$|\bnamespace\b[^;]*$', head):
                stack.append(m.group(1) if m else None)
                start = i + 1
            else:
                j = close(b, i, '{', '}')
                one(src, b, name, start, i, j, stack, out)
                i = j
                start = i + 1
        elif ch == '}':
            if stack:
                stack.pop()
            start = i + 1
        elif ch == ';':
            one(src, b, name, start, i, None, stack, out)
            start = i + 1
        i += 1
    return out


def one(src, b, name, s, e, body, stack, out):
    head = b[s:e]
    m = re.search(WORD % name + r'\s*\(', head)
    if not m:
        return
    p = s + m.end() - 1
    q = close(b, p)
    if q > e or '=' in head[:m.start()]:
        return
    pre = ' '.join(head[:m.start()].split())
    pre = re.sub(r'^(?:public|private|protected)\s*:\s*', '', pre)
    cls = next((c for c in reversed(stack) if c), None)
    k = re.search(r'(\w+)\s*::\s*$', pre)
    if k:
        cls, pre = k.group(1), pre[:k.start()].strip()
    toks = set(pre.split())
    conv = next((c for c in ('__stdcall', '__fastcall', '__cdecl') if re.search(r'\b%s\b' % c, pre)), '')
    ret = re.sub(r'\b(extern|static|virtual|inline|__forceinline|__inline|__stdcall|__fastcall|__cdecl)\b|"\s*C?\s*"', ' ', pre)
    out.append(dict(cls=cls, ret=' '.join(ret.split()), conv=conv, virtual='virtual' in toks, static='static' in toks,
                    params=[' '.join(x.split()) for x in split(b[p + 1:q])], tail=b[q + 1:e].strip(),
                    start=s + (len(head) - len(head.lstrip())), name=s + m.start(), end=e, body=body))


def split(text):
    out, d, cur = [], 0, ''
    for ch in text:
        d += (ch in '(<[') - (ch in ')>]')
        if ch == ',' and d == 0:
            out.append(cur)
            cur = ''
        else:
            cur += ch
    out.append(cur)
    out = [x.strip() for x in out]
    return [] if out in ([''], ['void']) else out


def kind(p):
    """(kind, type) of a parameter or return type written with or without a name."""
    p = re.sub(r'\s*=.*$', '', p).strip()
    if p == '...' or '(' in p:
        raise No('parameter ' + p)
    if '[' in p:
        p = re.sub(r'\w*\s*\[[^\]]*\]', '*', p, count=1)
        if '[' in p:
            raise No('array parameter')
        return 'ptr', p
    m = re.match(r'^(.*?[*&])\s*(const\s+)?(\w+)?$', p)
    if m:
        t = m.group(1).strip()
        return ('ref', t[:-1].strip()) if t.endswith('&') else ('ptr', t)
    if SCALAR.match(p):
        return 'val', p
    m = re.match(r'^(.*\S)\s+(\w+)$', p)
    if m and (SCALAR.match(m.group(1))):
        return 'val', m.group(1)
    if m and m.group(1) not in ('const', 'struct', 'unsigned'):
        return 'obj', m.group(1)
    return 'obj', p


def special(text, addr):
    """(whether it is a destructor, class) of the constructor or destructor a unit's sym line puts at addr, or None."""
    m = re.search(r'/\*\s*sym:\s*\?\?([01])(\w+)@@\S*\s*=\s*0x0*%x\s*\*/' % addr, text, re.I)
    return (m.group(1) == '1', m.group(2)) if m else None


def member(text, cls, destructor):
    """The declarations and definitions of a class's constructors, or of its destructor."""
    if destructor:
        return [d for d in declarations(text, '~' + cls) if d['cls'] == cls]
    return [d for d in declarations(text, cls) if d['cls'] == cls and not blank(text)[:d['name']].rstrip().endswith('~')]


def member_pair(caller, addr, callee):
    """(destructor, the caller's class, its declaration, the callee's class, its definition) of the constructor
    or destructor at addr in the two units."""
    a, b = special(caller, addr), special(callee, addr)
    if not a or not b or a[0] != b[0]:
        raise No('caller does not declare it')
    ds, fs = member(caller, a[1], a[0]), [d for d in member(callee, b[1], b[0]) if d['body']]
    if any(d['body'] for d in ds):
        raise No('already a rider')
    if not fs:
        raise No('no definition')
    ds = [d for d in ds if len(d['params']) == len(fs[-1]['params'])]
    if not ds:
        raise No('parameter counts differ')
    return a[0], a[1], ds[0], b[1], fs[-1]


def bases(text, cls):
    """The names of the classes a class derives from."""
    m = re.search(r'\b(?:struct|class)\s+%s\s*:([^{;]*)\{' % re.escape(cls), blank(text))
    return [re.sub(r'\b(?:public|private|protected|virtual)\b', '', x).strip() for x in m.group(1).split(',')] if m else []


def pasted(caller, addr, callee):
    """`caller` with the constructor or destructor at addr defined as `callee` defines it, in the caller's own types:
    the form a unit would have, when both declare the class alike."""
    destructor, cls, _, theirs, fd = member_pair(caller, addr, callee)
    text = callee[fd['start']:fd['body'] + 1]
    names = [(theirs, cls)] + list(zip(bases(callee, theirs), bases(caller, cls)))
    for old, new in names:
        text = re.sub(WORD % re.escape(old), new, text)
    have = set(re.findall(r'/\*\s*sym:\s*(\S+)', caller))
    syms = [m.group(0) for m in re.finditer(r'/\*\s*sym:\s*(\S+)\s*=\s*0x([0-9a-fA-F]+)\s*\*/', callee)
            if m.group(1) not in have and int(m.group(2), 16) != addr]
    return ''.join(x + '\n' for x in syms) + caller.rstrip('\n') + '\n\n' + text + '\n'


PLACEMENT = 'inline void *operator new(unsigned int, void *place) { return place; }'


def member_rider(caller, addr, callee, ns):
    """rider() for a constructor or destructor. The forwarder is the caller's own special member, so it also
    runs the caller's base constructors (with zeros) or destructors: a probe, as rider's is."""
    destructor, cls, cd, theirs, fd = member_pair(caller, addr, callee)
    text = callee[:fd['start']] + '__forceinline ' + callee[fd['start']:]
    text = re.sub(r'/\* (?:fuzzy|sym|const|cflags|flags):.*?\*/', '', text)
    glob = [PLACEMENT]
    text = hoisted(text, glob)
    fn, cn = nested(callee, theirs), nested(caller, cls)
    outer, inner, given = ['void *self'], [], ['(void *)this']
    for i, (c, f) in enumerate(zip(cd['params'], fd['params'])):
        (ck, _), (fk, ft) = kind(c), kind(f)
        ft = qualify(ft, theirs, fn)
        if fk == 'val':
            outer.append(f'{ft} a{i}')
            inner.append(f'a{i}')
            given.append(f'({ft})a{i}' if ck in ('ptr', 'val') else f'*({ft} *)&a{i}')
        else:
            outer.append(f'const void *a{i}')
            inner.append(f'({ft})a{i}' if fk == 'ptr' else f'*({ft} *)a{i}')
            given.append(f'(const void *)a{i}' if ck == 'ptr' else f'(const void *)&a{i}' if ck == 'ref' or fk == 'obj'
                         else f'*(const void **)&a{i}')
    name = f'member_{addr:08X}__a'
    does = f'(({theirs} *)self)->{theirs}::~{theirs}();' if destructor else f"::new (self) {theirs}({', '.join(inner)});"
    params, first = [], []
    for i, p in enumerate(cd['params']):
        k, t = kind(p)
        t = qualify(t, cls, cn)
        params.append(f'{t} &a{i}' if k == 'ref' else f'{t} a{i}')
    for b in bases(caller, cls) if not destructor else ():
        ctors = member(caller, b, False)
        if ctors and all(d['params'] for d in ctors):
            zeros = [(k, t) for k, t in map(kind, ctors[0]['params'])]
            first.append(f"{b}({', '.join(f'({t})0' if k in ('ptr', 'val') else f'*({t} *)0' for k, t in zeros)})")
    head = f"{cls}::{'~' if destructor else ''}{cls}({', '.join(params)})" + (' : ' + ', '.join(first) if first else '')
    return '\n'.join(glob) + (f"\nnamespace {ns} {{\n{text}\n__forceinline void {name}({', '.join(outer)}) {{ {does} }}\n}}\n"
                              f"{head} {{ {ns}::{name}({', '.join(given)}); }}\n")


def hoisted(text, glob):
    """text without its file-scope operator new and delete declarations and #includes, which go to glob."""
    def hoist(m):
        glob.append(m.group(0).strip())
        return ''
    if PLACEMENT in text:                       # a constructor behind this one
        text = text.replace(PLACEMENT, '')
        glob.append(PLACEMENT)
    # Only file-scope declarations (`void *__cdecl operator new(unsigned int size);`, `... throw();`) move up;
    # calls such as `p = (T *)operator new(n);` or `operator delete(p);` stay in the body.
    text = re.sub(r'^(?:extern\s+)?void\b[^\n;{}=()]*\boperator\s+(?:new|delete)\s*(?:\[\])?\s*\([^;{}]*\)[^\n;{}=]*;', hoist, text, flags=re.M)
    return re.sub(r'^\s*#\s*include[^\n]*', hoist, text, flags=re.M)


def rider(caller, name, callee, ns):
    ds = declarations(caller, name)
    if not ds:
        return member_rider(caller, int(name[5:], 16), callee, ns)
    if any(d['body'] for d in ds):
        raise No('already a rider')
    cd = ds[0]
    fs = [d for d in declarations(callee, name) if d['body']]
    if not fs:
        raise No('no definition')
    fd = fs[-1]
    if cd['virtual']:
        raise No('virtual in the caller')
    if len(cd['params']) != len(fd['params']):
        raise No('parameter counts differ')
    ck, fk = [kind(p) for p in cd['params']], [kind(p) for p in fd['params']]
    ckr = ('void', 'void') if cd['ret'] == 'void' else kind(cd['ret'])
    fkr = ('void', 'void') if fd['ret'] == 'void' else kind(fd['ret'])
    byval = 'obj' in (ckr[0], fkr[0])
    if byval and ckr[0] != fkr[0]:
        raise No('a class result on one side only')
    if 'ref' in (ckr[0], fkr[0]):
        raise No('returns a reference')
    inner = name + '__b'
    text = callee[:fd['start']] + '__forceinline ' + re.sub(r'\bstatic\b', '', callee[fd['start']:fd['name']]) + callee[fd['name']:]
    text = re.sub(r'/\* (?:fuzzy|sym|const|cflags|flags):.*?\*/', '', text)
    glob = []
    text = hoisted(text, glob)
    text = re.sub(WORD % name, inner, text)
    fn = nested(callee, fd['cls'])
    cn = nested(caller, cd['cls'])
    fk = [(k, qualify(t, fd['cls'], fn)) for k, t in fk]
    fkr = (fkr[0], qualify(fkr[1], fd['cls'], fn))
    ap, aa, ga = [], [], []
    for i, ((c, ct), (f, ft)) in enumerate(zip(ck, fk)):
        if f in ('ptr', 'ref'):
            ap.append(f'const void *a{i}')
            aa.append(f'({ft})a{i}' if f == 'ptr' else f'*({ft} *)a{i}')
            ga.append(f'(const void *)&a{i}' if c == 'ref' else f'*(const void **)&a{i}' if c == 'val' else f'(const void *)a{i}'
                      if c == 'ptr' else f'*(const void **)&a{i}')
        elif f == 'val':
            ap.append(f'{ft} a{i}')
            aa.append(f'a{i}')
            ga.append(f'({ft})a{i}' if c in ('ptr', 'val') else f'*({ft} *)&a{i}')
        else:
            ap.append(f'const void *a{i}')
            aa.append(f'*({ft} *)a{i}')
            ga.append(f'(const void *)&a{i}')
    member = fd['cls'] is not None and not fd['static']
    if member and cd['cls'] is None:
        raise No('member here, free function in the caller')
    target = f"(({fd['cls']} *)self)->{fd['cls']}::{inner}" if member else (f"{fd['cls']}::{inner}" if fd['cls'] else inner)
    ar = {'ptr': 'void *', 'void': 'void'}.get(fkr[0], fkr[1])
    ret = '' if fkr[0] == 'void' else 'return (void *)' if fkr[0] == 'ptr' else 'return '
    sig = ', '.join((['void *self'] if member else []) + ap)
    adapter = f"__forceinline {ar} {name}__a({sig}) {{ {ret}{target}({', '.join(aa)}); }}"
    if byval:
        sig = ', '.join(['void *out'] + (['void *self'] if member else []) + ap)
        adapter = f"__forceinline void {name}__a({sig}) {{ *({qualify(scoped(fd), fd['cls'], fn)} *)out = {target}({', '.join(aa)}); }}"
    args = ', '.join((['(void *)this'] if member else []) + ga)
    back = ''
    if ckr[0] != 'void':
        if fkr[0] == 'void':
            raise No('void here, a value in the caller')
        back = f"return ({cd['ret']})"
    cs = []
    for i, (p, (k, t)) in enumerate(zip(cd['params'], ck)):
        if k == 'obj' and cd['cls'] and re.match(r'^(const_)?iterator$', t):
            t = f"{cd['cls']}::{t}"
        cs.append(f'{t} &a{i}' if k == 'ref' else f'{t} a{i}')
    owner = cd['cls'] + '::' if cd['cls'] else ''
    tail = ' const' if re.search(r'\bconst\b', cd['tail']) else ''
    if byval:
        rt = qualify(scoped(cd), cd['cls'], cn)
        return '\n'.join(glob) + (f"\nnamespace {ns} {{\n{text}\n{adapter}\n}}\n{rt} {cd['conv']} {owner}{name}({', '.join(cs)}){tail} "
                                  f"{{ union {{ char raw[sizeof({rt})]; int align; }} out; "
                                  f"{ns}::{name}__a({', '.join(['&out'] + ([args] if args else []))}); return *({rt} *)&out; }}\n")
    fwd = f"{qualify(cd['ret'], cd['cls'], cn)} {cd['conv']} {owner}{name}({', '.join(cs)}){tail} {{ {back}{ns}::{name}__a({args}); }}"
    return '\n'.join(glob) + f'\nnamespace {ns} {{\n{text}\n{adapter}\n}}\n{fwd}\n'


def nested(text, cls):
    """The type names class `cls` declares inside its own body (`struct Node`, `typedef ... Value;`, enums)."""
    if not cls:
        return set()
    out = set()
    for m in re.finditer(r'\b(?:struct|class|union)\s+%s\b[^;{]*\{' % re.escape(cls.split('::')[-1]), text):
        depth, i = 1, m.end()
        start = i
        while i < len(text) and depth:
            depth += {'{': 1, '}': -1}.get(text[i], 0)
            i += 1
        body, flat, d = text[start:i - 1], [], 0
        for ch in body:                       # keep only the class's own level
            if ch == '{':
                d += 1
                flat.append(' { ')
                continue
            if ch == '}':
                d -= 1
                flat.append(' } ')
                continue
            if d == 0:
                flat.append(ch)
        top = ''.join(flat)
        out.update(re.findall(r'\b(?:struct|class|union|enum)\s+(\w+)\s*\{', top))
        out.update(re.findall(r'\btypedef\b[^;]*?\b(\w+)\s*;', top))
    return out


def qualify(t, cls, names):
    """Type text `t` with each name in `names` (types nested in `cls`) written as cls::name."""
    if not cls or not names:
        return t
    return re.sub(r'(?<![\w:])(%s)\b' % '|'.join(sorted(map(re.escape, names))), cls + r'::\1', t)


def scoped(d):
    """The result type of a declaration, with the class in front when the class declares it."""
    t = re.sub(r'\bconst\b', '', d['ret']).strip()
    return f"{d['cls']}::{t}" if d['cls'] and '::' not in t and re.match(r'^(const_)?iterator$', t) else t


def compose(caller, callees):
    """`caller`'s unit text with the body of each of `callees`, [(name, unit text)], in view."""
    body = re.sub(r'^/\* fuzzy: [0-9.]+ \*/\n', '', caller, flags=re.M)
    adds = ''.join(rider(body, n, s, f'r{i}') for i, (n, s) in enumerate(callees))
    if PLACEMENT in adds:
        adds = PLACEMENT + '\n' + adds.replace(PLACEMENT + '\n', '')
    return body.rstrip('\n') + '\n\n' + adds


# ------------------------------------------------------------------ the sweep

DEPTH = 3          # how many calls deep a callee's own callees are added
LIMIT = 14         # bodies added behind one callee


def call_table(rows):
    """(callees by function, callers by function) from the function table's `calls` column."""
    calls, callers = {}, {}
    for addr, row in rows.items():
        calls[addr] = [int(c, 16) for c in dict.fromkeys((row.get('calls') or '').split())]
        for c in calls[addr]:
            callers.setdefault(c, set()).add(addr)
    return calls, callers


def source(addr):
    """(text, whether it is matched) of a function's unit, or (None, False)."""
    path = scorer.tree_unit(addr)
    if path is None:
        return None, False
    return scorer.read(path), os.path.dirname(path) == scorer.session()[0].matched_dir


def name_of(addr):
    return f'func_{addr:08X}'


def chain(addr, calls, ok, depth, seen, read=source):
    """(text of `addr` with its own callees' bodies behind it, how many were added)."""
    text = read(addr)[0]
    if not text or not depth:
        return text, 0
    parts, n = [], 0
    for c in calls.get(addr, ()):
        if c in seen or n >= LIMIT or not ok(addr, c):
            continue
        sub, k = chain(c, calls, ok, depth - 1, seen | {c}, read)
        parts.append((name_of(c), sub))
        n += 1 + k
    return (compose(text, parts), n) if parts else (text, 0)


def probe(addr):
    """[(addr, what was added, vector or None, why not)] for one function; the first entry is the unit as it is."""
    calls, callers = call_table(scorer.session()[0].rows)
    text = source(addr)[0]
    out = []

    def score(variant, note):
        try:
            v = scorer.score_text(addr, variant, origin='riders', note=note, keep=False)
        except (ToolError, OSError, ValueError) as e:
            return None, f'{type(e).__name__}: {e}'.splitlines()[0][:110]
        if 'error' in v:
            line = next((l for l in v['error'].splitlines() if 'error' in l), v['error'])
            return None, re.sub(r'^.*?: ', '', line.strip())[:110]
        return {k: v[k] for k in ('dist', 'sem', 'lock', 'match')}, ''

    def add(variant, what):
        v, why = score(variant, what)
        out.append((addr, what, v, why))
        return v

    if not add(text, 'as it is'):
        return out
    good = []
    for c in calls[addr]:
        body, matched = source(c)
        if c == addr or not body:
            continue
        what = f'{c:X}' + ('' if matched else 'n')
        try:
            variant = compose(text, [(name_of(c), body)])
        except No as e:
            out.append((addr, what, None, f'skipped: {e}'))
            continue
        if not declarations(text, name_of(c)):       # a constructor or destructor: in the caller's own types too
            add(pasted(text, c, body), what + ' in the caller\'s types')
        if add(variant, what):
            good.append((c, what, body))
    if len(good) > 1:
        add(compose(text, [(name_of(c), b) for c, _, b in good]), 'all ' + '+'.join(w for _, w, _ in good))
    known = {}

    def ok(x, c):
        """Whether `c` can be added behind `x` at all."""
        if (x, c) not in known:
            a, b = source(x)[0], source(c)[0]
            known[x, c] = False
            if a and b and x != c:
                try:
                    known[x, c] = 'error' not in scorer.score_text(x, compose(a, [(name_of(c), b)]), origin='riders',
                                                                   note='pair', keep=False)
                except (No, ToolError, OSError, ValueError):
                    pass
        return known[x, c]

    deep, longer = [], False
    for c, what, body in good:
        try:
            sub, n = chain(c, calls, ok, DEPTH, {addr, c})
        except No:
            sub, n = body, 0
        deep.append((name_of(c), sub if n else body))
        if n:
            longer = True
            add(compose(text, [(name_of(c), sub)]), f'{what} and {n} behind it')
    if longer and len(good) > 1:
        add(compose(text, deep), 'all, each with its own callees')
    return out


def best(results):
    """(the unit's own vector, what helped most, its vector), or None when nothing did."""
    base = results[0][2]
    if not base:
        return None
    key = lambda r: (not r[2]['match'], r[2]['dist'], r[2]['sem'])          # noqa: E731
    tried = [r for r in results[1:] if r[2]]
    if not tried:
        return None
    top = min(tried, key=key)
    return (base, top[1], top[2]) if key(top) < key(results[0]) else None


def fmt(v):
    return 'MATCH' if v['match'] else f"dist {v['dist']:g} sem {v['sem']:g}"


def main(argv=None):
    ap = argparse.ArgumentParser(prog='xbx riders', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('addrs', nargs='*', type=lambda s: int(s, 16), metavar='ADDR')
    ap.add_argument('--workers', type=int, default=1, help='functions at a time (default 1)')
    ap.add_argument('--show', action='store_true', help='print the source composed of ADDR and the callees after it')
    ap.add_argument('-v', '--verbose', action='store_true', help='every variant, not only the best of each function')
    a = ap.parse_args(argv)
    project = scorer.session()[0]
    if a.show:
        if len(a.addrs) < 2:
            ap.error('--show takes a function and at least one callee')
        missing = [x for x in a.addrs if not source(x)[0]]
        if missing:
            ap.error('no unit for ' + ' '.join(f'{x:08X}' for x in missing))
        try:
            print(compose(source(a.addrs[0])[0], [(name_of(c), source(c)[0]) for c in a.addrs[1:]]))
        except No as e:
            sys.exit(f'error: {e}')
        return 0
    todo = a.addrs or [x for x in sorted(project.rows) if os.path.exists(project.unit_path(x, 'nonmatching'))]
    for x in todo:
        if x not in project.rows or not source(x)[0]:
            ap.error(f'{x:08X} has no unit')
    hits = []
    with multiprocessing.Pool(max(1, a.workers), maxtasksperchild=8) as pool:
        for results in pool.imap_unordered(probe, todo):
            if a.verbose:
                for addr, what, v, why in results:
                    print(f'{addr:08X}  {fmt(v) if v else why:34}  {what}', flush=True)
            top = best(results)
            if top:
                hits.append((results[0][0],) + top)
    hits.sort(key=lambda h: (not h[3]['match'], h[3]['dist'] / max(h[1]['dist'], 1), h[0]))
    for addr, base, what, v in hits:
        print(f'{addr:08X}  {fmt(base):20} -> {fmt(v):20} with {what}')
    print(f'{len(todo)} functions, {len(hits)} closer with a callee in view, {sum(h[3]["match"] for h in hits)} matching')
    return 0


if __name__ == '__main__':
    sys.exit(main())
