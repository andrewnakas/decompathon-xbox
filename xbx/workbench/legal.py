"""What a search may output: a rewrite of a body that review accepts.

legal(body, start) -> None, or the reason the body is refused. The search
drops a refused candidate before it is compiled, and checks every result it
writes again. These are the rulings of a project that bans steering code
(jsrf-decomp's MATCHING_GUIDE.md, "Rulings"), read from the text:

- no `goto`, `volatile`, `__asm`, `naked`, `noinline`, `#pragma`, `static`
  locals (data of the unit's own), more than the start already has;
- no bare `{ }` block (a brace that opens no if/else/loop/switch/try/case
  body and no initialiser);
- no redundant parentheses: a group whose removal leaves the same parse
  (`(a * b) + c`, `(a * b) * c`, `return (x);`), more than the start has;
- no alias temporaries: a new local that is a reference, or that is
  initialised with a bare variable or with an address (`T *p = &x;`,
  `T *q = p;`), and is read in one place only; a new local that copies a
  bare variable is refused however often it is read;
- nothing dropped: every function the start calls is still called, and
  every member, element or global the start stores to is still stored to
  (memset/memcpy count as stores to what they fill, not as calls);
- nothing duplicated in sequence: no statement written twice in a row where
  the start does not;
- no new statement that only reads (`x;`, `p->f;`, `(void)x;`) and no
  self-assignment.

The checks read text, so they are conservative where they can be and leave
the rest to review: what a check cannot read it does not refuse.
"""
import collections, re

from . import mine, static_order

PREC = {'*': 13, '/': 13, '%': 13, '+': 12, '-': 12, '<<': 11, '>>': 11, '<': 10, '<=': 10, '>': 10, '>=': 10,
        '==': 9, '!=': 9, '&': 8, '^': 7, '|': 6, '&&': 5, '||': 4, '?': 3, ':': 3,
        '=': 2, '+=': 2, '-=': 2, '*=': 2, '/=': 2, '%=': 2, '&=': 2, '|=': 2, '^=': 2, '<<=': 2, '>>=': 2, ',': 1}
UNARY_BEFORE = {'(', '[', ',', '=', '?', ':', 'return', '!', '~', '*', '&', '-', '+', '<', '>', '<=', '>=', '==',
                '!=', '&&', '||', '|', '^', '%', '/', '<<', '>>', '+=', '-=', '*=', '/=', '|=', '&=', '^=', 'case',
                '<<=', '>>=', '%=', None}
TYPE_WORDS = {'int', 'long', 'short', 'char', 'unsigned', 'signed', 'float', 'double', 'bool', 'void', 'const',
              'struct', 'class', 'volatile', '__int64'}
KEYWORD_HEADS = {'if', 'while', 'for', 'switch', 'sizeof', 'catch', 'return', 'throw', 'case', '__declspec',
                 'static_cast', 'reinterpret_cast', 'const_cast', 'dynamic_cast', 'defined', 'operator', 'new',
                 'delete'}
IDENT = re.compile(r'[A-Za-z_]\w*$')


def _code(body):
    return static_order.plain(mine.strip_comments(body))


def _tokens(text):
    return mine.TOKEN.findall(text)


def _close(toks, i):
    depth = 0
    for j in range(i, len(toks)):
        if toks[j] == '(':
            depth += 1
        elif toks[j] == ')':
            depth -= 1
            if depth == 0:
                return j
    return None


CAST_INNER = re.compile(r'^(?:(?:const|volatile|struct|class|unsigned|signed)\s+)*[A-Za-z_]\w*(?:\s*::\s*[A-Za-z_]\w*)*'
                        r'(?:\s+(?:const|long|int|short|char))*(?:\s*[\*&]\s*(?:const\b|volatile\b)?)*$')


def _is_cast(toks, i, j, types=()):
    inner = toks[i + 1:j]
    if not inner or not CAST_INNER.match(' '.join(inner)):
        return False
    words = [t for t in inner if IDENT.match(t)]
    after = toks[j + 1] if j + 1 < len(toks) else None
    if after is None or after in (')', ']', ';', ',', '?', ':', '.', '->', '[') or \
            (after in PREC and after not in ('*', '&', '-', '+', '!', '~')):
        return False
    if any(t in ('*', '&') for t in inner) or any(w in TYPE_WORDS for w in words) or any(w in types for w in words):
        return True
    # (Name) followed by an operand: a cast to a class or typedef name
    return len(words) == 1 and (IDENT.match(after) is not None or after in ('(', '!', '~', '&', '*') or
                                mine.LITERAL.match(after) is not None)


def _lowest(toks):
    """Precedence of the loosest operator at the top level of toks (99 if none: an operand)."""
    depth, low, prev = 0, 99, None
    for t in toks:
        if t in ('(', '['):
            depth += 1
        elif t in (')', ']'):
            depth -= 1
        elif depth == 0 and t in PREC:
            unary = prev in UNARY_BEFORE or prev in PREC
            if not (unary and t in ('*', '&', '-', '+')):
                low = min(low, PREC[t])
        if depth == 0 or t in ('(', '['):
            prev = t
    return low


def redundant_parens(text, types=()):
    """Number of parenthesised groups in text whose parentheses change nothing."""
    toks = _tokens(_code(text))
    n = 0
    for i, t in enumerate(toks):
        if t != '(':
            continue
        before = toks[i - 1] if i else None
        if before is not None and (IDENT.match(before) and before not in ('return', 'case') or before in (')', ']')):
            continue        # a call, a declarator or a control head
        if before in KEYWORD_HEADS - {'return', 'case'}:
            continue
        j = _close(toks, i)
        if j is None:
            continue
        if _is_cast(toks, i, j, types):
            continue
        inner = toks[i + 1:j]
        if not inner:
            continue
        p_in = _lowest(inner)
        if p_in <= 1:
            continue        # a comma expression needs its parentheses
        after = toks[j + 1] if j + 1 < len(toks) else None
        if after in ('(', '[', '.', '->', '++', '--') and p_in < 99:
            continue        # (p + 1)->x, (a ? f : g)(x): the group is an operand of a postfix operator
        if before in ('!', '~', '-', '+', '*', '&') and (i < 2 or toks[i - 2] in UNARY_BEFORE or toks[i - 2] in PREC):
            if p_in < 99:
                continue    # -(a * b), !(x == y), *(p + 1): a unary operator needs them
            n += 1
            continue
        left = PREC.get(before, 0) if before not in (None, '(', '[', ',', 'return', 'case', '{', ';', '?', ':', '=') \
            else 0
        if before in ('?', ':'):
            left = 3
        if before in ('=', '+=', '-=', '*=', '/=', '|=', '&=', '^=', '%=', '<<=', '>>='):
            left = 2
        right = PREC.get(after, 0) if after not in (None, ')', ']', ';', ',', ':') else 0
        if after == ',':
            right = 1
        # the group is the right operand of `before` and the left operand of `after`
        if p_in > left and p_in >= right:
            if p_in == right and right == 2:
                continue    # (a = b) = c: assignment is right-associative
            if p_in == 3 and right == 3:
                continue
            n += 1
    return n


def _bare_blocks(body):
    lines = [l.strip() for l in _code(body).split('\n')]
    n, prev = 0, ''
    for l in lines:
        if not l:
            continue
        if l.startswith('{'):
            if prev.endswith((';', '{', '}')) or prev == '':
                n += 1
            elif prev.endswith(':') and not re.match(r'(case\b|default\b)', prev) and '?' not in prev:
                n += 1
        prev = l
    # `{` after `)` of a statement that is not a control head: `f(x) {` cannot occur in a body
    return n


def _locals(body):
    """name -> (declarator text, initialiser or None) of the body's local declarations."""
    from . import mutators
    out = {}
    for l in body.split('\n'):
        m = mutators.declaration(l)
        if m:
            init = m.group('init')
            if init and init.startswith('='):
                init = init[1:].strip()
            elif init and init.startswith('('):
                init = init[1:-1].strip()
            out[m.group('name')] = (m.group('type'), init)
    # `for (T x = e; ...)`
    for m in re.finditer(r'\bfor\s*\(\s*((?:const\s+)?(?:unsigned\s+)?[A-Za-z_]\w*[\s\*&]+)([A-Za-z_]\w*)\s*=\s*([^;]+);',
                         _code(body)):
        out.setdefault(m.group(2), (m.group(1).strip(), m.group(3).strip()))
    return out


def _aliases(body, start):
    from . import mutators
    new = {n: v for n, v in _locals(body).items() if n not in _locals(start)}
    if not new:
        return None
    reads = mutators.read_counts(body)
    for n, (t, init) in new.items():
        if init is None:
            continue
        bare = bool(re.fullmatch(r'(?:\(\s*[\w\s\*]+\)\s*)?[A-Za-z_]\w*', init)) and init not in ('this', 'NULL')
        address = init.startswith('&') and '(' not in init
        reference = '&' in t
        if bare and not init.isdigit():
            return f'alias temporary {n} = {init}'
        if (reference or address or re.fullmatch(r'this', init)) and reads.get(n, 0) <= 1:
            return f'one-use alias {n}'
    return None


CALLED = re.compile(r'([A-Za-z_]\w*)\s*\(')
STORE = re.compile(r'(?:(?:->|\.)\s*([A-Za-z_]\w*)|([A-Za-z_]\w*))\s*(?:\[[^\]]*\]\s*)*(?:(?:<<|>>|[-+*/%&|^])?=(?!=)|\+\+|--)')


FILLS = ('memset', 'memcpy')
FILL_TARGET = re.compile(r'\b(?:memset|memcpy)\s*\(\s*&?\s*([A-Za-z_][\w\s\.\->]*?)\s*(?:\[[^\]]*\]\s*)*,')


# `(R (conv *)(T, ...))`: only a cast needs a function's type without a name, and a call through one
# calls the function by a type it is not declared with
FUNCTION_CAST = re.compile(r'\(\s*(?:__\w+\s+)?\*\s*\)\s*\(')


def _effects(body, parameters=()):
    """(functions called, names stored to). memset and memcpy are not counted as calls but as stores
    to the place they fill: a loop over the same elements may take their place (equiv checks it)."""
    c = _code(body)
    calls = {m.group(1) for m in CALLED.finditer(c)} - mine.NOT_TYPES - TYPE_WORDS - KEYWORD_HEADS - set(FILLS)
    locs = set(_locals(body)) | set(parameters)
    stores = set()
    for m in FILL_TARGET.finditer(c):
        name = re.findall(r'[A-Za-z_]\w*', m.group(1))[-1]
        if not (name in locs and re.fullmatch(r'[A-Za-z_]\w*', m.group(1).strip())):
            stores.add(name)
    for m in STORE.finditer(c):
        name = m.group(1) or m.group(2)
        if m.group(2) and name in locs:
            continue        # a local's own name: its stores may move into or out of other forms
        if name in ('if', 'while', 'return'):
            continue
        stores.add(name)
    return calls, stores


def _sequence_dups(body):
    lines = [l.strip() for l in _code(body).split('\n') if l.strip()]
    return sum(1 for a, b in zip(lines, lines[1:]) if a == b and a.endswith(';') and not a.startswith(('break', 'return', 'continue')))


NO_EFFECT = re.compile(r'^\s*(?:\(\s*void\s*\)\s*)?[A-Za-z_][\w\.\->\[\]\s]*;\s*$')
SELF = re.compile(r'^\s*([A-Za-z_][\w\.\->\[\]]*)\s*=\s*(?:\(\s*[\w\s\*]+\)\s*)?\1\s*;\s*$')
WORDS = (('goto', r'\bgoto\b'), ('volatile', r'\bvolatile\b'), ('inline assembly', r'\b_?_asm\b|__emit'),
         ('naked', r'\bnaked\b'), ('noinline', r'noinline'), ('#pragma', r'^\s*#\s*pragma'),
         ('static data', r'^\s*static\b'))


def _no_effect(body):
    from . import mutators
    n = 0
    for l in _code(body).split('\n'):
        s = l.strip()
        if not s or s in ('break;', 'continue;', 'return;') or s.startswith(('return', 'else', 'case', 'default', 'goto')):
            continue
        if mutators.declaration(l):
            continue
        if NO_EFFECT.match(s) or SELF.match(s):
            n += 1
    return n


# what a FAKEMATCH unit still may not add (the project's [rules] fakematch)
FAKEMATCH_WORDS = ('inline assembly', 'naked', 'goto', 'static data')


def legal(body, start, types=(), fakematch=False, parameters=()):
    """None, or why review would refuse this rewrite of the start. With
    fakematch, steering forms pass (the unit will carry a FAKEMATCH note);
    assembly, naked functions, a call through a function cast and a dropped
    call or store are still refused.
    parameters: the function's own, a store to which is no effect."""
    c, c0 = _code(body), _code(start)
    if len(FUNCTION_CAST.findall(c)) > len(FUNCTION_CAST.findall(c0)):
        return 'a function called as another type'
    if fakematch:
        for what, pat in WORDS:
            if what in FAKEMATCH_WORDS and len(re.findall(pat, c, re.M)) > len(re.findall(pat, c0, re.M)):
                return what
        calls, stores = _effects(body, parameters)
        calls0, stores0 = _effects(start, parameters)
        if calls0 - calls:
            return 'a call is dropped: ' + ','.join(sorted(calls0 - calls))
        if stores0 - stores:
            return 'a store is dropped: ' + ','.join(sorted(stores0 - stores))
        return None
    for what, pat in WORDS:
        if len(re.findall(pat, c, re.M)) > len(re.findall(pat, c0, re.M)):
            return what
    if _bare_blocks(body) > _bare_blocks(start):
        return 'bare block'
    if redundant_parens(body, types) > redundant_parens(start, types):
        return 'redundant parentheses'
    why = _aliases(body, start)
    if why:
        return why
    calls, stores = _effects(body, parameters)
    calls0, stores0 = _effects(start, parameters)
    if calls0 - calls:
        return 'a call is dropped: ' + ','.join(sorted(calls0 - calls))
    if stores0 - stores:
        return 'a store is dropped: ' + ','.join(sorted(stores0 - stores))
    if _sequence_dups(body) > _sequence_dups(start):
        return 'a statement written twice in a row'
    if _no_effect(body) > _no_effect(start):
        return 'a statement that does nothing'
    return None
