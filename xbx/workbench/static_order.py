"""The parameter order of a static function the unit defines, changed together with every call.

VC7 passes a static function's parameters as it likes, but which argument is evaluated first, and so
which register holds what, follows the order they are written in. A search rewrites only the body of its
function, so there a call by another order carries the order in the name: `add__o10(b, a)` is `add(a, b)`
with parameter 1 written first. `applied` makes the unit text of such a body: definition and prototypes in
that order, the plain name at each call.
"""
import itertools, re
from . import permute_lib as permute

ORDERED = re.compile(r'\b([A-Za-z_]\w*?)__o(\d+)\b')
MOST = 24           # orders tried of one function


def split_name(name):
    """(plain name, order) of `name__o10`, the order None for a plain name."""
    m = ORDERED.fullmatch(name)
    return (m.group(1), tuple(map(int, m.group(2)))) if m else (name, None)


def plain(text):
    return ORDERED.sub(r'\1', text) if '__o' in text else text


def _bare(text):
    """text with comments and the contents of literals blanked, every column where it was."""
    from .mutators import code
    return '\n'.join(code(l).ljust(len(l)) for l in text.split('\n'))


def _calls(text, name):
    """(start of the name, order or None, [(start, end) of each argument]) of the calls of name in text."""
    c = _bare(text)
    out = []
    for m in re.finditer(r'(?<![\w.])(?<!->)(?<!::)%s(?:__o(\d+))?\s*\(' % re.escape(name), c):
        depth, start, args = 0, m.end(), []
        for k in range(m.end() - 1, len(c)):
            if c[k] in '([{':
                depth += 1
            elif c[k] in ')]}':
                depth -= 1
                if not depth:
                    break
            elif c[k] == ',' and depth == 1:
                args.append((start, k))
                start = k + 1
        else:
            return None
        if c[start:k].strip():
            args.append((start, k))
        out.append((m.start(), tuple(map(int, m.group(1))) if m.group(1) else None, args))
    return out


def _reordered(text, args, order):
    """text with the trimmed argument texts args in another order: place k gets argument order[k]."""
    spans = []
    for a, b in args:
        t = text[a:b]
        spans.append((a + len(t) - len(t.lstrip()), a + len(t.rstrip())))
    parts = [text[a:b] for a, b in spans]
    for k in reversed(range(len(spans))):
        text = text[:spans[k][0]] + parts[order[k]] + text[spans[k][1]:]
    return text


def _inverse(order):
    return tuple(order.index(k) for k in range(len(order)))


def candidates(unit, start, end):
    """{name: number of parameters} of the static functions unit defines with two or more parameters and calls
    nowhere outside unit[start:end]."""
    out = {}
    outside = unit[:start] + '\n' * unit[start:end].count('\n') + unit[end:]
    for m in re.finditer(r'(?m)^[ \t]*static\s+(?!const\b[^(]*=)[\w\s\*&]*?\b([A-Za-z_]\w*)\s*\(([^(){};]*)\)\s*(?:const\s*)?\{', outside):
        name = m.group(1)
        lists = _calls(outside, name)
        if lists is None or '...' in m.group(2) or '=' in m.group(2):
            continue
        heads = [a for a, _, args in lists if re.search(r'\bstatic\b[\w\s\*&]*$', outside[:a].rsplit(';', 1)[-1].rsplit('}', 1)[-1])]
        if len(heads) == len(lists) and len(lists[0][2]) > 1 and len({len(x[2]) for x in lists}) == 1 \
                and not re.search(r'\btemplate\b[^;{}]*$', outside[:m.start()]):
            out[name] = len(lists[0][2])
    return out


def orders(n):
    if n <= 4:
        return [p for p in itertools.permutations(range(n))]
    same = tuple(range(n))
    swaps = [tuple(b if k == a else a if k == b else k for k in same) for a, b in itertools.combinations(same, 2)]
    return [same] + sorted(swaps, key=lambda p: sum(abs(k - x) for k, x in enumerate(p)))[:MOST]


def static_order(body, cx):
    """The parameters of a static function of this unit in another order, at its definition and every call."""
    from .mutators import body_of, function_body
    unit = cx.context.text
    try:
        start, end = function_body(unit, cx.va)
    except ValueError:
        return []
    out = []
    for name, n in candidates(unit, start, end).items():
        calls = _calls(body, name)
        if not calls or n > 9 or any(len(args) != n or order and len(order) != n for _, order, args in calls) \
                or len(re.findall(r'\b%s(?:__o\d+)?\b' % re.escape(name), _bare(body))) != len(calls) \
                or len({order for _, order, _ in calls}) != 1 \
                or any(a < x < b for a, _, args in calls for x, _, _ in calls for b in [args[-1][1]] if x != a):
            continue
        now = calls[0][1] or tuple(range(n))
        for want in orders(n):
            if want == now:
                continue
            new = body
            for at, _, args in reversed(calls):
                step = [now.index(k) for k in want]
                new = _reordered(new, args, step)
                tail = re.match(r'%s(?:__o\d+)?' % re.escape(name), new[at:]).end()
                mark = '' if want == tuple(range(n)) else '__o' + ''.join(map(str, want))
                new = new[:at] + name + mark + new[at + tail:]
            out.append((new, f'parameters of {name} in the order {" ".join(map(str, want))}', ()))
    return out


def applied(text):
    """The unit text of a spliced one whose calls carry orders: see the module text."""
    if '__o' not in text:
        return text
    for name, order in sorted({(m.group(1), m.group(2)) for m in ORDERED.finditer(text)}):
        order = tuple(map(int, order))
        for _, own, args in reversed(_calls(text, name) or []):
            if own is None and len(args) == len(order):
                text = _reordered(text, args, order)
    return plain(text)
