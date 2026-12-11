"""More source rewrites for `xbx search`: the levers the matching lanes of
jsrf-decomp found by hand (cl 13.00) and that `xbx mine` ranks high, written
as enumerations over a body (mutators.Model form: braces on their own lines).

Every rewrite here keeps the behaviour of the code and is a form review
accepts (legal.py): no blocks, parentheses or locals that only steer.

    split_expr      x = a OP b;           ->  x = a; x OP= b;    (also on a declaration)
    merge_expr      x = a; x OP= b;       ->  x = a OP b;
    swap_operands   a OP b                ->  b OP a             (commutative OP, compares flipped)
    swap_stores     two adjacent independent stores (or local assignments) exchanged
    else_unwrap     if (c) { ..jump } else { B }  ->  if (c) { ..jump } B
    else_wrap       if (c) { ..jump } B           ->  if (c) { ..jump } else { B }
    return_chain    if (A) return K; if (B) return K; rest  ->  if/else if/else chain, and back
    tail_into_arms  if (c) {A} else {B} T  ->  if (c) {A T} else {B T}     (T ends the block)
    tail_out_of_arms  the reverse, when every arm ends with the same statements
    mask_split      if (x & (A|B)) / if (x & 5)  ->  if ((x & A) || (x & B))  and back
    case_order      adjacent case groups of a switch exchanged (groups that end in a jump)
    unroll          for (i = 0; i < N; i++) a[i] = v;  <->  a[0] = v; ... a[N-1] = v;   (N <= 8)
    post_increment  a[n++] = v;  <->  a[n] = v; n++;
    signedness      int <-> unsigned int (and long, short, char) on a local
    decl_order      adjacent declarations exchanged
    if_to_switch    if (x == K) {A} else {B}  ->  switch (x) { case K: A break; default: B break; }

Each mutator is fn(body, cx) -> [(new_body, note, ())] like mutators.py's.
"""
import re

from . import mutators as M

COMMUTATIVE = {'+', '*', '&', '|', '^', '==', '!='}
FLIP = {'<': '>', '>': '<', '<=': '>=', '>=': '<='}
BINARY_SPLIT = ('+', '-', '*', '/', '|', '&', '^', '<<', '>>')
PREC = {'*': 13, '/': 13, '%': 13, '+': 12, '-': 12, '<<': 11, '>>': 11, '<': 10, '<=': 10, '>': 10, '>=': 10,
        '==': 9, '!=': 9, '&': 8, '^': 7, '|': 6, '&&': 5, '||': 4}
TOK = re.compile(r'0[xX][0-9a-fA-F]+[uUlL]*|\d+\.\d*(?:[eE][-+]?\d+)?[fF]?|\.\d+[fF]?|\d+[uUlLfF]*|[A-Za-z_]\w*'
                 r'|->|\+\+|--|<<=|>>=|<<|>>|<=|>=|==|!=|&&|\|\||[-+*/%&|^]=|::|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\S')
ASSIGN = re.compile(r'^(?P<ind>\s*)(?P<lhs>[A-Za-z_][\w\.\->\[\]\s]*?)\s*=(?!=)\s*(?P<rhs>.+);\s*$')
DECL_INIT = re.compile(r'^(?P<ind>\s*)(?P<decl>(?:const\s+)?(?:unsigned\s+|signed\s+)?[A-Za-z_]\w*(?:\s+(?:long|int|short|char))?'
                       r'[\s\*]+[A-Za-z_]\w*)\s*=\s*(?P<rhs>.+);\s*$')
UNARY_BEFORE = {None, '(', '[', ',', '=', '?', ':', 'return', '!', '~'} | set(PREC)


def _toks(s):
    return TOK.findall(s)


def top_ops(expr):
    """[(index in tokens, op)] of the binary operators at the top level of expr, and the tokens."""
    t = _toks(expr)
    out, depth, prev = [], 0, None
    for k, x in enumerate(t):
        if x in '([':
            depth += 1
        elif x in ')]':
            depth -= 1
        elif depth == 0 and x in PREC:
            if not (x in ('*', '&', '-', '+') and (prev in UNARY_BEFORE)):
                out.append((k, x))
        elif depth == 0 and x in ('?', ':', '=', ','):
            return None, t          # a conditional, assignment or comma: not read
        prev = x if depth == 0 or x in '([' else prev
        if depth > 0 and x not in '([':
            prev = ')'
    return out, t


def join(t):
    s = ''
    for k, x in enumerate(t):
        if k and not (x in (')', ']', ',', ';', '->', '.', '++', '--') or t[k - 1] in ('(', '[', '->', '.', '!', '~')
                      or (t[k - 1] in ('-', '*', '&') and (k < 2 or t[k - 2] in UNARY_BEFORE)) or
                      (x in ('(', '[') and (re.match(r'\w', t[k - 1]) or t[k - 1] in (')', ']')))):
            s += ' '
        s += x
    return s


def _close_at(t, i):
    depth = 0
    for j in range(i, len(t)):
        depth += t[j] == '('
        depth -= t[j] == ')'
        if depth == 0:
            return j
    return None


def _split_at_last(expr):
    """(left, op, right) at the loosest top-level operator, splitting off the last operand
    of a left-associative chain; None when expr has no such operator."""
    ops, t = top_ops(expr)
    if not ops:
        return None
    low = min(PREC[o] for _, o in ops)
    k, op = [x for x in ops if PREC[x[1]] == low][-1]
    if op not in BINARY_SPLIT:
        return None
    return join(t[:k]), op, join(t[k + 1:])


def _reads(expr, name):
    return M.mentions(expr, name)


def _simple_lhs(lhs):
    return re.fullmatch(r'[A-Za-z_]\w*(?:\s*(?:->|\.)\s*[A-Za-z_]\w*|\s*\[[^\[\]]+\])*', lhs.strip()) is not None


def _lhs_root(lhs):
    return re.match(r'\s*([A-Za-z_]\w*)', lhs).group(1)


FLOATS = ('float', 'double')
MODULAR = ('+', '-', '*', '&', '|', '^', '<<')
FLOAT_LIT = re.compile(r'^-?(?:\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?[fF]?$|^-?\d+[fF]$')


def _kind(t):
    if t is None:
        return None
    t = t.replace('const', '').strip()
    if t in FLOATS:
        return t
    if '*' in t or '[' in t:
        return 'pointer'
    if re.fullmatch(r'(?:unsigned |signed )?(?:int|long|short|char|__int64)|bool|unsigned', t):
        return 'int'
    return None


def _split_keeps_value(cx, body, target, left, op, right, is_decl):
    """Whether x = a OP b and x = a; x OP= b; give x the same value: x float and no double
    operand, or x an integer and OP modular (no / % >> on narrower x)."""
    if cx is None:
        return False
    if is_decl:
        tx = ' '.join(target.split()[:-1]) + ('*' if '*' in target else '')
        tx = _kind(tx.replace('*', '').strip()) if '*' not in target else 'pointer'
    else:
        tx = _kind(cx.etype(target, body))
    ta, tb = _kind(cx.etype(left, body)), _kind(cx.etype(right, body))
    lit = lambda e: FLOAT_LIT.match(e.strip()) is not None
    if tx == 'float':
        if 'double' in (ta, tb):
            return False
        if ta == 'int' and tb == 'int':
            return False
        return ta == 'float' or tb == 'float' or lit(right) or lit(left)
    if tx == 'int':
        if 'float' in (ta, tb) or 'double' in (ta, tb) or lit(left) or lit(right) or 'pointer' in (ta, tb):
            return False
        return op in MODULAR
    return False


def split_expr(body, cx):
    """x = a OP b;  ->  x = a; x OP= b;  (b must not read x; on a declaration too)."""
    m, out = M.Model(body), []
    for i, l in enumerate(m.lines):
        c = M.code(l)
        if not m.starts_statement(i) or m.statement_end(i) != i:
            continue
        d = DECL_INIT.match(c)
        a = None if d else ASSIGN.match(c)
        if d:
            name = d.group('decl').split()[-1].lstrip('*')
            lhs, rhs, ind = name, d.group('rhs'), d.group('ind')
            head = d.group('decl')
            if '&' in head or '[' in head:
                continue
        elif a:
            lhs, rhs, ind = a.group('lhs').strip(), a.group('rhs'), a.group('ind')
            if not _simple_lhs(lhs):
                continue
            head = lhs
        else:
            continue
        if '{' in rhs:
            continue
        s = _split_at_last(rhs)
        if not s:
            continue
        left, op, right = s
        if not left or not right:
            continue
        # x must not be read by the operand that moves into the second statement, nor by an index of x
        names = {lhs.strip()} | {_lhs_root(lhs)}
        if any(_reads(right, n) for n in names):
            continue
        if M.has_call(right) and M.has_call(left):
            continue        # the order of the two calls would not change, but keep it simple
        if re.search(r'(?:->|\.)\s*\w+|\[', lhs) and (M.has_call(right) or M.reads_memory(right) and re.search(r'->|\[|\*', right)):
            continue        # a store to memory between the two halves could be read by the second
        if not _split_keeps_value(cx, body, lhs if not d else head, left, op, right, bool(d)):
            continue
        rt = _toks(right)
        if rt and rt[0] == '(' and _close_at(rt, 0) == len(rt) - 1:
            right = join(rt[1:-1])            # x *= (b + c): the compound assignment needs no parentheses
        first = f'{ind}{head} = {left};'
        second = f'{ind}{lhs.strip()} {op}= {right};'
        new = m.lines[:i] + [first, second] + m.lines[i + 1:]
        out.append(('\n'.join(new), f'split line {i} at {op}', ()))
    return out


COMPOUND = re.compile(r'^(?P<ind>\s*)(?P<lhs>[A-Za-z_][\w\.\->\[\]\s]*?)\s*(?P<op><<|>>|[-+*/|&^])=\s*(?P<rhs>[^;]+);\s*$')


def merge_expr(body, cx):
    """x = a; x OP= b;  ->  x = a OP b;  (b does not read x; b is parenthesised only when it must be)."""
    m, out = M.Model(body), []
    for i in range(len(m.lines) - 1):
        c1 = M.code(m.lines[i])
        j = m.next_sig(i)
        if j >= len(m.lines):
            continue
        c2 = M.code(m.lines[j])
        g = COMPOUND.match(c2)
        if not g or not m.starts_statement(i) or m.statement_end(i) != i:
            continue
        d = DECL_INIT.match(c1)
        a = None if d else ASSIGN.match(c1)
        if d:
            name = d.group('decl').split()[-1].lstrip('*')
            head, lhs, rhs = d.group('decl'), name, d.group('rhs')
            ind = d.group('ind')
        elif a:
            head = lhs = a.group('lhs').strip()
            rhs, ind = a.group('rhs'), a.group('ind')
        else:
            continue
        if ' '.join(lhs.split()) != ' '.join(g.group('lhs').split()):
            continue
        op, b = g.group('op'), g.group('rhs').strip()
        if _reads(b, lhs) or _reads(b, _lhs_root(lhs)):
            continue
        ops_a, _ = top_ops(rhs)
        ops_b, _ = top_ops(b)
        if ops_a is None or ops_b is None:
            continue
        # a OP b parses as (a) OP (b) only if a's loosest operator binds at least as tight as OP
        # (left-assoc) and b's binds tighter; otherwise the merge would need parentheses
        if ops_a and min(PREC[o] for _, o in ops_a) < PREC[op]:
            continue
        if ops_b and min(PREC[o] for _, o in ops_b) <= PREC[op]:
            continue
        new = m.lines[:i] + [f'{ind}{head} = {rhs.strip()} {op} {b};'] + m.lines[i + 1:j] + m.lines[j + 1:]
        out.append(('\n'.join(new), f'merge lines {i}-{j}', ()))
    return out


def _operands(t, k):
    """(start, end) token spans of the operands of the binary operator at index k (tokens t)."""
    p = PREC[t[k]]
    # right operand: up to the next top-level operator of precedence <= p, or a closer
    depth, e = 0, k + 1
    while e < len(t):
        x = t[e]
        if x in '([':
            depth += 1
        elif x in ')]':
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and (x in (',', ';', '?', ':', '=') or re.fullmatch(r'[-+*/%&|^]?=|<<=|>>=', x)):
            break
        elif depth == 0 and x in PREC and PREC[x] <= p and not (x in ('*', '&', '-', '+') and t[e - 1] in UNARY_BEFORE):
            break
        e += 1
    depth, s = 0, k - 1
    while s >= 0:
        x = t[s]
        if x in ')]':
            depth += 1
        elif x in '([':
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and (x in (',', ';', '?', ':', '=', 'return', 'case') or re.fullmatch(r'[-+*/%&|^]?=|<<=|>>=', x)):
            break
        elif depth == 0 and x in PREC and PREC[x] < p and not (x in ('*', '&', '-', '+') and (s == 0 or t[s - 1] in UNARY_BEFORE)):
            break
        s -= 1
    return s + 1, e


def _is_cast_close(t, k):
    """Whether t[k] is the ')' that closes a cast (so the operator after it is unary)."""
    if t[k] != ')':
        return False
    depth = 0
    for j in range(k, -1, -1):
        depth += t[j] == ')'
        depth -= t[j] == '('
        if depth == 0:
            from .legal import CAST_INNER
            inner = t[j + 1:k]
            before = t[j - 1] if j else None
            return bool(inner) and CAST_INNER.match(' '.join(inner)) is not None and \
                (before is None or not re.match(r'\w', before) or before in ('return', 'case')) and \
                (any(x in ('*', '&') for x in inner) or len(inner) > 1 or inner[0] in
                 ('int', 'long', 'short', 'char', 'float', 'double', 'unsigned', 'bool') or
                 re.match(r'[A-Z]', inner[0]) is not None)
    return False


def swap_operands(body, cx):
    """a OP b -> b OP a for a commutative OP (the last operand of a chain with the rest),
    a < b -> b > a. Not where both sides call functions (the calls would change order)."""
    m, out = M.Model(body), []
    for i, l in enumerate(m.lines):
        c = M.code(l)
        if not c.strip() or c.strip() in ('{', '}'):
            continue
        spans = [(g.start(), g.end()) for g in TOK.finditer(c)]
        t = [c[a:b] for a, b in spans]
        floor = 0
        if M.declaration(l) or re.match(r'\s*for\s*\(\s*[A-Za-z_][\w:]*[\s\*&]+[A-Za-z_]\w*\s*=', c):
            floor = t.index('=') + 1 if '=' in t else len(t)     # the declarator's * and & are not operators
        for k, x in enumerate(t):
            if k < floor or x not in COMMUTATIVE and x not in FLIP:
                continue
            if k == 0 or x in ('*', '&', '-', '+') and (t[k - 1] in UNARY_BEFORE or _is_cast_close(t, k - 1)):
                continue
            s, e = _operands(t, k)
            if s >= k or e <= k + 1:
                continue
            left, right = t[s:k], t[k + 1:e]
            ops_l, _ = top_ops(join(left))
            if ops_l is None or any(PREC[o] == PREC[x] for _, o in ops_l):
                continue            # (a + b) + c -> c + (a + b) would need parentheses; leave chains to split_expr
            ops_r, _ = top_ops(join(right))
            if ops_r is None or any(PREC[o] <= PREC[x] for _, o in ops_r):
                continue
            if any(_is_cast_close(t, q) for q in range(s, k)) and left[-1] == ')':
                continue
            lt, rt = c[spans[s][0]:spans[k - 1][1]], c[spans[k + 1][0]:spans[e - 1][1]]
            if M.has_call(lt) and M.has_call(rt) or re.search(r'\+\+|--', lt + rt):
                continue
            nx = FLIP.get(x, x)
            new_line = l[:spans[s][0]] + rt + ' ' + nx + ' ' + lt + l[spans[e - 1][1]:]
            if new_line == l:
                continue
            new = m.lines[:i] + [new_line] + m.lines[i + 1:]
            out.append(('\n'.join(new), f'line {i}: {lt} {x} {rt} -> {rt} {nx} {lt}', ()))
    return out


def _prec_of(expr):
    ops, t = top_ops(expr)
    if ops is None:
        return 0
    return min((PREC[o] for _, o in ops), default=99)


def fold_init(body, cx):
    """T x = e; x = f(x);  ->  T x = f(e);   (x read once in f, e needing no parentheses there), and
    x = e; x = f(x); likewise. The reverse of split_expr's first half, for a value built in two steps."""
    m, out = M.Model(body), []
    for i in range(len(m.lines)):
        if not m.starts_statement(i) or m.statement_end(i) != i:
            continue
        c1 = M.code(m.lines[i])
        d = DECL_INIT.match(c1)
        a = None if d else ASSIGN.match(c1)
        if d:
            name = d.group('decl').split()[-1].lstrip('*')
            head, e, ind = d.group('decl'), d.group('rhs').strip(), d.group('ind')
        elif a and re.fullmatch(r'[A-Za-z_]\w*', a.group('lhs').strip()):
            name = head = a.group('lhs').strip()
            e, ind = a.group('rhs').strip(), a.group('ind')
        else:
            continue
        j = m.next_sig(i)
        if j >= len(m.lines) or not m.starts_statement(j) or m.statement_end(j) != j:
            continue
        g = ASSIGN.match(M.code(m.lines[j]))
        if not g or g.group('lhs').strip() != name:
            continue
        f = g.group('rhs')
        uses = list(re.finditer(r'(?<![\w.>])%s\b' % re.escape(name), f))
        if len(uses) != 1 or M.has_call(e) and M.has_call(f):
            continue
        # e goes where x stood: it must bind at least as tight as whatever is around x
        pe = _prec_of(e)
        if pe < 99:
            ft = _toks(f)
            k = [n for n, x in enumerate(ft) if x == name]
            if len(k) != 1:
                continue
            k = k[0]
            around = [ft[k - 1] if k else None, ft[k + 1] if k + 1 < len(ft) else None]
            near = [PREC.get(x, 0) for x in around if x in PREC]
            if near and (pe < max(near) or (pe == max(near) and around[0] in PREC)):
                continue
        new_rhs = f[:uses[0].start()] + e + f[uses[0].end():]
        new = m.lines[:i] + [f'{ind}{head} = {new_rhs.strip()};'] + m.lines[i + 1:j] + m.lines[j + 1:]
        out.append(('\n'.join(new), f'lines {i}-{j}: {name} built in one statement', ()))
    return out


def _stmt_kind(text):
    """('store', target root/field set, reads) | ('local', name, reads) | None for one simple statement."""
    c = M.code(text).strip()
    a = ASSIGN.match(c) or COMPOUND.match(c)
    if not a:
        return None
    lhs = a.group('lhs').strip()
    rhs = a.group('rhs')
    if M.has_call(rhs) or re.search(r'\+\+|--|\bnew\b|\bdelete\b', rhs):
        return None
    if re.fullmatch(r'[A-Za-z_]\w*', lhs):
        return ('local', lhs, rhs)
    if _simple_lhs(lhs):
        return ('store', lhs, rhs)
    return None


def swap_stores(body, cx):
    """Two adjacent simple statements exchanged when neither reads what the other writes
    (no calls; stores through different members, or to locals)."""
    m, out = M.Model(body), []
    for op in m.blocks():
        sts = m.statements(op)
        for (s1, e1), (s2, e2) in zip(sts, sts[1:]):
            if s1 != e1 or s2 != e2:
                continue
            a, b = _stmt_kind(m.lines[s1]), _stmt_kind(m.lines[s2])
            if not a or not b:
                continue
            ta, tb = a[1], b[1]
            if ' '.join(ta.split()) == ' '.join(tb.split()):
                continue
            ra, rb = _lhs_root(ta), _lhs_root(tb)
            # a reads what b writes, or b reads what a writes
            if M.mentions(b[2], ra) and (a[0] == 'local' or M.fields_of(ta) & M.fields_of(b[2]) or '[' in ta) or \
                    M.mentions(a[2], rb) and (b[0] == 'local' or M.fields_of(tb) & M.fields_of(a[2]) or '[' in tb):
                continue
            if a[0] == 'store' and b[0] == 'store':
                fa, fb = M.fields_of(ta), M.fields_of(tb)
                if not fa or not fb or fa == fb and ('[' in ta or '[' in tb):
                    continue        # two stores through pointers or the same element: may alias
            if a[0] == 'store' and M.reads_memory(b[2]) and (not M.fields_of(ta) or M.fields_of(ta) & M.fields_of(b[2])):
                continue
            if b[0] == 'store' and M.reads_memory(a[2]) and (not M.fields_of(tb) or M.fields_of(tb) & M.fields_of(a[2])):
                continue
            if a[0] == 'local' and M.mentions(m.lines[s2], ra) or b[0] == 'local' and M.mentions(m.lines[s1], rb):
                continue
            new = m.lines[:s1] + [m.lines[s2], m.lines[s1]] + m.lines[e2 + 1:]
            out.append(('\n'.join(new), f'swap lines {s1} and {s2}', ()))
    return out


def _if_chain(m, s, e):
    a = M._arms(m, s, e)
    return a


def else_unwrap(body, cx):
    """if (c) { ...jump } else { B }  ->  if (c) { ...jump } B   (B moved out of its else)."""
    m, out = M.Model(body), []
    for op in m.blocks():
        for s, e in m.statements(op):
            if not M.code(m.lines[s]).strip().startswith('if'):
                continue
            a = M._arms(m, s, e)
            if not a or not a[1] or len(a[0]) != 2:
                continue
            (o1, c1), (o2, c2) = a[0]
            if not M.ends_in_jump(m, o1):
                continue
            inner = m.lines[o2 + 1:c2]
            u = M.unit(body)
            if any(M.declaration(x) for x in inner) and m.statements(op)[-1] != (s, e):
                continue        # a local of B would now live to the end of the outer block
            ded = [x[len(u):] if x.startswith(M.indent(m.lines[s]) + u) else x for x in inner]
            else_line = m.prev_sig(o2)
            new = m.lines[:else_line] + ded + m.lines[c2 + 1:]
            out.append(('\n'.join(new), f'else at line {else_line} unwrapped', ()))
    return out


def else_wrap(body, cx):
    """if (c) { ...jump } B  ->  if (c) { ...jump } else { B }   (B = the rest of the block)."""
    m, out = M.Model(body), []
    u = M.unit(body)
    for op in m.blocks():
        sts = m.statements(op)
        for k, (s, e) in enumerate(sts):
            if not M.code(m.lines[s]).strip().startswith('if'):
                continue
            a = M._arms(m, s, e)
            if not a or a[1] or len(a[0]) != 1:
                continue
            o1, _ = a[0][0]
            if not M.ends_in_jump(m, o1) or k + 1 >= len(sts):
                continue
            rest = sts[k + 1:]
            r0, r1 = rest[0][0], rest[-1][1]
            ind = M.indent(m.lines[s])
            block = [ind + 'else', ind + '{'] + [u + x if x.strip() else x for x in m.lines[r0:r1 + 1]] + [ind + '}']
            new = m.lines[:r0] + block + m.lines[r1 + 1:]
            out.append(('\n'.join(new), f'lines {r0}-{r1} wrapped in an else of line {s}', ()))
    return out


RET = re.compile(r'^\s*return\b[^;]*;\s*$')


def return_chain(body, cx):
    """if (A) return K; if (B) return K; rest  ->  if (A) { return K; } else if (B) { return K; } else { rest }
    (each if whose only statement is a return; the rest of the block goes into the final else)."""
    m, out = M.Model(body), []
    u = M.unit(body)
    for op in m.blocks():
        sts = m.statements(op)
        k = 0
        while k < len(sts):
            run = []
            while k < len(sts):
                s, e = sts[k]
                if not M.code(m.lines[s]).strip().startswith('if'):
                    break
                a = M._arms(m, s, e)
                if not a or a[1] or len(a[0]) != 1:
                    break
                o, c = a[0][0]
                inner = [x for x in m.lines[o + 1:c] if x.strip()]
                if len(inner) != 1 or not RET.match(M.code(inner[0])):
                    break
                run.append((s, e))
                k += 1
            if len(run) >= 2 and k < len(sts):
                rest = sts[k:]
                ind = M.indent(m.lines[run[0][0]])
                new_lines = []
                for n, (s, e) in enumerate(run):
                    seg = m.lines[s:e + 1]
                    if n:
                        seg = [ind + 'else ' + seg[0].strip()] + seg[1:]
                    new_lines += seg
                r0, r1 = rest[0][0], rest[-1][1]
                new_lines += [ind + 'else', ind + '{'] + [u + x if x.strip() else x for x in m.lines[r0:r1 + 1]] + [ind + '}']
                new = m.lines[:run[0][0]] + new_lines + m.lines[r1 + 1:]
                out.append(('\n'.join(new), f'ifs at lines {run[0][0]}-{run[-1][1]} chained with else', ()))
            k += 1 if not run else 0
    return out


def _arm_tail(m, o, c):
    sts = m.statements(o)
    return [M.code(m.text(s, e)).strip() for s, e in sts]


def tail_into_arms(body, cx):
    """if (c) {A} else {B} T  ->  if (c) {A T} else {B T}: the statements after an if/else up to
    the end of the block (which must end in a return, or be the function's end) copied into
    every arm that falls through, and removed after it."""
    m, out = M.Model(body), []
    u = M.unit(body)
    for op in m.blocks():
        sts = m.statements(op)
        for k, (s, e) in enumerate(sts[:-1]):
            if not M.code(m.lines[s]).strip().startswith('if'):
                continue
            a = M._arms(m, s, e)
            if not a or not a[1]:
                continue
            tail = sts[k + 1:]
            t0, t1 = tail[0][0], tail[-1][1]
            ttext = m.lines[t0:t1 + 1]
            last = M.code(m.text(*tail[-1])).strip()
            if op != -1 and not RET.match(last):
                continue
            if any(M.declaration(x) for x in ttext) or re.search(r'\b(break|continue|case|default)\b', M.code('\n'.join(ttext))):
                continue
            if len(ttext) > 12:
                continue
            new = m.lines[:]
            del new[t0:t1 + 1]
            for o, c in sorted(a[0], key=lambda x: -x[1]):
                if M.ends_in_jump(m, o):
                    continue
                aind = M.indent(m.lines[c]) + u
                tind = M.indent(m.lines[t0])
                new[c:c] = [aind + x[len(tind):] if x.startswith(tind) else aind + x.strip() for x in ttext]
            out.append(('\n'.join(new), f'tail lines {t0}-{t1} copied into the arms of line {s}', ()))
    return out


def tail_out_of_arms(body, cx):
    """The reverse of tail_into_arms: the statements every arm of an if/else ends with,
    written once after it."""
    m, out = M.Model(body), []
    for op in m.blocks():
        for s, e in m.statements(op):
            if not M.code(m.lines[s]).strip().startswith('if'):
                continue
            a = M._arms(m, s, e)
            if not a or not a[1] or len(a[0]) < 2:
                continue
            tails = [m.statements(o) for o, _ in a[0]]
            if any(not t for t in tails):
                continue
            n = 0
            while all(len(t) > n + 0 for t in tails):
                texts = {M.code(m.text(*t[len(t) - 1 - n])).strip() for t in tails}
                if len(texts) != 1:
                    break
                n += 1
            if not n:
                continue
            for take in range(1, n + 1):
                keep = [t[len(t) - take:] for t in tails]
                if any(len(t) == take for t in tails):
                    continue      # an arm would be left empty
                drop = sorted(((t[0][0], t[-1][1]) for t in keep), reverse=True)
                first = keep[0]
                moved = m.lines[first[0][0]:first[-1][1] + 1]
                if any(M.declaration(x) for x in moved):
                    continue
                ind = M.indent(m.lines[s])
                ded = [ind + x.strip() if not x.startswith(M.indent(moved[0])) else ind + x[len(M.indent(moved[0])):]
                       for x in moved]
                new = m.lines[:]
                new[e + 1:e + 1] = ded
                for a0, a1 in drop:
                    del new[a0:a1 + 1]
                out.append(('\n'.join(new), f'last {take} statements of the arms of line {s} written once after it', ()))
    return out


IF_HEAD = re.compile(r'^(?P<ind>\s*)(?P<kw>if|else if|while)\s*\((?P<cond>.*)\)\s*$')
MASK = re.compile(r'^(?P<x>[A-Za-z_][\w\.\->\[\]]*)\s*&\s*(?P<k>0[xX][0-9a-fA-F]+|\d+)[uU]?$')
MASK_OR = re.compile(r'^(?P<x>[A-Za-z_][\w\.\->\[\]]*)\s*&\s*\((?P<ks>[^()]+)\)$')


def _bits(k):
    return [1 << b for b in range(32) if k >> b & 1]


def mask_split(body, cx):
    """if (x & 5) -> if ((x & 1) || (x & 4)) (two to four bits), if (x & (A | B)) -> if ((x & A) || (x & B)),
    and the reverse: if ((x & A) || (x & B)) -> if (x & (A | B))."""
    m, out = M.Model(body), []
    for i, l in enumerate(m.lines):
        g = IF_HEAD.match(M.code(l).rstrip())
        if not g:
            continue
        cond = g.group('cond').strip()
        new_conds = []
        k = MASK.match(cond)
        if k:
            v = int(k.group('k'), 0)
            bits = _bits(v)
            if 2 <= len(bits) <= 4:
                hexy = k.group('k').lower().startswith('0x')
                new_conds.append(' || '.join(f'({k.group("x")} & {hex(b) if hexy else b})' for b in bits))
        k = MASK_OR.match(cond)
        if k:
            parts = [p.strip() for p in k.group('ks').split('|')]
            if 2 <= len(parts) <= 4 and all(re.fullmatch(r'\w+', p) for p in parts):
                new_conds.append(' || '.join(f'({k.group("x")} & {p})' for p in parts))
        parts = [p.strip() for p in re.split(r'\|\|', cond)]
        if len(parts) >= 2:
            ms = [re.fullmatch(r'\((?P<x>[A-Za-z_][\w\.\->\[\]]*)\s*&\s*(?P<k>\w+)\)', p) for p in parts]
            if all(ms) and len({x.group('x') for x in ms}) == 1:
                ks = [x.group('k') for x in ms]
                new_conds.append(f'{ms[0].group("x")} & ({" | ".join(ks)})')
                if all(re.fullmatch(r'0[xX][0-9a-fA-F]+|\d+', x) for x in ks):
                    v = 0
                    for x in ks:
                        v |= int(x, 0)
                    new_conds.append(f'{ms[0].group("x")} & {hex(v) if ks[0].lower().startswith("0x") else v}')
        for nc in new_conds:
            new = m.lines[:i] + [f'{g.group("ind")}{g.group("kw")} ({nc})'] + m.lines[i + 1:]
            out.append(('\n'.join(new), f'line {i}: mask test {cond} -> {nc}', ()))
    return out


def _case_groups(m, op):
    """[(start, end)] line spans of the case groups directly in the switch block op, or None."""
    lines = m.lines
    groups, cur = [], None
    for q in range(op + 1, m.close[op]):
        c = M.code(lines[q]).strip()
        if not c:
            continue
        if m.depth[q] == m.depth[op] + 1 and re.match(r'(case\b|default\s*:)', c):
            prev = M.code(lines[m.prev_sig(q)]).strip()
            if cur is not None and not re.match(r'(case\b|default\s*:)', prev):
                groups.append((cur, m.prev_sig(q)))
                cur = q
            elif cur is None:
                cur = q
    if cur is not None:
        groups.append((cur, m.prev_sig(m.close[op])))
    for s, e in groups:
        last = M.code(lines[e]).strip()
        if not re.match(r'(break|return|continue|goto)\b|throw\b', last) and last != '}':
            return None
        if last == '}':
            # a braced case body: its last statement must jump
            o = next((x for x in m.close if m.close[x] == e), None)
            if o is None or not M.ends_in_jump(m, o):
                return None
    return groups


def case_order(body, cx):
    """Adjacent case groups of a switch exchanged (each group must end in a jump)."""
    m, out = M.Model(body), []
    for i, l in enumerate(m.lines):
        if not re.match(r'\s*switch\s*\(', M.code(l)):
            continue
        op = m.next_sig(i)
        if op not in m.close:
            continue
        groups = _case_groups(m, op)
        if not groups or len(groups) < 2:
            continue
        for (a0, a1), (b0, b1) in zip(groups, groups[1:]):
            new = m.lines[:a0] + m.lines[b0:b1 + 1] + m.lines[a1 + 1:b0] + m.lines[a0:a1 + 1] + m.lines[b1 + 1:]
            out.append(('\n'.join(new), f'switch at line {i}: case groups at {a0} and {b0} exchanged', ()))
        # each group moved to the front
        for (b0, b1) in groups[2:]:
            a0 = groups[0][0]
            new = m.lines[:a0] + m.lines[b0:b1 + 1] + m.lines[a0:b0] + m.lines[b1 + 1:]
            out.append(('\n'.join(new), f'switch at line {i}: case group at {b0} moved first', ()))
    return out


FOR_N = re.compile(r'^(?P<ind>\s*)for\s*\(\s*(?P<decl>(?:unsigned\s+)?(?:int|long|short)\s+)?(?P<i>[A-Za-z_]\w*)\s*=\s*0\s*;\s*'
                   r'(?P=i)\s*<\s*(?P<n>\d+)\s*;\s*(?:(?P=i)\s*\+\+|\+\+\s*(?P=i))\s*\)\s*$')
ELEM = re.compile(r'^(?P<ind>\s*)(?P<arr>[A-Za-z_][\w\.\->]*)\s*\[\s*(?P<k>\d+)\s*\](?P<rest>(?:\s*(?:\.|->)\s*\w+)*\s*=\s*(?P<v>[^;]+));\s*$')


def unroll(body, cx):
    """for (i = 0; i < N; i++) { a[i] = v; }  ->  a[0] = v; ... a[N-1] = v;  (N <= 8, v not reading i),
    and the reverse for a run of N >= 2 such stores when the body has a loop counter it can reuse."""
    m, out = M.Model(body), []
    for i, l in enumerate(m.lines):
        f = FOR_N.match(M.code(l).rstrip())
        if not f:
            continue
        n, var = int(f.group('n')), f.group('i')
        if not 2 <= n <= 8:
            continue
        o = m.next_sig(i)
        if o not in m.close:
            continue
        inner = [x for x in m.lines[o + 1:m.close[o]] if x.strip()]
        if len(inner) != 1:
            continue
        g = re.match(r'^(?P<ind>\s*)(?P<arr>[A-Za-z_][\w\.\->]*)\s*\[\s*%s\s*\](?P<rest>[^;]*);\s*$' % re.escape(var),
                     M.code(inner[0]))
        if not g or M.mentions(g.group('rest'), var) or M.has_call(g.group('rest')):
            continue
        if not f.group('decl') and any(M.mentions(x, var) for x in m.lines[m.close[o] + 1:]):
            continue        # the counter is read after the loop
        ind = f.group('ind')
        stores = [f'{ind}{g.group("arr")}[{k}]{g.group("rest")};' for k in range(n)]
        new = m.lines[:i] + stores + m.lines[m.close[o] + 1:]
        out.append(('\n'.join(new), f'loop at line {i} written out ({n} stores)', ()))
    # reverse: a run of a[0..N-1] = v with the same v
    counters = [d for d in ('i', 'k', 'n', 'j') if re.search(r'\b(?:int|long)\s+%s\s*;' % d, M.code(body))]
    for op in m.blocks():
        sts = m.statements(op)
        k = 0
        while k < len(sts):
            run = []
            while k < len(sts) and sts[k][0] == sts[k][1]:
                g = ELEM.match(M.code(m.lines[sts[k][0]]))
                if not g or int(g.group('k')) != len(run) or run and (g.group('arr'), g.group('rest')) != run[0]:
                    break
                run.append((g.group('arr'), g.group('rest')))
                k += 1
            if len(run) >= 2 and not M.has_call(run[0][1]):
                s0, s1 = sts[k - len(run)][0], sts[k - 1][1]
                ind = M.indent(m.lines[s0])
                u = M.unit(body)
                for cnt in (counters[:1] or []):
                    if any(M.mentions(m.text(*st), cnt) for st in sts[k:]):
                        continue
                    loop = [f'{ind}for ({cnt} = 0; {cnt} < {len(run)}; {cnt}++)', f'{ind}{{',
                            f'{ind}{u}{run[0][0]}[{cnt}]{run[0][1]};', f'{ind}}}']
                    new = m.lines[:s0] + loop + m.lines[s1 + 1:]
                    out.append(('\n'.join(new), f'stores at lines {s0}-{s1} written as a loop', ()))
            k += 1 if not run else 0
    return out


POSTINC = re.compile(r'^(?P<ind>\s*)(?P<arr>[A-Za-z_][\w\.\->]*)\s*\[\s*(?P<n>[A-Za-z_][\w\.\->]*)\s*\+\+\s*\](?P<rest>\s*=[^;]+);\s*$')
TWO = re.compile(r'^(?P<ind>\s*)(?P<arr>[A-Za-z_][\w\.\->]*)\s*\[\s*(?P<n>[A-Za-z_][\w\.\->]*)\s*\](?P<rest>\s*=[^;]+);\s*$')


def post_increment(body, cx):
    """a[n++] = v;  <->  a[n] = v; n++;   (v does not read n)."""
    m, out = M.Model(body), []
    for i, l in enumerate(m.lines):
        c = M.code(l)
        g = POSTINC.match(c)
        if g and not re.search(r'\b%s\b' % re.escape(g.group('n')), g.group('rest')):
            ind = g.group('ind')
            new = m.lines[:i] + [f'{ind}{g.group("arr")}[{g.group("n")}]{g.group("rest")};', f'{ind}{g.group("n")}++;'] + m.lines[i + 1:]
            out.append(('\n'.join(new), f'line {i}: {g.group("n")}++ in its own statement', ()))
            continue
        g = TWO.match(c)
        j = m.next_sig(i)
        if g and j < len(m.lines) and m.starts_statement(i):
            n = g.group('n')
            if re.fullmatch(r'\s*(?:%s\s*\+\+|\+\+\s*%s)\s*;\s*' % (re.escape(n), re.escape(n)), M.code(m.lines[j])) and \
                    not re.search(r'\b%s\b' % re.escape(n.split('->')[-1].split('.')[-1]), g.group('rest')):
                ind = g.group('ind')
                new = m.lines[:i] + [f'{ind}{g.group("arr")}[{n}++]{g.group("rest")};'] + m.lines[i + 1:j] + m.lines[j + 1:]
                out.append(('\n'.join(new), f'lines {i}-{j}: {n}++ inside the index', ()))
    return out


SIGNED = re.compile(r'^(?P<ind>\s*)(?P<u>unsigned\s+)?(?P<t>int|long|short|char)(?P<rest>\s+[A-Za-z_]\w*\s*(?:=[^;]+)?;\s*)$')
FOR_SIGNED = re.compile(r'^(?P<pre>\s*for\s*\(\s*)(?P<u>unsigned\s+)?(?P<t>int|long|short|char)(?P<rest>\s+[A-Za-z_]\w*\s*=.*)$')


def signedness(body, cx):
    """A local's integer type made unsigned, or signed again (not where it is compared with a
    negative number or tested with >= 0 / < 0, which would change the result)."""
    m, out = M.Model(body), []
    for i, l in enumerate(m.lines):
        c = M.code(l)
        g = SIGNED.match(c) or FOR_SIGNED.match(c)
        if not g:
            continue
        name = re.match(r'\s+([A-Za-z_]\w*)', g.group('rest')).group(1)
        text = M.code(body)
        if not g.group('u') and (re.search(r'\b%s\b\s*(?:>=|<)\s*0\b|\b0\s*(?:<=|>)\s*%s\b|\b%s\b\s*[<>]=?\s*-' % (name, name, name), text)
                                 or re.search(r'=\s*-\s*\d', g.group('rest'))
                                 or re.search(r'\b%s\b\s*(?:>>|/|%%)' % name, text)
                                 or re.search(r'\(\s*float\s*\)\s*%s\b' % name, text)):
            continue
        if g.group('u'):
            new_l = l.replace(g.group('u') + g.group('t'), g.group('t'), 1)
        else:
            new_l = l.replace(g.group('t'), 'unsigned ' + g.group('t'), 1)
        if new_l == l:
            continue
        new = m.lines[:i] + [new_l] + m.lines[i + 1:]
        out.append(('\n'.join(new), f'line {i}: {name} {"signed" if g.group("u") else "unsigned"}', ()))
    return out


def decl_order(body, cx):
    """Two adjacent declarations exchanged (neither initialiser reads the other's name, no calls)."""
    m, out = M.Model(body), []
    for op in m.blocks():
        sts = m.statements(op)
        for (s1, e1), (s2, e2) in zip(sts, sts[1:]):
            if s1 != e1 or s2 != e2:
                continue
            d1, d2 = M.declaration(m.lines[s1]), M.declaration(m.lines[s2])
            if not d1 or not d2:
                continue
            i1, i2 = d1.group('init') or '', d2.group('init') or ''
            if M.mentions(i2, d1.group('name')) or M.has_call(i1) and M.has_call(i2) or \
                    M.has_call(i1) and M.reads_memory(i2) or M.has_call(i2) and M.reads_memory(i1):
                continue
            new = m.lines[:s1] + [m.lines[s2], m.lines[s1]] + m.lines[e2 + 1:]
            out.append(('\n'.join(new), f'declarations at lines {s1} and {s2} exchanged', ()))
    return out


EQ_HEAD = re.compile(r'^(?P<ind>\s*)if\s*\(\s*(?P<x>[A-Za-z_][\w\.\->\[\]]*)\s*==\s*(?P<k>-?\w+)\s*\)\s*$')


def if_to_switch(body, cx):
    """if (x == K) {A} [else {B}]  ->  switch (x) { case K: {A} break; [default: {B} break;] }
    (arms without break/continue of their own, x an integer the compiler reads once)."""
    m, out = M.Model(body), []
    u = M.unit(body)
    for op in m.blocks():
        for s, e in m.statements(op):
            g = EQ_HEAD.match(M.code(m.lines[s]))
            if not g or re.fullmatch(r'\d+\.\d*f?|.*\.\d+f', g.group('k')):
                continue
            a = M._arms(m, s, e)
            if not a or len(a[0]) > 2:
                continue
            arms = a[0]
            if len(arms) == 2 and not a[1]:
                continue
            texts = [m.lines[o + 1:c] for o, c in arms]
            if any(re.search(r'\b(break|continue)\b', M.code('\n'.join(t))) for t in texts):
                continue
            ind = g.group('ind')
            new_lines = [f'{ind}switch ({g.group("x")})', f'{ind}{{', f'{ind}case {g.group("k")}:']
            new_lines += [u + x if x.strip() else x for x in texts[0]]
            if not M.ends_in_jump(m, arms[0][0]):
                new_lines.append(f'{ind}{u}break;')
            if len(arms) == 2:
                new_lines.append(f'{ind}default:')
                new_lines += [u + x if x.strip() else x for x in texts[1]]
                if not M.ends_in_jump(m, arms[1][0]):
                    new_lines.append(f'{ind}{u}break;')
            new_lines.append(f'{ind}}}')
            new = m.lines[:s] + new_lines + m.lines[e + 1:]
            out.append(('\n'.join(new), f'if at line {s} written as a one-case switch', ()))
    return out


LEVERS = [split_expr, merge_expr, fold_init, swap_operands, swap_stores, else_unwrap, else_wrap, return_chain, tail_into_arms,
          tail_out_of_arms, mask_split, case_order, unroll, post_increment, signedness, decl_order, if_to_switch]
