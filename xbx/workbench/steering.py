"""Mutators that steer the compiler without changing what the code does: a value copied into a second
local, a local kept in memory, a loop that runs once. `xbx search --fakematch` adds them (STEERING);
a unit that keeps one needs a // FAKEMATCH: note, and review refuses them everywhere else.

Enumerations like mutators.py's: fn(body, cx) -> [(new body, note, helpers)]. What a mutator writes is
meant to compile (types come from the declarations, a declaration stays in reach of its uses) and to do
what the start does; equiv.py checks the second.
"""
import re
from . import permute_lib as permute
from .levers import arrays_of
from .mutators import Model, code, declaration, fresh, indent, mentions, unit, writes

MOST = 160          # candidates one mutator makes of one body (a sample of them when there are more)
RUN = 8             # statements a one-pass loop wraps at most, unless it wraps the rest of the block


def _some(out, cx):
    return [(b, n, ()) for b, n in (cx.rng.sample(out, MOST) if len(out) > MOST else out)]


def scalar(t, cx):
    """Whether a local of type t holds one value: a pointer, a number or a typedef of one."""
    return bool(t) and not t.endswith('&') and permute._scalar(t.strip(), cx.context)


def volatile_type(t):
    """`T` -> `volatile T`, `T *` -> `T *volatile`: the variable is volatile, not what it points to."""
    t = t.strip()
    return t + 'volatile' if t.endswith('*') else 'volatile ' + t


def variables(m, cx):
    """(name, type, line of the declaration or -1, first line, line after the last) of the parameters and of the
    locals declared by a line of their own, of scalar types."""
    out = []
    own = set()
    for i, l in enumerate(m.lines):
        d = declaration(l)
        if d and m.starts_statement(i) and not re.search(r'\bstatic\b', d.group('type')):
            t = ' '.join(d.group('type').split())
            own.add(d.group('name'))
            if scalar(t, cx) and not (d.group('init') or '').startswith('('):
                out.append((d.group('name'), t, i, i + 1, m.close[m.opener[i]]))
    for n, t in permute.declared_types('', cx.context).items():
        if n != 'this' and n not in own and scalar(t, cx):
            out.append((n, t, -1, 0, len(m.lines)))
    return out


def _name(n):
    return re.compile(r'(?<![\w.])(?<!->)(?<!::)%s\b(?!\s*::)' % re.escape(n))


def _swap_name(line, old, new):
    """line with each use of the variable old outside comments and literals replaced."""
    for g in reversed(list(_name(old).finditer(code(line)))):
        line = line[:g.start()] + new + line[g.end():]
    return line


def alias_temp(body, cx):
    """`T x2 = x;` before a statement, x2 read there in place of x: in that statement alone, or as far as
    the end of the block or the next statement that writes x."""
    m, out = Model(body), []
    for x, t, at, first, last in variables(m, cx):
        t = re.sub(r'\bvolatile\b\s*', '', t).strip()
        t = re.sub(r'^const\s+(?!.*\*)|(?<=\*)\s*const$', '', t)
        name = fresh(body, x + '_alias')
        for op in m.blocks():
            sts = m.statements(op)
            fixed = [not writes(m.text(s, e), x) and not re.search(r'&\s*%s\b' % re.escape(x), code(m.text(s, e)))
                     for s, e in sts]
            for k, (s, e) in enumerate(sts):
                if s < first or e >= last or not fixed[k] or not mentions(m.text(s, e), x):
                    continue
                stop = k + 1
                while stop < len(sts) and fixed[stop]:
                    stop += 1
                ends = [(e, 'in one statement')]
                if stop > k + 1 and mentions(m.text(e + 1, sts[stop - 1][1]), x):
                    ends.append((sts[stop - 1][1], 'from there on'))
                for end, where in ends:
                    new = m.lines[:s] + [f'{indent(m.lines[s])}{permute._decl(t, name)} = {x};'] \
                        + [_swap_name(l, x, name) for l in m.lines[s:end + 1]] + m.lines[end + 1:]
                    out.append(('\n'.join(new), f'{x} read through a copy {where} at line {s}'))
    return _some(out, cx)


def volatile_local(body, cx):
    """A scalar local declared volatile, which keeps it in memory. Where its address is taken, the address
    is cast back to a plain pointer."""
    m, out = Model(body), []
    for x, t, at, first, last in variables(m, cx):
        if at < 0 or 'volatile' in t:
            continue
        l = m.lines[at]
        d = declaration(l)
        new = m.lines[:]
        new[at] = l[:d.start('type')] + permute._decl(volatile_type(t), x) + l[d.end('name'):]
        address = re.compile(r'(?<![\w)\]&])(\s*)&\s*%s\b(?!\s*(?:\.|->|\[))' % re.escape(x))
        for j in range(first, last):
            for g in reversed(list(address.finditer(code(new[j])))):
                new[j] = new[j][:g.end(1)] + f'({permute._pointer(t)})' + new[j][g.end(1):]
            for open_, close in reversed(permute._call_spans(new[j])):
                callee = re.search(r'(\w+)\s*$', code(new[j])[:open_])
                spans = permute._arg_spans(new[j], open_ + 1, close)
                for k in sorted(cx.refs(callee.group(1)) if callee else (), reverse=True):
                    if k < len(spans) and new[j][spans[k][0]:spans[k][1]].strip() == x:
                        a, b = spans[k]
                        new[j] = new[j][:a] + new[j][a:b].replace(x, f'({t} &){x}') + new[j][b:]
        if any(re.search(r'&\s*\w+\s*=\s*%s\s*;' % re.escape(x), code(l)) for l in new):
            continue                    # a reference bound to it would have to be volatile too
        out.append(('\n'.join(new), f'{x} volatile'))
    return _some(out, cx)


JUMPS_OUT = re.compile(r'\b(break|continue)\s*;')


def _leaves(m, s, e):
    """Whether a break or continue of the lines s..e belongs to a loop or switch around them."""
    inside = []
    for i in range(s, e + 1):
        c = code(m.lines[i]).strip()
        if re.match(r'(for|while|do|switch)\b', c):
            k = m.next_sig(i)
            if k in m.close:
                inside.append((k, m.close[k], c.startswith('switch')))
        g = JUMPS_OUT.search(c)
        if g and not any(a <= i <= b and (g.group(1) == 'break' or not switch) for a, b, switch in inside):
            return True
    return False


def one_pass_loop(body, cx):
    """A loop that runs once, kept until late as a block of its own: round one statement (compound ones and
    the lone statement of an `if` too), round a run of them, or empty before one. `for (int pass = 0; pass
    < 1; pass++)`, and for runs also a flag the body sets (`int once = 0; while (!once) { ...; once = 1; }`).
    `do { } while (0)` is gone before it matters, so it is not made. A local the loop declares and later lines
    read is declared before it. Single statements are all made, runs up to MOST: the place that works is
    often far from the difference."""
    m, u = Model(body), unit(body)
    singles, runs = [], []
    head = 'for (int {0} = 0; {0} < 1; {0}++)'.format(fresh(body, 'pass'))
    flag = fresh(body, 'once')

    def put(s, e, before, inner, note, out):
        ind = indent(m.lines[s])
        inner = [u + l if l.strip() else l for l in inner]
        forms = [([ind + head] + (inner if len(inner) == 1 else [ind + '{'] + inner + [ind + '}']), 'for')]
        if e > s:
            forms.append(([f'{ind}int {flag} = 0;', f'{ind}while (!{flag})', ind + '{'] + inner
                          + [f'{ind}{u}{flag} = 1;', ind + '}'], 'flag'))
        for lines, form in forms:
            out.append(('\n'.join(m.lines[:s] + before + lines + m.lines[e + 1:]), f'{note} in a one-pass loop ({form})', ()))

    for op in m.blocks():
        sts = m.statements(op)
        for a, (s, _) in enumerate(sts):
            ind = indent(m.lines[s])
            singles.append(('\n'.join(m.lines[:s] + [ind + head, ind + u + ';'] + m.lines[s:]),
                            f'empty one-pass loop before line {s}', ()))
            for b in range(a, len(sts)):
                if b - a >= RUN and b != len(sts) - 1:
                    continue
                e = sts[b][1]
                inside = None if _leaves(m, s, e) else _inside(m, op, s, e)
                if inside:
                    put(s, e, *inside, f'lines {s}-{e}', singles if a == b else runs)
    for i, l in enumerate(m.lines):             # `if (x)` or `else`, then one line without braces
        c, p = code(l).strip(), m.prev_sig(i)
        if p >= 0 and c.endswith(';') and not re.match(r'(break|continue|while|for|if|do)\b', c) \
                and re.match(r'(?:else|(?:else\s+)?if\b.*\)|for\b.*\))$', code(m.lines[p]).strip()):
            put(i, i, [], [l], f'line {i}', singles)
    return singles + (cx.rng.sample(runs, MOST) if len(runs) > MOST else runs)


def _inside(m, op, s, e):
    """(declarations to put before a loop round lines s..e of the block op, the lines inside it), or None
    when the lines cannot move into one."""
    before, inner = [], []
    rest = m.text(e + 1, m.close[op] - 1) if e + 1 < m.close[op] else ''
    for i in range(s, e + 1):
        l = m.lines[i]
        d = declaration(l) if m.opener[i] == op else None
        if d and mentions(rest, d.group('name')):
            t, init = d.group('type').strip(), d.group('init') or ''
            if t.endswith('&') or t.startswith('const') and '*' not in t or t.endswith('const') or init.startswith('('):
                return None
            before.append(indent(l) + permute._decl(t, d.group('name')) + ';')
            if init:
                inner.append(f'{indent(l)}{d.group("name")} {init.strip()};')
            continue
        if m.opener[i] == op and ARRAY.match(code(l)):
            return None                         # its reach would end with the loop
        inner.append(l)
    does = [l for l in inner if code(l).strip() and not (declaration(l) and not declaration(l).group('init'))]
    return (before, inner) if does else None


ARRAY = re.compile(r'\s*(?!return\b|delete\b)[A-Za-z_][\w\s\*]*?[\s\*](\w+)\s*\[[^;]*\]\s*(?:=[^;]*)?;')     # T name[n];


def places(line):
    """(start, end) of each variable, member and element a line of code names, and of the pointers and
    objects on the way to it: `p->a.b[i]` gives p, p->a, p->a.b, p->a.b[i] and i."""
    c, out = code(line), []
    for g in re.finditer(r'(?<![\w.])(?<!->)(?<!::)[A-Za-z_]\w*(?!\w|\s*(?:\(|::))', c):
        k = g.end()
        while k:
            out.append((g.start(), k))
            member = MEMBER.match(c, k)
            index = INDEX.match(c, k)
            k = member.end() if member else _after_index(c, index.end()) if index else None
    return out


def _after_index(c, k):
    """The column after the `]` that closes a bracket opened just before column k, or None."""
    depth = 1
    for j in range(k, len(c)):
        depth += (c[j] == '[') - (c[j] == ']')
        if not depth:
            return j + 1
    return None


MEMBER = re.compile(r'\s*(?:->|\.)\s*[A-Za-z_]\w*(?!\w|\s*\()')
INDEX = re.compile(r'\s*\[')
WRITTEN = re.compile(r'\s*(?:(?:<<|>>|[-+*/%&|^])?=(?!=)|\+\+|--)')


def volatile_views(line, body, cx):
    """(line with one place read through a volatile view of it, the place) for each scalar place it reads."""
    c, out = code(line), []
    d = declaration(line)
    if d and (not d.group('init') or '&' in d.group('type')) or ARRAY.match(c):
        return []
    start = d.start('init') if d else 0
    for a, b in places(line):
        before, after = c[:a].rstrip(), c[b:]
        goes_on = re.match(r'\s*(?:->|\.|\[)', after) is not None
        if a < start or WRITTEN.match(after) or before.endswith(('++', '--')) or re.search(r'\bsizeof\s*\($', before) \
                or before.endswith('&') and not before.endswith('&&') and not goes_on:
            continue
        place = line[a:b]
        t = cx.etype(place, body)
        if place == 'this' or place in arrays_of(cx) or not t or not scalar(t, cx):
            continue
        t = t if t.endswith('*') else re.sub(r'^const\s+', '', t)
        view = f'*({permute._pointer(volatile_type(t))})&{place}'
        out.append((line[:a] + (f'({view})' if goes_on else view) + line[b:], place))
    return out


def volatile_read(body, cx):
    """One read of a scalar variable, member or element goes through a volatile view of it (`*(T volatile
    *)&x`): it is loaded there and then, from memory, and shared with no other read. In a loop's test, in
    the first use of a local whose address was taken, in either operand of a float sum."""
    lines, out = body.split('\n'), []
    own = {g.group(1) for g in (ARRAY.match(code(l)) for l in lines) if g}
    for i, l in enumerate(lines):
        for new, place in volatile_views(l, body, cx):
            if place not in own:
                out.append(('\n'.join(lines[:i] + [new] + lines[i + 1:]), f'volatile read of {place} at line {i}'))
    return _some(out, cx)


STEERING = [alias_temp, volatile_local, one_pass_loop, volatile_read]
ANYWHERE = {'one_pass_loop'}        # drawn from the whole body, not first from the lines that differ
