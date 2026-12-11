"""Whether a rewrite of a body still does what the start does (`xbx search`'s acceptance check).

summary(body) runs the body symbolically along every path: each `if`, `&&`,
`||`, `?:` and `switch` forks, and a path records the conditions it assumed,
the stores to memory, the calls with their arguments and the value it
returns. Locals are substituted by their values, so naming a value, splitting
an expression across statements (`x = a; x += b;`), moving a declaration,
duplicating a tail into both arms, chaining ifs with else, writing a ternary
as an if/else or an `if (x == K)` as a one-case switch all give the same set
of paths; dropping a store on one path, returning another value or passing
another argument does not.

Values are canonical expression trees: the operands of commutative operators
sorted, `a > b` read as `b < a`, `x != 0` as `x` in a condition, numbers by
value. A read of memory is tagged with the number of stores and calls before
it on its path, so a read moved across a store to the same place, or across
a call, is a different value. Members, globals, parameters: anything the body
does not declare is memory. Loops are not unrolled (except a `for` from 0 to a
constant of at most 8 whose counter the body does not write): a loop is one
effect, the set of paths of its body (with the step), and every variable the
loop writes is unknown after it.

equivalent(a, b) -> (True | False | None, why): None when either body uses
something the reader does not handle (goto, labels, inline asm, ...).
"""
import functools, re

TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|0[xX][0-9a-fA-F]+[uUlL]*|\d+\.\d*(?:[eE][-+]?\d+)?[fFlL]?'
                   r'|\.\d+(?:[eE][-+]?\d+)?[fFlL]?|\d+(?:[eE][-+]?\d+)?[uUlLfF]*|[A-Za-z_]\w*|->|\+\+|--|<<=|>>=|<<|>>'
                   r'|<=|>=|==|!=|&&|\|\||[-+*/%&|^]=|::|\S')
BINARY = {'*': 13, '/': 13, '%': 13, '+': 12, '-': 12, '<<': 11, '>>': 11, '<': 10, '<=': 10, '>': 10, '>=': 10,
          '==': 9, '!=': 9, '&': 8, '^': 7, '|': 6, '&&': 5, '||': 4}
ASSIGN = {'=', '+=', '-=', '*=', '/=', '%=', '&=', '|=', '^=', '<<=', '>>='}
COMMUTATIVE = {'*', '+', '&', '|', '^', '==', '!='}
TYPE_WORDS = {'int', 'long', 'short', 'char', 'unsigned', 'signed', 'float', 'double', 'bool', 'void', 'const',
              'struct', 'class', 'volatile', '__int64', 'enum', 'union'}
STMT_WORDS = {'if', 'else', 'for', 'while', 'do', 'switch', 'case', 'default', 'return', 'break', 'continue', 'goto',
              'delete', 'new', 'throw', 'try', 'catch', 'sizeof', 'this', 'operator', 'static_cast',
              'reinterpret_cast', 'const_cast', 'dynamic_cast', '__asm', '_asm'}
MAX_PATHS = 4096


class Unsupported(Exception):
    pass


class TooMany(Exception):
    pass


def strip_comments(text):
    text = re.sub(r'/\*.*?\*/', ' ', text, flags=re.S)
    return re.sub(r'//[^\n]*', '', text)


def tokenize(text):
    return TOKEN.findall(strip_comments(text))


# ---------------------------------------------------------------- expressions

def literal(t):
    """A canonical number for a numeric token, else None."""
    if re.fullmatch(r'0[xX][0-9a-fA-F]+[uUlL]*', t):
        return ('num', int(re.sub(r'[uUlL]+$', '', t), 16))
    if re.fullmatch(r'\d+[uUlL]*', t):
        return ('num', int(re.sub(r'[uUlL]+$', '', t), 8 if len(t) > 1 and t[0] == '0' and t.rstrip('uUlL').isdigit() else 10))
    if re.fullmatch(r'(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?[fFlL]?', t):
        kind = 'f' if t[-1] in 'fF' else 'd'
        return ('flt', float(t.rstrip('fFlL')), kind)
    return None


class Parser:
    """Expression trees from tokens: ('num', v) ('flt', v, k) ('str', s) ('id', name) ('bin', op, a, b)
    ('un', op, a) ('post', op, a) ('cast', type, a) ('call', f, args) ('mem', a, field, arrow) ('idx', a, i)
    ('cond', c, a, b) ('asg', op, lhs, rhs) ('comma', a, b) ('sizeof', text) ('new', text)."""

    def __init__(self, toks, types=()):
        self.t, self.k, self.types = toks, 0, set(types)

    def peek(self, d=0):
        k = self.k + d
        return self.t[k] if k < len(self.t) else None

    def take(self, want=None):
        x = self.peek()
        if want is not None and x != want:
            raise Unsupported(f'expected {want!r}, got {x!r}')
        self.k += 1
        return x

    def expr(self):
        a = self.assign()
        while self.peek() == ',':
            self.take()
            a = ('comma', a, self.assign())
        return a

    def assign(self):
        a = self.cond()
        if self.peek() in ASSIGN:
            op = self.take()
            return ('asg', op, a, self.assign())
        return a

    def cond(self):
        c = self.binary(4)
        if self.peek() == '?':
            self.take()
            a = self.assign()
            self.take(':')
            b = self.assign()
            return ('cond', c, a, b)
        return c

    def binary(self, level):
        a = self.unary()
        while True:
            op = self.peek()
            p = BINARY.get(op)
            if p is None or p < level:
                return a
            self.take()
            b = self.binary(p + 1)
            a = ('bin', op, a, b)

    def is_type_at(self, k):
        """Whether a parenthesised type name starts at token k (just after '(')."""
        j, words = k, 0
        while j < len(self.t) and (self.t[j] in TYPE_WORDS or re.fullmatch(r'[A-Za-z_]\w*', self.t[j] or '')
                                   or self.t[j] in ('::',)):
            if self.t[j] not in TYPE_WORDS and self.t[j] != '::':
                words += 1
            j += 1
        while j < len(self.t) and self.t[j] in ('*', '&', 'const'):
            j += 1
        if j >= len(self.t) or self.t[j] != ')' or j == k:
            return None
        inner = self.t[k:j]
        named = [x for x in inner if re.fullmatch(r'[A-Za-z_]\w*', x) and x not in TYPE_WORDS]
        if any(x in TYPE_WORDS for x in inner) or any(x in ('*', '&') for x in inner) or \
                (len(named) == 1 and (named[0] in self.types or re.match(r'[A-Z]', named[0]))):
            nxt = self.t[j + 1] if j + 1 < len(self.t) else None
            if nxt is None or nxt in (')', ';', ',', ']', ':', '?') or (nxt in BINARY and nxt not in ('*', '&', '-', '+')):
                return None
            return j
        return None

    def unary(self):
        x = self.peek()
        if x in ('-', '+', '!', '~', '*', '&'):
            self.take()
            return ('un', x, self.unary())
        if x in ('++', '--'):
            self.take()
            return ('pre', x, self.unary())
        if x == 'sizeof':
            self.take()
            start = self.k
            if self.peek() == '(':
                depth = 0
                while True:
                    y = self.take()
                    depth += y == '('
                    depth -= y == ')'
                    if depth == 0:
                        break
            else:
                self.unary()
            return ('sizeof', ' '.join(self.t[start:self.k]))
        if x == 'new':
            self.take()
            start = self.k
            if self.peek() == '(':
                raise Unsupported('placement new')
            while self.peek() is not None and (re.fullmatch(r'[A-Za-z_]\w*', self.peek()) or self.peek() in ('::', '*')):
                self.take()
            typ = ' '.join(self.t[start:self.k])
            args = ()
            if self.peek() == '(':
                self.take()
                a = []
                if self.peek() != ')':
                    a.append(self.assign())
                    while self.peek() == ',':
                        self.take()
                        a.append(self.assign())
                self.take(')')
                args = tuple(a)
            elif self.peek() == '[':
                self.take()
                args = (self.expr(),)
                self.take(']')
                typ += '[]'
            return self.postfix(('new', typ, args))
        if x == 'delete':
            self.take()
            arr = False
            if self.peek() == '[':
                self.take()
                self.take(']')
                arr = True
            return ('delete', arr, self.unary())
        if x == '(':
            j = self.is_type_at(self.k + 1)
            if j is not None:
                typ = ' '.join(self.t[self.k + 1:j])
                self.k = j + 1
                return ('cast', typ, self.unary())
        if x in ('static_cast', 'reinterpret_cast', 'const_cast'):
            self.take()
            self.take('<')
            start = self.k
            while self.peek() != '>':
                self.take()
            typ = ' '.join(self.t[start:self.k])
            self.take('>')
            self.take('(')
            a = self.expr()
            self.take(')')
            return self.postfix(('cast', typ, a))
        return self.postfix(self.primary())

    def primary(self):
        x = self.take()
        if x is None:
            raise Unsupported('end of expression')
        if x == '(':
            a = self.expr()
            self.take(')')
            return a
        n = literal(x)
        if n:
            return n
        if x[0] in '"\'':
            return ('str', x)
        if x == '::' and re.fullmatch(r'[A-Za-z_]\w*', self.peek() or ''):     # ::operator delete(p), ::name
            x = self.take()
        if re.fullmatch(r'[A-Za-z_]\w*', x):
            name = x
            while self.peek() == '::':
                self.take()
                name += '::' + self.take()
            if name == 'operator' or name.endswith('::operator'):     # operator new(0x6c)
                name += ' ' + self.operator_symbol()
            if name in ('__asm', '_asm', 'goto'):
                raise Unsupported(name)
            return ('id', name)
        raise Unsupported(f'token {x!r}')

    def operator_symbol(self):
        """The rest of an operator function's name after `operator`: new, delete[], =, (), ..."""
        op = self.take()
        if op is None:
            raise Unsupported('operator without a name')
        if op in ('new', 'delete') and self.peek() == '[':
            self.take()
            self.take(']')
            op += '[]'
        elif op in ('(', '['):
            op += self.take(')' if op == '(' else ']')
        return op

    def postfix(self, a):
        while True:
            x = self.peek()
            if x == '(':
                self.take()
                args = []
                if self.peek() != ')':
                    args.append(self.assign())
                    while self.peek() == ',':
                        self.take()
                        args.append(self.assign())
                self.take(')')
                a = ('call', a, tuple(args))
            elif x == '[':
                self.take()
                i = self.expr()
                self.take(']')
                a = ('idx', a, i)
            elif x in ('.', '->'):
                self.take()
                f = self.take()
                if f == 'operator':                                 # a->operator=(b)
                    f += ' ' + self.operator_symbol()
                a = ('mem', a, f, x == '->')
            elif x in ('++', '--'):
                self.take()
                a = ('post', x, a)
            else:
                return a


def parse_expr(toks, types=()):
    p = Parser(toks, types)
    e = p.expr()
    if p.k != len(toks):
        raise Unsupported(f'trailing {toks[p.k:p.k + 3]}')
    return e


# ---------------------------------------------------------------- statements

def _match(toks, k, open_, close):
    depth = 0
    for j in range(k, len(toks)):
        depth += toks[j] == open_
        depth -= toks[j] == close
        if depth == 0:
            return j
    raise Unsupported('unbalanced')


def _until(toks, k, stop=';'):
    """Index of the first `stop` at depth 0 from k."""
    depth = 0
    for j in range(k, len(toks)):
        if toks[j] in '([{':
            depth += 1
        elif toks[j] in ')]}':
            depth -= 1
        elif toks[j] == stop and depth == 0:
            return j
    raise Unsupported(f'no {stop!r}')


DECL_HEAD = re.compile(r'^(?:(?:const|unsigned|signed|struct|class|static|register|volatile)\s+)*[A-Za-z_]\w*'
                       r'(?:\s*::\s*[A-Za-z_]\w*)*(?:\s+(?:long|int|short|char|const))*$')


def _declaration(toks, k, known_types):
    """(end of the type tokens, ) when a declaration starts at k, else None."""
    j = k
    words = []
    while j < len(toks) and (toks[j] in TYPE_WORDS or toks[j] in ('static', 'register') or toks[j] == '::'
                             or re.fullmatch(r'[A-Za-z_]\w*', toks[j])):
        if toks[j] in STMT_WORDS:
            return None
        words.append(toks[j])
        j += 1
    named = [w for w in words if w not in TYPE_WORDS and w not in ('static', 'register', '::')]
    # type words then (pointer stars) then a name: `T name`, `T *name`, `unsigned name`
    stars = j
    while stars < len(toks) and toks[stars] in ('*', '&', 'const'):
        stars += 1
    if stars > j:          # T *name
        if stars < len(toks) and re.fullmatch(r'[A-Za-z_]\w*', toks[stars]) and words:
            return j
        return None
    # no stars: the last word is the name, the words before it the type
    if len(words) < 2:
        return None
    if j == len(toks) or toks[j] in ('=', ';', '[', ',', '('):
        typ = words[:-1]
        if all(w in TYPE_WORDS or w in ('static', 'register') for w in typ) or (
                len([w for w in typ if w not in TYPE_WORDS]) == 1 and
                (typ[-1] in known_types or re.match(r'[A-Z_]', [w for w in typ if w not in TYPE_WORDS][0]) or
                 any(w in TYPE_WORDS for w in typ))):
            if j < len(toks) and toks[j] == '(' and not any(w in TYPE_WORDS for w in typ):
                return k + len(words) - 1     # T name(args): a constructor call of a local
            return k + len(words) - 1
    return None


def parse_block(toks, types):
    """[statement] from tokens. Statements: ('expr', e) ('decl', [(name, init or None, is_array)])
    ('if', c, then, else) ('while', c, body) ('do', body, c) ('for', init, c, step, body) ('switch', x, items)
    ('case', value) ('default',) ('return', e) ('break',) ('continue',) ('block', stmts)."""
    out, k = [], 0
    while k < len(toks):
        s, k = parse_stmt(toks, k, types)
        if s is not None:
            out.append(s)
    return out


def parse_stmt(toks, k, types):
    x = toks[k]
    if x == ';':
        return None, k + 1
    if x == '{':
        e = _match(toks, k, '{', '}')
        return ('block', parse_block(toks[k + 1:e], types)), e + 1
    if x in ('goto', '__asm', '_asm', 'try', 'throw', 'asm'):
        raise Unsupported(x)
    if x == 'if':
        e = _match(toks, k + 1, '(', ')')
        c = parse_expr(toks[k + 2:e], types)
        then, k2 = parse_stmt(toks, e + 1, types)
        other = None
        if k2 < len(toks) and toks[k2] == 'else':
            other, k2 = parse_stmt(toks, k2 + 1, types)
        return ('if', c, then, other), k2
    if x == 'while':
        e = _match(toks, k + 1, '(', ')')
        c = parse_expr(toks[k + 2:e], types)
        body, k2 = parse_stmt(toks, e + 1, types)
        return ('while', c, body), k2
    if x == 'do':
        body, k2 = parse_stmt(toks, k + 1, types)
        if toks[k2] != 'while':
            raise Unsupported('do without while')
        e = _match(toks, k2 + 1, '(', ')')
        c = parse_expr(toks[k2 + 2:e], types)
        return ('do', body, c), e + 2
    if x == 'for':
        e = _match(toks, k + 1, '(', ')')
        inner = toks[k + 2:e]
        a = _until(inner, 0)
        b = _until(inner, a + 1)
        init = parse_stmt(inner[:a + 1], 0, types)[0] if a else None
        c = parse_expr(inner[a + 1:b], types) if b > a + 1 else ('num', 1)
        step = parse_expr(inner[b + 1:], types) if b + 1 < len(inner) else None
        body, k2 = parse_stmt(toks, e + 1, types)
        return ('for', init, c, step, body), k2
    if x == 'switch':
        e = _match(toks, k + 1, '(', ')')
        v = parse_expr(toks[k + 2:e], types)
        if toks[e + 1] != '{':
            raise Unsupported('switch without block')
        f = _match(toks, e + 1, '{', '}')
        return ('switch', v, parse_block(toks[e + 2:f], types)), f + 1
    if x == 'case':
        e = _until(toks, k + 1, ':') if '?' not in toks[k:k + 8] else None
        if e is None:
            raise Unsupported('case with ?:')
        return ('case', parse_expr(toks[k + 1:e], types)), e + 1
    if x == 'default' and k + 1 < len(toks) and toks[k + 1] == ':':
        return ('default',), k + 2
    if x == 'return':
        e = _until(toks, k)
        return ('return', parse_expr(toks[k + 1:e], types) if e > k + 1 else None), e + 1
    if x == 'break':
        return ('break',), k + 2
    if x == 'continue':
        return ('continue',), k + 2
    if re.fullmatch(r'[A-Za-z_]\w*', x) and k + 1 < len(toks) and toks[k + 1] == ':' and \
            (k + 2 >= len(toks) or toks[k + 2] != ':'):
        raise Unsupported('label')
    e = _until(toks, k)
    st = toks[k:e]
    d = _declaration(st, 0, types)
    if d is not None:
        return ('decl', _declarators(st, d, types)), e + 1
    return ('expr', parse_expr(st, types)), e + 1


def _declarators(st, k, types):
    """[(name, init, array)] of the declarators after the type tokens st[:k]."""
    out, parts, depth, cur = [], [], 0, []
    for t in st[k:]:
        if t in '([{':
            depth += 1
        elif t in ')]}':
            depth -= 1
        if t == ',' and depth == 0:
            parts.append(cur)
            cur = []
        else:
            cur.append(t)
    parts.append(cur)
    for p in parts:
        while p and p[0] in ('*', '&', 'const'):
            p = p[1:]
        if not p:
            raise Unsupported('declarator')
        name = p[0]
        rest = p[1:]
        array = False
        while rest and rest[0] == '[':
            e = _match(rest, 0, '[', ']')
            rest = rest[e + 1:]
            array = True
        init = None
        if rest and rest[0] == '=':
            if rest[1] == '{':
                init = ('aggregate', ' '.join(rest[1:]))
            else:
                init = parse_expr(rest[1:], types)
        elif rest and rest[0] == '(':
            e = _match(rest, 0, '(', ')')
            init = ('ctor', tuple(parse_expr(a, types) for a in _split_args(rest[1:e])))
        elif rest:
            raise Unsupported('declarator tail')
        out.append((name, init, array))
    return out


def _split_args(toks):
    if not toks:
        return []
    out, cur, depth = [], [], 0
    for t in toks:
        if t in '([{':
            depth += 1
        elif t in ')]}':
            depth -= 1
        if t == ',' and depth == 0:
            out.append(cur)
            cur = []
        else:
            cur.append(t)
    out.append(cur)
    return out


# ---------------------------------------------------------------- symbolic execution

def canon(v):
    """A canonical form of a value tree (hashable)."""
    if not isinstance(v, tuple) or not v:
        return v
    k = v[0]
    if k == 'bin' and len(v) == 4 and isinstance(v[1], str):
        op, a, b = v[1], canon(v[2]), canon(v[3])
        if op in ('>', '>='):
            op, a, b = {'>': '<', '>=': '<='}[op], b, a
        if op in COMMUTATIVE and repr(a) > repr(b):
            a, b = b, a
        return ('bin', op, a, b)
    if k == 'cast' and len(v) == 3 and _int32(v[1]):
        a = canon(v[2])
        # a 32-bit integer cast of a value that is already a 32-bit integer (bit operations, an integer
        # literal, another such cast) keeps its bits
        if a[0] == 'num' or a[0] == 'bin' and a[1] in INT_OPS or a[0] == 'cast' and _int32(a[1]):
            return a
        return ('cast', v[1], a)
    return tuple(canon(x) if isinstance(x, tuple) else x for x in v)


INT_OPS = ('|', '&', '^', '<<', '>>', '%')


def _int32(t):
    t = t if isinstance(t, str) else ' '.join(t) if isinstance(t, (tuple, list)) else ''
    return re.sub(r'\s+', ' ', t.strip()) in ('int', 'unsigned int', 'unsigned', 'signed int', 'long', 'unsigned long',
                                              'DWORD', 'UINT', 'u32', 's32', 'int32_t', 'uint32_t')


def truth(c):
    """(atom, polarity) of a condition: x != 0 -> (x, True), !x -> (x, False), a >= b -> (b <= a ...)."""
    pol = True
    while True:
        if c[0] == 'un' and c[1] == '!':
            c, pol = c[2], not pol
        elif c[0] == 'bin' and c[1] in ('!=', '==') and c[3] in (('num', 0), ('flt', 0.0, 'f'), ('flt', 0.0, 'd'), ('id', 'NULL')):
            pol = pol if c[1] == '!=' else not pol
            c = c[2]
        elif c[0] == 'bin' and c[1] in ('!=', '==') and c[2] in (('num', 0), ('id', 'NULL')):
            pol = pol if c[1] == '!=' else not pol
            c = c[3]
        elif c[0] == 'bin' and c[1] == '>=':
            c, pol = ('bin', '<', c[2], c[3]), not pol
        elif c[0] == 'bin' and c[1] == '<=':
            c, pol = ('bin', '<', c[3], c[2]), not pol
        elif c[0] == 'cast' and c[1] in ('bool',):
            c = c[2]
        else:
            return canon(c), pol


def alias_class(place):
    """Stores to one class may change reads of the same class only: a member by its name, a global
    (or a member of this) by its name, anything through an index or a pointer as one class."""
    if place[0] == 'mem':
        return ('field', place[2])
    if place[0] == 'id':
        return ('name', place[1])
    return ('any',)


# Whether a call may change memory the function reads afterwards. False: a read of memory may move across
# a call (a declaration moved below a call, an argument hoisted above one); stores and calls still keep
# their order, and a read still moves only within the stores of its own alias class. True: also refuse
# reads moved across calls (sound when a callee writes what its caller reads, and refuses many rewrites
# that come with matches: declarations moved, temporaries inlined).
CALLS_WRITE = False


def tag(place, s):
    c = alias_class(place)
    return (s.version.get('calls', 0) if CALLS_WRITE else 0, s.version.get(c, 0), s.version.get(('any',), 0) if c != ('any',) else 0)


def bump(s):
    s.version['calls'] = s.version.get('calls', 0) + 1


class State:
    __slots__ = ('env', 'version', 'stores', 'effects', 'conds', 'ret', 'done', 'flow')

    def __init__(self):
        self.env = {}             # local name -> value
        self.version = {}         # 'calls' and each alias class of memory -> stores (and calls) so far
        self.stores = {}          # memory lvalue (canon) -> value, pending (flushed at calls and at the end)
        self.effects = []         # [('call', f, args) | ('store', lvalue, value) | ('loop', ...)]
        self.conds = []           # [(atom, polarity)]
        self.ret = None
        self.done = False         # returned
        self.flow = None          # 'break' / 'continue' pending

    def copy(self):
        s = State()
        s.env, s.version, s.stores = dict(self.env), dict(self.version), dict(self.stores)
        s.effects, s.conds, s.ret, s.done, s.flow = list(self.effects), list(self.conds), self.ret, self.done, self.flow
        return s

    def flush(self):
        for lv in sorted(self.stores, key=repr):
            self.effects.append(('store', lv, self.stores[lv]))
        self.stores = {}

    def signature(self):
        self.flush()
        conds = tuple(sorted(set(self.conds), key=repr))
        return (conds, tuple(self.effects), self.ret)


class Runner:
    def __init__(self, locals_):
        self.locals = set(locals_)
        self.paths = 0
        self.loop_id = 0
        self.arrays = set()

    # -- values
    def lvalue(self, e, s):
        """('local', name) or ('mem', canonical place) of an assignable expression (its sub-expressions evaluated)."""
        if e[0] == 'id' and e[1] in self.locals:
            return ('local', e[1])
        if e[0] == 'id':
            return ('mem', ('id', e[1]))
        if e[0] == 'mem':
            base = e[1]
            if not e[3] and base[0] == 'id' and base[1] in self.locals:
                return ('local', base[1] + '.' + e[2])       # a member of a local struct
            if not e[3]:
                inner = self.lvalue(base, s)
                if inner[0] == 'local':
                    return ('local', inner[1] + '.' + e[2])
                return ('mem', ('mem', inner[1], e[2], False))
            return ('mem', ('mem', self.value(base, s), e[2], True))
        if e[0] == 'idx':
            base = e[1]
            if base[0] == 'id' and base[1] in self.locals and base[1] in self.arrays:
                return ('local', base[1] + '[' + repr(self.value(e[2], s)) + ']')
            if base[0] == 'mem' and not base[3]:
                inner = self.lvalue(base, s)
                if inner[0] == 'local':
                    return ('local', inner[1] + '[' + repr(self.value(e[2], s)) + ']')
            return ('mem', ('idx', self.value(base, s), self.value(e[2], s)))
        if e[0] == 'un' and e[1] == '*':
            return ('mem', ('deref', self.value(e[2], s)))
        if e[0] == 'cast':
            return self.lvalue(e[2], s)
        raise Unsupported(f'lvalue {e[0]}')

    def read(self, lv, s):
        if lv[0] == 'local':
            if lv[1] in s.env:
                return s.env[lv[1]]
            root = re.match(r'[A-Za-z_]\w*', lv[1]).group(0)
            if root in s.env and s.env[root] == ('uninit',):
                return ('uninit', lv[1])
            return ('local?', lv[1])
        place = canon(lv[1])
        if place in s.stores:
            return s.stores[place]
        return ('read', place, tag(place, s))

    def write(self, lv, v, s):
        if lv[0] == 'local':
            s.env[lv[1]] = v
            # writing a whole struct local forgets its members
            for k in [k for k in s.env if k.startswith(lv[1] + '.') or k.startswith(lv[1] + '[')]:
                if k != lv[1]:
                    del s.env[k]
        else:
            place = canon(lv[1])
            s.stores[place] = v
            c = alias_class(place)
            s.version[c] = s.version.get(c, 0) + 1

    def value(self, e, s):
        """The value of e on path s; forks are handled by values() (this one refuses ?: && || with effects)."""
        vs = self.values(e, s)
        if len(vs) != 1:
            raise Fork(vs)
        return vs[0][1]

    def values(self, e, s):
        """[(state, value)]: evaluation of e from s, forked at ?:, && and || whose operands have effects."""
        k = e[0]
        if k in ('num', 'flt', 'str', 'sizeof'):
            return [(s, e)]
        if k == 'id':
            if e[1] in self.locals:
                return [(s, self.read(('local', e[1]), s))]
            return [(s, self.read(('mem', ('id', e[1])), s))]      # a member or global: a pending store first
        if k in ('mem', 'idx') or k == 'un' and e[1] == '*':
            out = []
            for s2, _ in self._eval_parts(e, s):
                if k == 'mem' and e[3] is False and e[1][0] != 'id' and e[1][0] not in ('mem', 'idx') and \
                        not (e[1][0] == 'un' and e[1][1] == '*'):
                    out.append((s2, ('field', self.value(e[1], s2), e[2])))    # a member of a returned struct
                    continue
                lv = self.lvalue(e, s2)
                out.append((s2, self.read(lv, s2)))
            return out
        if k == 'un' and e[1] == '&':
            lv = self.lvalue(e[2], s)
            return [(s, ('addr', lv[1] if lv[0] == 'mem' else ('local', lv[1])))]
        if k == 'un':
            return [(s2, ('un', e[1], v)) for s2, v in self.values(e[2], s)]
        if k == 'cast':
            return [(s2, canon(('cast', e[1], v))) for s2, v in self.values(e[2], s)]
        if k == 'bin' and e[1] in ('&&', '||'):
            out = []
            for s1, a in self.values(e[2], s):
                atom = truth(a)
                short = e[1] == '||'
                t = s1.copy()
                t.conds.append((atom[0], atom[1] == short))
                out.append((t, ('num', 1 if short else 0)))
                f = s1.copy()
                f.conds.append((atom[0], atom[1] != short))
                for s2, b in self.values(e[3], f):
                    out.append((s2, ('bool', b)))
            self._count(len(out))
            return out
        if k == 'bin':
            out = []
            for s1, a in self.values(e[2], s):
                for s2, b in self.values(e[3], s1):
                    out.append((s2, canon(('bin', e[1], a, b))))
            return out
        if k == 'cond':
            out = []
            for s1, c in self.values(e[1], s):
                atom = truth(c)
                t = s1.copy()
                t.conds.append(atom)
                out += self.values(e[2], t)
                f = s1.copy()
                f.conds.append((atom[0], not atom[1]))
                out += self.values(e[3], f)
            self._count(len(out))
            return out
        if k == 'call' and e[1][0] == 'id' and re.fullmatch(r'(?:element|value)_[0-9a-fA-F]{8}', e[1][1]):
            # the workbench's own reference helpers (mutators.HELPERS): an element, a member
            if e[1][1].startswith('element') and len(e[2]) == 2:
                return self.values(('idx', e[2][0], e[2][1]), s)
            if len(e[2]) == 1:
                return self.values(e[2][0], s)
        if k == 'call':
            out = []
            for s1, f in self._callee(e[1], s):
                # arguments last to first, as cl evaluates and pushes them (C++ leaves the order open), so a
                # call nested in a later argument runs before an earlier argument's read, as in the code
                args_states = [(s1, [])]
                for a in reversed(e[2]):
                    nxt = []
                    for s2, done in args_states:
                        for s3, v in self.values(a, s2):
                            nxt.append((s3, [v] + done))
                    args_states = nxt
                for s2, args in args_states:
                    s2.flush()
                    s2.effects.append(('call', f, tuple(args)))
                    bump(s2)
                    out.append((s2, ('result', f, tuple(args), s2.version['calls'])))
            return out
        if k == 'asg':
            out = []
            for s1, rhs in self.values(e[3], s):
                lv = self.lvalue(e[2], s1)
                if e[1] != '=':
                    old = self.read(lv, s1)
                    rhs = canon(('bin', e[1][:-1], old, rhs))
                self.write(lv, rhs, s1)
                out.append((s1, rhs))
            return out
        if k in ('pre', 'post'):
            lv = self.lvalue(e[2], s)
            old = self.read(lv, s)
            new = canon(('bin', '+' if e[1] == '++' else '-', old, ('num', 1)))
            self.write(lv, new, s)
            return [(s, new if k == 'pre' else old)]
        if k == 'new':
            out = []
            states = [(s, [])]
            for a in e[2]:
                states = [(s3, done + [v]) for s2, done in states for s3, v in self.values(a, s2)]
            for s2, args in states:
                s2.flush()
                s2.effects.append(('new', e[1], tuple(args)))
                bump(s2)
                out.append((s2, ('newobj', e[1], tuple(args), s2.version['calls'])))
            return out
        if k == 'delete':
            out = []
            for s2, v in self.values(e[2], s):
                s2.flush()
                s2.effects.append(('delete', e[1], v))
                bump(s2)
                out.append((s2, ('num', 0)))
            return out
        if k == 'comma':
            out = []
            for s1, _ in self.values(e[1], s):
                out += self.values(e[2], s1)
            return out
        raise Unsupported(f'expression {k}')

    def _callee(self, f, s):
        if f[0] == 'id':
            return [(s, ('fn', f[1]))]
        if f[0] == 'mem':
            out = []
            for s2, obj in self.values(f[1], s) if f[3] else [(s, self._object(f[1], s))]:
                out.append((s2, ('method', obj, f[2])))
            return out
        return [(s2, v) for s2, v in self.values(f, s)]

    def _object(self, e, s):
        """The object of a `.` call: its address when it is memory, the local's name when it is a local."""
        try:
            lv = self.lvalue(e, s)
        except Unsupported:
            return self.value(e, s)
        return ('local', lv[1]) if lv[0] == 'local' else ('addr', canon(lv[1]))

    def _eval_parts(self, e, s):
        """Forks of the sub-expressions of a memory access (an index or a pointer that forks)."""
        return [(s, None)]

    def _count(self, n):
        self.paths += n
        if self.paths > MAX_PATHS * 8:
            raise TooMany()

    # -- statements
    def run(self, stmts, states):
        for st in stmts:
            live = [s for s in states if not s.done and not s.flow]
            rest = [s for s in states if s.done or s.flow]
            if not live:
                return states
            nxt = []
            for s in live:
                nxt += self.stmt(st, s)
            states = merge(nxt) + rest
            if len(states) > MAX_PATHS:
                raise TooMany()
        return states

    def cond_split(self, c, s):
        """[(state, polarity)]: the states where condition c holds (True) or not (False)."""
        out = []
        if c[0] == 'bin' and c[1] in ('&&', '||'):
            short = c[1] == '||'
            for s1, p in self.cond_split(c[2], s):
                if p == short:
                    out.append((s1, short))
                else:
                    out += self.cond_split(c[3], s1)
            return out
        if c[0] == 'un' and c[1] == '!':
            return [(s1, not p) for s1, p in self.cond_split(c[2], s)]
        for s1, v in self.values(c, s):
            atom, pol = truth(v)
            if atom[0] == 'num':
                out.append((s1, (atom[1] != 0) == pol))
                continue
            t = s1.copy()
            t.conds.append((atom, pol))
            f = s1
            f.conds.append((atom, not pol))
            out += [(t, True), (f, False)]
        self._count(len(out))
        return out

    def stmt(self, st, s):
        k = st[0]
        if k == 'expr':
            return [s2 for s2, _ in self.values(st[1], s)]
        if k == 'decl':
            states = [s]
            for name, init, array in st[1]:
                self.locals.add(name)
                if array:
                    self.arrays.add(name)
                nxt = []
                for s1 in states:
                    if init is None:
                        s1.env[name] = ('uninit',)
                        for key in [x for x in s1.env if x.startswith(name + '.') or x.startswith(name + '[')]:
                            del s1.env[key]
                        nxt.append(s1)
                    elif init[0] == 'aggregate':
                        s1.env[name] = ('aggregate', init[1])
                        nxt.append(s1)
                    elif init[0] == 'ctor':
                        s1.flush()
                        args = tuple(self.value(a, s1) for a in init[1])
                        s1.effects.append(('ctor', name, args))
                        s1.env[name] = ('constructed', args)
                        nxt.append(s1)
                    else:
                        for s2, v in self.values(init, s1):
                            s2.env[name] = v
                            nxt.append(s2)
                states = nxt
            return states
        if k == 'block':
            return self.run(st[1], [s])
        if k == 'if':
            out = []
            for s1, p in self.cond_split(st[1], s):
                body = st[2] if p else st[3]
                out += self.stmt(body, s1) if body is not None else [s1]
            return out
        if k == 'return':
            out = []
            if st[1] is None:
                s.done = True
                return [s]
            for s1, v in self.values(st[1], s):
                s1.ret = v
                s1.done = True
                out.append(s1)
            return out
        if k in ('break', 'continue'):
            s.flow = k
            return [s]
        if k == 'switch':
            return self.switch(st, s)
        if k in ('case', 'default'):
            return [s]
        if k in ('while', 'do', 'for'):
            return self.loop(st, s)
        raise Unsupported(f'statement {k}')

    def switch(self, st, s):
        items = st[2]
        out = []
        labels = [canon(self.value(x[1], s)) if x[0] == 'case' else 'default' for x in items if x[0] in ('case', 'default')]
        for s1, v in self.values(st[1], s):
            starts = [n for n, x in enumerate(items) if x[0] in ('case', 'default')]
            has_default = any(x[0] == 'default' for x in items)
            for n in starts:
                lab = items[n]
                t = s1.copy()
                if lab[0] == 'case':
                    t.conds.append((canon(('bin', '==', v, self.value(lab[1], s1))), True))
                else:
                    for L in labels:
                        if L != 'default':
                            t.conds.append((canon(('bin', '==', v, L)), False))
                res = self.run(items[n + 1:], [t])
                for r in res:
                    if r.flow == 'break':
                        r.flow = None
                    out.append(r)
            if not has_default:
                f = s1.copy()
                for L in labels:
                    f.conds.append((canon(('bin', '==', v, L)), False))
                out.append(f)
        # a case reached by falling into it adds its condition only on the direct path: the same text
        # in two orders gives the same paths either way
        return out

    def assigned(self, st, acc):
        """Locals and memory places a statement may write (for the havoc after a loop)."""
        if isinstance(st, tuple):
            if st and st[0] == 'asg' or st and st[0] in ('pre', 'post'):
                tgt = st[2]
                root = tgt
                while root[0] in ('mem', 'idx', 'cast') and not (root[0] == 'mem' and root[3]):
                    root = root[1] if root[0] != 'cast' else root[2]
                if root[0] == 'id':
                    acc.add(root[1])
            if st and st[0] == 'decl':
                for name, _, _ in st[1]:
                    acc.add(name)
            for x in st:
                if isinstance(x, (tuple, list)):
                    self.assigned(x, acc)
        elif isinstance(st, list):
            for x in st:
                self.assigned(x, acc)
        return acc

    def loop(self, st, s):
        k = st[0]
        if k == 'for':
            init, c, step, body = st[1], st[2], st[3], st[4]
            states = self.stmt(init, s) if init is not None else [s]
            unrolled = self._unroll(init, c, step, body, states)
            if unrolled is not None:
                return unrolled
        elif k == 'while':
            c, step, body, states = st[1], None, st[2], [s]
        else:
            c, step, body, states = st[2], None, st[1], [s]
        written = self.assigned(body, set()) | (self.assigned(('expr', step), set()) if step else set())
        out = []
        for s0 in states:
            self.loop_id += 1
            lid = self.loop_id
            # the body runs from a state where everything the loop writes is unknown
            entry = s0.copy()
            for n in written:
                if n in self.locals:
                    entry.env[n] = ('loopvar', n)
            entry.flush()
            mark = len(entry.effects)
            entry_conds = len(entry.conds)
            sigs = set()
            first = [entry] if k == 'do' else [x for x, p in self.cond_split(c, entry) if p]
            for b in first:
                for r in self.run([body], [b]):
                    if r.flow == 'continue':
                        r.flow = None
                    if step is not None and not r.done and not r.flow:
                        r = [x for x, _ in self.values(step, r)][0]
                    if not r.done and not r.flow and k == 'do':
                        for x, p in self.cond_split(c, r):
                            x.flush()
                            sigs.add((tuple(sorted(set(x.conds[entry_conds:]), key=repr)), tuple(x.effects[mark:]),
                                      'exit' if not p else 'again', x.ret))
                        continue
                    r.flush()
                    sigs.add((tuple(sorted(set(r.conds[entry_conds:]), key=repr)), tuple(r.effects[mark:]),
                              'break' if r.flow == 'break' else ('return' if r.done else 'again'), r.ret))
            after = s0.copy()
            after.flush()
            after.effects.append(('loop', 'do' if k == 'do' else 'while', canon(c) if c else None,
                                  frozenset(sigs)))
            bump(after)
            for n in written:
                if n in self.locals:
                    after.env[n] = ('after', n, lid)
            # paths that return inside the loop
            for sig in sigs:
                if sig[2] == 'return':
                    r = after.copy()
                    r.ret = ('loop-return', sig[3])
                    r.done = True
                    out.append(r)
            out.append(after)
        return out

    def _unroll(self, init, c, step, body, states):
        """A for loop from 0 to a constant <= 8 whose counter the body does not write: run each pass."""
        if step is None or c[0] != 'bin' or c[1] not in ('<', '!=') or c[2][0] != 'id' \
                or c[3][0] != 'num' or not 0 < c[3][1] <= 8:
            return None
        var = c[2][1]
        if var not in self.locals or step[0] not in ('pre', 'post') or step[1] != '++' or step[2] != ('id', var):
            return None
        if var in self.assigned(body, set()):
            return None
        out = []
        for s in states:
            if s.env.get(var) != ('num', 0):
                return None
            cur = [s]
            for n in range(c[3][1]):
                nxt = []
                for x in cur:
                    if x.done or x.flow:
                        nxt.append(x)
                        continue
                    x.env[var] = ('num', n)
                    for r in self.run([body], [x]):
                        if r.flow == 'continue':
                            r.flow = None
                        nxt.append(r)
                cur = nxt
            for x in cur:
                if x.flow == 'break':
                    x.flow = None
                x.env[var] = ('num', c[3][1])
                out.append(x)
        return out


def merge(states):
    """States that end the same and whose conditions differ only in the polarity of one atom
    become one without that atom (c and !c resolve away), until nothing more merges: an `if`
    that changed nothing leaves no trace, so paths do not multiply by such ifs, and two
    spellings that differ only in where an if stands give the same result."""
    if len(states) < 2:
        return states
    groups = {}
    for s in states:
        k = (frozenset(s.env.items()), frozenset(s.stores.items()), tuple(s.effects), s.ret, s.done, s.flow,
             frozenset(s.version.items()))
        groups.setdefault(k, []).append(s)
    out = []
    for g in groups.values():
        if len(g) == 1:
            out += g
            continue
        conds = {frozenset(x.conds): x for x in g}
        changed = True
        while changed and len(conds) > 1:
            changed = False
            keys = list(conds)
            for i, c1 in enumerate(keys):
                for c2 in keys[i + 1:]:
                    d = c1 ^ c2
                    if len(d) == 2:
                        (a1, p1), (a2, p2) = sorted(d, key=repr)
                        if a1 == a2 and p1 != p2:
                            st = conds.pop(c1)
                            conds.pop(c2)
                            nc = c1 & c2
                            st.conds = sorted(nc, key=repr)
                            conds[frozenset(nc)] = st
                            changed = True
                            break
                    if c1 <= c2 and c1 != c2:       # c2 is implied by c1's wider condition: absorbed
                        conds.pop(c2)
                        changed = True
                        break
                if changed:
                    break
        out += list(conds.values())
    return out


class Fork(Exception):
    def __init__(self, vs):
        super().__init__('fork')
        self.vs = vs


@functools.lru_cache(maxsize=256)
def _summary(body, types):
    try:
        return summary_uncached(body, types), None
    except (Unsupported, TooMany, RecursionError, IndexError, Fork) as e:
        return None, e


def summary(body, types=()):
    """The set of path signatures of a body (see the module text); cached."""
    sig, e = _summary(body, tuple(sorted(types)))
    if e is not None:
        raise e
    return sig


def summary_uncached(body, types=()):
    toks = tokenize(body)
    stmts = parse_block(toks, set(types))
    r = Runner(())
    r.arrays = set()
    try:
        states = r.run(stmts, [State()])
    except Fork:
        raise Unsupported('a forking expression inside a place')
    sigs = set()
    for s in states:
        if s.flow:
            raise Unsupported('break outside a loop')
        sigs.add(s.signature())
    return frozenset(sigs)


def outcomes(sigs):
    """outcome (effects, return value) -> [frozenset of (atom, polarity)] of the paths that reach it."""
    out = {}
    for conds, effects, ret in sigs:
        out.setdefault((effects, ret), []).append(frozenset(conds))
    return out


def same_logic(oa, ob, samples=4096):
    """Whether every assignment of the condition atoms reaches the same outcomes in both: the
    conditions compared as formulas, so the order and the spelling of the tests do not matter."""
    import itertools, random
    atoms = sorted({a for o in (oa, ob) for cs in o.values() for c in cs for a, _ in c}, key=repr)
    if not atoms:
        return set(oa) == set(ob)
    index = {a: n for n, a in enumerate(atoms)}
    def compile_(o):
        return [(key, [[(index[a], p) for a, p in c] for c in cs]) for key, cs in o.items()]
    ca, cb = compile_(oa), compile_(ob)
    def reach(c, bits):
        return frozenset(key for key, cs in c if any(all(bits[i] == p for i, p in conj) for conj in cs))
    if len(atoms) <= 12:
        space = itertools.product((False, True), repeat=len(atoms))
    else:
        rng = random.Random(len(atoms))
        space = ([rng.random() < 0.5 for _ in atoms] for _ in range(samples))
    for bits in space:
        if reach(ca, bits) != reach(cb, bits):
            return False
    return True


def equivalent(a, b, types=()):
    """(True | False | None, why)."""
    try:
        sa = summary(a, types)
    except (Unsupported, TooMany, RecursionError, IndexError, Fork) as e:
        return None, f'start not read: {type(e).__name__} {e}'
    try:
        sb = summary(b, types)
    except (Unsupported, TooMany, RecursionError, IndexError, Fork) as e:
        return None, f'candidate not read: {type(e).__name__} {e}'
    if sa == sb:
        return True, ''
    oa, ob = outcomes(sa), outcomes(sb)
    if set(oa) == set(ob) and same_logic(oa, ob):
        return True, ''
    if set(oa) == set(ob):
        return False, 'a path is taken under other conditions'
    return False, describe(sa - sb, sb - sa)


def describe(only_a, only_b):
    """A short reason for a difference in the paths."""
    def effects(sig):
        return {e for e in sig[1]}
    if only_a and only_b:
        a = sorted(only_a, key=repr)[0]
        b = min(only_b, key=lambda x: (len(set(x[0]) ^ set(a[0])), len(set(x[1]) ^ set(a[1])) + (x[2] != a[2])))
        if a[2] != b[2]:
            return f'a path returns another value: {show(a[2])} -> {show(b[2])}'
        ea, eb = set(a[1]), set(b[1])
        lost = [e for e in a[1] if e not in eb]
        new = [e for e in b[1] if e not in ea]
        if lost and not new:
            return 'a path loses ' + show(lost[0])
        if new and not lost:
            return 'a path gains ' + show(new[0])
        if lost:
            return f'a path changes {show(lost[0])} to {show(new[0])}'
        if a[1] != b[1]:
            return 'a path changes the order of its effects'
        return 'a path is taken under other conditions'
    if only_a:
        return f'{len(only_a)} path(s) of the start are gone'
    return f'{len(only_b)} new path(s)'


def show(v, depth=0):
    if not isinstance(v, tuple) or depth > 6:
        return str(v)
    k = v[0]
    if k == 'num':
        return str(v[1])
    if k == 'flt':
        return f'{v[1]}f'
    if k == 'id':
        return v[1]
    if k == 'read':
        return show(v[1], depth + 1)
    if k == 'bin':
        return f'({show(v[2], depth + 1)} {v[1]} {show(v[3], depth + 1)})'
    if k == 'store':
        return f'the store {show(v[1], depth + 1)} = {show(v[2], depth + 1)}'
    if k == 'call':
        return f'the call {show(v[1], depth + 1)}({", ".join(show(a, depth + 1) for a in v[2])})'
    if k in ('fn',):
        return v[1]
    if k == 'method':
        return f'{show(v[1], depth + 1)}.{v[2]}'
    if k == 'mem':
        return f'{show(v[1], depth + 1)}{"->" if v[3] else "."}{v[2]}'
    if k == 'idx':
        return f'{show(v[1], depth + 1)}[{show(v[2], depth + 1)}]'
    if k == 'result':
        return f'{show(v[1], depth + 1)}(..)'
    if k == 'local?':
        return v[1]
    return k
