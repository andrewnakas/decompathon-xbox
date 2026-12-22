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
loop writes is unknown after it. A loop the text shows to run once (a flag its
body sets, `do { } while (0)`) is its body.

`volatile` changes how a value is fetched, not which: a volatile local is a
local, and `*(T volatile *)&place` is the place when T is its type (the bits of
the place when both are 4-byte scalars of other types). A local whose address a
call takes is written by that call, and what it held is one of the call's effects.

Library fills read as what they do: memset(p, 0, size) and memcpy(d, s, size)
whose extent the text tells (sizeof the place, or N * sizeof(p[0])), a counted
`for` that zeroes or copies elements, and a run of stores a[0] = 0 ... a[N-1] = 0
are one form, so a zeroing loop, its memset, a per-row memset loop and the
memset of the whole 2-D array compare equal. With Facts (the declared arrays and
types of the unit) a whole-array sizeof is resolved, and in a condition
`x & 0x80000000` on a signed 32-bit x is read as `x < 0`.

equivalent(a, b) -> (True | False | None, why): None when either body uses
something the reader does not handle (goto, labels, inline asm, ...).
"""
import collections, functools, hashlib, itertools, random, re, time
from . import static_order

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


class OutOfTime(Exception):
    """The caller's time limit passed. Unlike TooMany it says nothing about the body, so it is not cached."""


# Values share their parts: `x += x;` thirty times is thirty nodes and, written out, 2^30. Whatever walks
# or prints a value as a tree must therefore be bounded (0x28C60: a repr of its paths, wanted only to word
# a refusal, took 30 MB a second).
MAX_NODES = 400_000        # distinct parts one check may look at (~200 bytes each)
SMALL = 12                 # a value of fewer nodes is walked again rather than kept
MAX_TREE = 100_000         # nodes of one value written out: hashing and comparing it costs this much


class Order:
    """A total order on value trees (key), linear in their distinct parts, and the bounds of one check."""

    def __init__(self, until=None):
        self.until = until         # time.monotonic() after which OutOfTime is raised
        self.steps = 0
        self.keys = {}             # id -> (value, key, nodes written out); holding the value keeps its id its own
        self.values = {}           # key -> the one object that stands for the value (same)
        self.canonical = set()     # ids of the values among them that canon gave

    def tick(self):
        if self.until is not None and time.monotonic() > self.until:
            raise OutOfTime('time limit')
        if len(self.keys) > MAX_NODES:
            raise TooMany(f'more than {MAX_NODES} parts')

    def node(self, v):
        known = self.keys.get(id(v))
        if known is not None:
            return known
        if not isinstance(v, (tuple, frozenset)):
            return v, repr(v).encode('utf-8', 'replace'), 1
        known = self.measure(v)
        if known[2] >= SMALL:
            self.keys[id(v)] = known
        return known

    def measure(self, v):
        self.steps += 1
        if self.steps % 4096 == 0:
            self.tick()
        parts = [self.node(x) for x in v]
        keys = [k for _, k, _ in parts]
        h = hashlib.blake2b(b't' if isinstance(v, tuple) else b's', digest_size=12)
        for k in keys if isinstance(v, tuple) else sorted(keys):
            h.update(b'%d:' % len(k) + k)
        size = 1 + sum(n for _, _, n in parts)
        if size > MAX_TREE and isinstance(v, tuple) and v[:1] != ('loop',):
            raise TooMany(f'a value of more than {MAX_TREE} nodes')
        return v, h.digest(), size

    def key(self, v):
        return self.node(v)[1]

    def same(self, v):
        """The one object kept for every value equal to v: a body reads the same few thousand values
        hundreds of thousands of times."""
        known = self.keys.get(id(v))
        if known is None:
            known = self.measure(v)
            if known[2] < SMALL:
                return v
            first = self.values.get(known[1])
            if first is not None:
                return first
            self.keys[id(v)] = known
        return self.values.setdefault(known[1], v)


_order = Order()


def order_key(v):
    return _order.key(v)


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
        while j < len(self.t) and self.t[j] in ('*', '&', 'const', 'volatile'):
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
                if a[0] == 'id' and len(args) == 1 and re.fullmatch(r'address_[0-9a-fA-F]{8}', a[1]):
                    a = ('un', '&', args[0])                        # the workbench's own helper (mutators.HELPERS)
                    continue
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
    while stars < len(toks) and toks[stars] in ('*', '&', 'const', 'volatile'):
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
                len([w for w in typ if w not in TYPE_WORDS and w != '::']) - typ.count('::') == 1 and
                (typ[-1] in known_types or re.match(r'[A-Z_]', [w for w in typ if w not in TYPE_WORDS][0]) or
                 any(w in TYPE_WORDS for w in typ))):
            if j < len(toks) and toks[j] == '(' and not any(w in TYPE_WORDS for w in typ):
                return k + len(words) - 1     # T name(args): a constructor call of a local
            return k + len(words) - 1
    return None


def parse_block(toks, types):
    """[statement] from tokens. Statements: ('expr', e) ('decl', [(name, init or None, is_array)], types)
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
    if x == '__declspec':                      # __declspec(align(16)) T name;
        k = _match(toks, k + 1, '(', ')') + 1
    st = toks[k:e]
    d = _declaration(st, 0, types)
    if d is not None:
        return ('decl', *_declarators(st, d, types)), e + 1
    return ('expr', parse_expr(st, types)), e + 1


def _declarators(st, k, types):
    """([(name, init, array)], (type of each)) of the declarators after the type tokens st[:k]."""
    kinds = []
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
        words = [t for t in st[:k] if t not in ('static', 'register')]
        while p and p[0] in ('*', '&', 'const', 'volatile'):
            words.append(p[0])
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
        kinds.append(plain_type(' '.join(words)) + (' []' if array else ''))
    return out, tuple(kinds)


def plain_type(t):
    """A type's text without const, volatile and struct words, one space between tokens."""
    return ' '.join(w for w in re.findall(r'\w+|::|\S', t) if w not in ('const', 'volatile', 'struct', 'class', 'enum',
                                                                       'union'))


# the scalar types of 4 bytes by what their bits mean; every pointer is its own kind, 4 bytes too
FOUR_BYTES = {'int': 'int', 'long': 'int', 'signed int': 'int', 'signed long': 'int', 'signed': 'int', 'long int': 'int',
              'unsigned int': 'unsigned', 'unsigned long': 'unsigned', 'unsigned': 'unsigned',
              'unsigned long int': 'unsigned', 'float': 'float'}


RANGES = {'bool': (0, 1), 'char': (-128, 127), 'signed char': (-128, 127), 'unsigned char': (0, 255),
          'short': (-32768, 32767), 'signed short': (-32768, 32767), 'short int': (-32768, 32767),
          'unsigned short': (0, 65535), 'unsigned short int': (0, 65535)}


def _kind(t):
    """Two types with one kind hold the same value in the same bits."""
    return FOUR_BYTES.get(t, t)


def _four(t):
    return t in FOUR_BYTES or t.endswith('*')


def reinterpret(to, frm, v):
    """The value whose bits are those of v (a 4-byte frm) read as a to: there and back is v itself."""
    if v[0] == 'bits' and v[1] == frm:
        frm, v = v[2], v[3]
    return v if to == frm else ('bits', to, frm, v)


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


# ---------------------------------------------------------------- library fills and sign tests

class Facts:
    """What the equivalence check may know beyond the body, for the forms whose meaning depends on
    types: arrays (name -> (element type, dims), dims[k] None when not a literal; from array_table)
    etype(text) -> the declared type of an expression, or None, and refs(name) -> the positions of the
    parameters a function takes by reference and may write (ref_params), parameters: the function's own, with their types (a store to
    one is seen by nobody else), typed(text, {name: type}) -> etype with the locals of these types, for the
    ones a candidate adds. Compared by identity."""

    def __init__(self, arrays=None, etype=None, refs=None, parameters=None, typed=None):
        self._typed = typed
        self.parameters = {n: plain_type(t) for n, t in (parameters or {}).items()}
        self.arrays = dict(arrays or {})
        self._etype = etype
        self.refs = refs or (lambda name: ())
        self._types = {}

    def etype(self, tree):
        if self._etype is None:
            return None
        t = text_of(tree)
        if t is None:
            return None
        if t not in self._types:
            try:
                self._types[t] = self._etype(t)
            except Exception:  # noqa: BLE001
                self._types[t] = None
        r = self._types[t]
        return ' '.join(r.split()) if isinstance(r, str) else None

    def etype_with(self, tree, types):
        """etype of an expression that names locals of the given types."""
        t = text_of(tree) if self._typed else None
        if t is None:
            return None
        key = (t, tuple(sorted((n, types[n]) for n in _ids(tree, set()) if n in types)))
        if key not in self._types:
            try:
                self._types[key] = self._typed(t, dict(key[1]))
            except Exception:  # noqa: BLE001
                self._types[key] = None
        r = self._types[key]
        return ' '.join(r.split()) if isinstance(r, str) else None

    def entry(self, tree):
        """(element type, dims) of an array expression, or None."""
        if tree[0] == 'id':
            return self.arrays.get(tree[1])
        if tree[0] == 'mem':
            return self.arrays.get(tree[2])
        if tree[0] == 'idx':
            e = self.entry(tree[1])
            if e and len(e[1]) > 1:
                return e[0], e[1][1:]
        return None

    def dims(self, tree):
        e = self.entry(tree)
        return e[1] if e else None

    def element(self, tree):
        """The type of tree[0]: an array's element type, or the pointed-to type."""
        e = self.entry(tree)
        if e:
            return e[0] if len(e[1]) == 1 else None
        t = self.etype(tree)
        return t[:-1].rstrip() if t and t.endswith('*') else None

    def signed32(self, tree):
        return self.etype(tree) in SIGNED32


SIGNED32 = ('int', 'long', 'signed int', 'signed long', 'signed', 'INT', 'LONG', 'BOOL', 's32', 'int32_t')
SCALAR_WORDS = {'int', 'long', 'short', 'char', 'unsigned', 'signed', 'float', 'double', 'bool', '__int64'}
ARRAY_DECL = re.compile(r'(?<![\w>.])(?P<type>(?:(?:const|unsigned|signed|struct|class)\s+)*[A-Za-z_]\w*(?:\s+(?:long|int|short|char))*'
                        r'(?:\s*\*+)?)\s*(?P<ptr>\**)\s*\b(?P<name>[A-Za-z_]\w*)\s*(?P<dims>(?:\[[^\[\]\n]*\]\s*)*)(?=;|=)')
NOT_TYPE = {'return', 'else', 'goto', 'case', 'delete', 'new', 'throw', 'sizeof', 'typedef', 'using', 'operator'}


def array_table(text):
    """name -> (element type, dims) of the arrays the text declares (members, locals, globals), each
    dim an int or None when it is not a literal; a name declared twice in different ways is left out."""
    seen = {}
    text = strip_comments(text)
    for m in ARRAY_DECL.finditer(text):
        typ = ' '.join(m.group('type').split())
        if typ.split()[0] in NOT_TYPE or m.group('name') in NOT_TYPE or typ in NOT_TYPE:
            continue
        dims = tuple(_dim(d) for d in re.findall(r'\[([^\[\]]*)\]', m.group('dims')))
        stars = m.group('ptr')
        elem = typ + (' ' + stars if stars else '')
        seen.setdefault(m.group('name'), set()).add((' '.join(elem.replace('*', ' * ').split()).replace(' *', '*')
                                                     .replace('*', ' *').strip(), dims))
    out = {}
    for name, forms in seen.items():
        if len(forms) == 1:
            elem, dims = next(iter(forms))
            if dims:
                out[name] = (elem, dims)
    return out


def ref_params(text, name):
    """The positions of the parameters the text declares for a function of this name as `T &` (not const:
    the callee may write what it is given), over every declaration of the name."""
    out = set()
    for m in re.finditer(r'[\w\*&>]\s+(?:__\w+\s+)?(?:\w+::)*[\*&]*%s\s*\(([^();{}]*)\)\s*(?:const\s*)?[;{:=]' % re.escape(name), text):
        for n, part in enumerate(m.group(1).split(',')):
            if re.match(r'(?!.*\bconst\b)[\w\s:\*]+&\s*\w*\s*(?:=.*)?$', part.strip()):
                out.add(n)
    return frozenset(out)


def _dim(text):
    t = text.strip()
    if re.fullmatch(r'0[xX][0-9a-fA-F]+|\d+', t):
        return int(t, 0) if not (len(t) > 1 and t[0] == '0' and t.isdigit()) else int(t, 8)
    return None


def text_of(e):
    """Source text of a simple expression tree (names, members, elements, numbers, & and *), or None."""
    k = e[0]
    if k == 'id':
        return e[1]
    if k == 'num':
        return str(e[1])
    if k == 'mem':
        b = text_of(e[1])
        return None if b is None else f'{b}{"->" if e[3] else "."}{e[2]}'
    if k == 'idx':
        b, i = text_of(e[1]), text_of(e[2])
        return None if b is None or i is None else f'{b}[{i}]'
    if k == 'un' and e[1] in ('&', '*', '-', '~'):
        a = text_of(e[2])
        return None if a is None else f'{e[1]}({a})'
    if k == 'bin' and e[1] in BINARY:
        a, b = text_of(e[2]), text_of(e[3])
        if a is None or b is None:
            return None
        a, b = (f'({x})' if y[0] == 'bin' else x for x, y in ((a, e[2]), (b, e[3])))
        return f'{a} {e[1]} {b}'
    return None


def _simple(e):
    """A place without calls, assignments or steps."""
    k = e[0]
    if k in ('id', 'num'):
        return True
    if k == 'mem':
        return _simple(e[1])
    if k == 'idx':
        return _simple(e[1]) and _simple(e[2])
    if k == 'un' and e[1] in ('&', '*', '-', '~'):
        return _simple(e[2])
    if k == 'bin' and e[1] in BINARY and e[1] not in ('&&', '||'):
        return _simple(e[2]) and _simple(e[3])
    return False


def _ids(e, acc):
    """Every name a statement or expression tree mentions, into acc."""
    if isinstance(e, tuple):
        if len(e) == 2 and e[0] == 'id' and isinstance(e[1], str):
            acc.add(e[1])
            return acc
        for x in e:
            if isinstance(x, (tuple, list)):
                _ids(x, acc)
    elif isinstance(e, list):
        for x in e:
            _ids(x, acc)
    return acc


def _declared(st, acc):
    """(name, whether it is an array) of every declaration in a statement tree, into acc."""
    if isinstance(st, tuple) and st[:1] == ('decl',):
        acc += [(n, array) for n, _, array in st[1]]
    elif isinstance(st, (tuple, list)):
        for x in st:
            _declared(x, acc)
    return acc


def _mentions(e, name):
    if not isinstance(e, tuple):
        return False
    if e[:1] == ('id',) and e[1] == name:
        return True
    return any(_mentions(x, name) for x in e if isinstance(x, tuple))


ZERO = (('num', 0), ('flt', 0.0, 'f'), ('flt', 0.0, 'd'))


def _sizeof_tree(e):
    if e[0] != 'sizeof':
        return None
    toks = tokenize(e[1])
    while len(toks) > 2 and toks[0] == '(' and _match(toks, 0, '(', ')') == len(toks) - 1:
        toks = toks[1:-1]
    try:
        return parse_expr(toks)
    except (Unsupported, IndexError, RecursionError):
        return None


def _same_size(t, obj):
    """Whether sizeof(t) is sizeof(obj) by their text: the same place, or elements of the same array."""
    if t == obj:
        return True
    return t[0] == 'idx' and obj[0] == 'idx' and t[1] == obj[1]


SIZES = {'char': 1, 'unsigned char': 1, 'signed char': 1, 'bool': 1, 'BYTE': 1, 'short': 2, 'unsigned short': 2,
         'WORD': 2, 'int': 4, 'unsigned int': 4, 'unsigned': 4, 'long': 4, 'unsigned long': 4, 'float': 4, 'DWORD': 4,
         'double': 8, '__int64': 8, 'unsigned __int64': 8}


def _bytes(obj, facts):
    """Bytes of an array of scalars whose dims the text gives, or None."""
    e = facts.entry(obj) if facts else None
    if not e or None in e[1]:
        return None
    unit = 4 if e[0].endswith('*') else SIZES.get(e[0])
    if unit is None:
        return None
    for d in e[1]:
        unit *= d
    return unit


def _count(size, obj, facts=None):
    """'whole' when size is sizeof(obj) (or its bytes, for an array of scalars of known dims), N when it
    is N * sizeof(obj[i]) (or sizeof(obj[i])), else None."""
    if size[0] == 'num':
        return 'whole' if size[1] and size[1] == _bytes(obj, facts) else None
    t = _sizeof_tree(size)
    if t is not None:
        if _same_size(t, obj):
            return 'whole'
        if t[0] == 'idx' and t[1] == obj:
            return 1
        return None
    if size[0] == 'bin' and size[1] == '*':
        for n, s in ((size[2], size[3]), (size[3], size[2])):
            t = _sizeof_tree(s) if s[0] == 'sizeof' else None
            if n[0] == 'num' and t is not None and t[0] == 'idx' and t[1] == obj:
                return n[1]
    return None


def _zero_n(p, n):
    if n == 1:
        return [('expr', ('asg', '=', ('idx', p, ('num', 0)), ('num', 0)))]
    return [('expr', ('asg', '=', p, ('id', f'__zero{n}')))]


def _copy_n(d, s, n):
    if n == 1:
        return [('expr', ('asg', '=', ('idx', d, ('num', 0)), ('idx', s, ('num', 0))))]
    return [('expr', ('asg', '=', d, ('idx', s, ('id', f'__all{n}'))))]


def _whole_zero(obj, facts):
    dims = facts.dims(obj) if facts else None
    if dims is None:
        return [('expr', ('asg', '=', obj, ('num', 0)))]
    if dims[0] is None:
        return None
    return _zero_n(obj, dims[0])


def _fill(e, facts):
    """Canonical statements for memset(p, 0, size) / memcpy(d, s, size) whose extent the text tells, else None."""
    if e[0] != 'call' or e[1][0] != 'id' or e[1][1] not in ('memset', 'memcpy') or len(e[2]) != 3:
        return None
    a, b, size = e[2]
    if e[1][1] == 'memset':
        if b not in ZERO[:1] or not _simple(a):
            return None
        addressed = a[0] == 'un' and a[1] == '&'
        obj = a[2] if addressed else a
        n = _count(size, obj, facts)
        if n == 'whole':
            if not addressed and (facts is None or facts.dims(obj) is None):
                return None             # a pointer: sizeof is the pointer's
            return _whole_zero(obj, facts)
        if isinstance(n, int) and n > 0:
            return _zero_n(obj, n)
        return None
    if not (_simple(a) and _simple(b)) or facts is None:
        return None
    ad, bd = a[0] == 'un' and a[1] == '&', b[0] == 'un' and b[1] == '&'
    if ad != bd:
        return None
    d, s = (a[2], b[2]) if ad else (a, b)
    n = _count(size, d, facts)
    if n is None:
        n = _count(size, s, facts)
    if n == 'whole':
        dd, sd = facts.dims(d), facts.dims(s)
        if dd is None and sd is None:
            if not ad:
                return None
            td, ts = facts.etype(d), facts.etype(s)
            if td is None or td != ts:
                return None
            return [('expr', ('asg', '=', d, s))]
        if dd is None or dd[0] is None or (sd is not None and sd != dd) or facts.element(d) != facts.element(s) \
                or facts.element(d) is None and len(dd) == 1:
            return None
        if len(dd) > 1 and (sd is None or facts.entry(d)[0] != facts.entry(s)[0]):
            return None
        return _copy_n(d, s, dd[0])
    if isinstance(n, int) and n > 0:
        if facts.element(d) is None or facts.element(d) != facts.element(s):
            return None
        return _copy_n(d, s, n)
    return None


def _counted(st):
    """(counter, N, body statement, counter declared by the loop) of `for (i = 0; i < N; i++) one statement`."""
    if st[0] != 'for':
        return None
    init, c, step, body = st[1:]
    if init is None or step is None:
        return None
    if init[0] == 'decl' and len(init[1]) == 1 and init[1][0][1] == ('num', 0) and not init[1][0][2]:
        var, own = init[1][0][0], True
    elif init[0] == 'expr' and init[1][0] == 'asg' and init[1][1] == '=' and init[1][2][0] == 'id' and init[1][3] == ('num', 0):
        var, own = init[1][2][1], False
    else:
        return None
    if c[0] != 'bin' or c[1] not in ('<', '!=') or c[2] != ('id', var) or c[3][0] != 'num' or c[3][1] < 1:
        return None
    if step not in (('post', '++', ('id', var)), ('pre', '++', ('id', var))):
        return None
    while body[0] == 'block' and len(body[1]) == 1:
        body = body[1][0]
    if body[0] == 'block':
        return None
    return var, c[3][1], body, own


def _element_store(st, var):
    """(array, value) of `array[var] = value;` where neither reads var, else None."""
    if st[0] != 'expr' or st[1][0] != 'asg' or st[1][1] != '=' or st[1][2][0] != 'idx' or st[1][2][2] != ('id', var):
        return None
    p, v = st[1][2][1], st[1][3]
    if not _simple(p) or _mentions(p, var):
        return None
    return p, v


def _loop_fill(st, facts):
    c = _counted(st)
    if c is None:
        return None
    var, n, body, own = c
    es = _element_store(body, var)
    if es is None:
        return None
    p, v = es
    if v in ZERO:
        out = _zero_n(p, n)
    elif v[0] == 'id' and v[1].startswith('__zero'):
        dims = facts.dims(('idx', p, ('num', 0))) if facts else None
        if not dims or dims[0] != int(v[1][6:]):
            return None                 # each element zeroed only in part
        out = _zero_n(p, n)
    elif v[0] == 'idx' and v[2] == ('id', var) and _simple(v[1]) and not _mentions(v[1], var):
        out = _copy_n(p, v[1], n)
    else:
        return None
    if not own:
        out = out + [('expr', ('asg', '=', ('id', var), ('num', n)))]
    return out


def _runs(stmts):
    """Statements a[0] = 0; ... a[N-1] = 0; (any order, N >= 2) as one fill, and the same for element copies."""
    out, k = [], 0
    while k < len(stmts):
        best = None
        first = _indexed(stmts[k])
        if first is not None:
            seen, j = {}, k
            while j < len(stmts):
                x = _indexed(stmts[j])
                if x is None or x[0] != first[0] or x[2] != first[2] or x[1] in seen:
                    break
                seen[x[1]] = j
                j += 1
                if len(seen) >= 2 and set(seen) == set(range(len(seen))):
                    best = (j, len(seen))
        if best:
            j, n = best
            p, kind = first[0], first[2]
            out += _zero_n(p, n) if kind == 'zero' else _copy_n(p, kind[1], n)
            k = j
        else:
            out.append(stmts[k])
            k += 1
    return out


def _indexed(st):
    if st[0] != 'expr' or st[1][0] != 'asg' or st[1][1] != '=' or st[1][2][0] != 'idx' or st[1][2][2][0] != 'num':
        return None
    p, i, v = st[1][2][1], st[1][2][2][1], st[1][3]
    if not _simple(p):
        return None
    if v in ZERO:
        return p, i, 'zero'
    if v[0] == 'idx' and v[2] == ('num', i) and _simple(v[1]):
        return p, i, ('copy', v[1])
    return None


MASK31 = ('num', 0x80000000)


def _sign_tests(c, facts):
    """A condition with `x & 0x80000000` on a signed 32-bit x read as `x < 0` (they test the same bit)."""
    if not isinstance(c, tuple) or not c:
        return c
    k = c[0]
    if k == 'bin' and c[1] == '&':
        for x, m in ((c[2], c[3]), (c[3], c[2])):
            if m == MASK31 and _simple(x) and facts is not None and facts.signed32(x):
                return ('bin', '<', x, ('num', 0))
        return c
    if k == 'un' and c[1] == '!':
        inner = _sign_tests(c[2], facts)
        if inner != c[2] and inner[0] == 'bin' and inner[1] == '<':
            return ('bin', '>=', inner[2], inner[3])         # !(x & 0x80000000) is x >= 0
        return ('un', '!', inner)
    if k == 'bin' and c[1] in ('&&', '||'):
        return ('bin', c[1], _sign_tests(c[2], facts), _sign_tests(c[3], facts))
    if k == 'bin' and c[1] in ('==', '!=') and c[3] in ZERO[:1]:
        return ('bin', c[1], _sign_tests(c[2], facts), c[3])
    return c


def _conds_in(e, facts):
    """e with the conditions of its ?: and the operands of its && || ! read by _sign_tests."""
    if not isinstance(e, tuple) or not e:
        return e
    if e[0] == 'cond':
        return ('cond', _sign_tests(_conds_in(e[1], facts), facts), _conds_in(e[2], facts), _conds_in(e[3], facts))
    if e[0] == 'bin' and e[1] in ('&&', '||') or e[0] == 'un' and e[1] == '!':
        e = _sign_tests(e, facts)
    return tuple(_conds_in(x, facts) if isinstance(x, tuple) else x for x in e)


def _value_reads(e, ids, fields):
    """Whether e reads memory, with the names (ids) and members (fields) its value depends on."""
    k = e[0]
    if k == 'id':
        ids.add(e[1])
        return False
    if k == 'mem':
        fields.add(e[2])
        _value_reads(e[1], ids, fields)
        return True
    if k == 'un' and e[1] == '&':
        return _address_reads(e[2], ids, fields)
    parts = [_value_reads(x, ids, fields) for x in e[1:] if isinstance(x, tuple)]
    return any(parts) or k == 'idx' or k == 'un' and e[1] == '*'


def _address_reads(place, ids, fields):
    """The same for the address of a place: the pointers and indices that lead to it, not what it holds."""
    k = place[0]
    if k == 'id':
        return False
    if k == 'mem' and not place[3]:
        return _address_reads(place[1], ids, fields)
    parts = [_value_reads(x, ids, fields) for x in place[1:] if isinstance(x, tuple)]
    return any(parts)


def _may_move(tree, ids, fields, memory, facts):
    """Whether tree may write one of the names or members, or memory that is read (memory)."""
    if isinstance(tree, list):
        return any(_may_move(x, ids, fields, memory, facts) for x in tree)
    if not isinstance(tree, tuple):
        return False
    k, target = tree[:1], None
    if k == ('asg',):
        target = tree[2]
    elif k in (('post',), ('pre',)):
        target = tree[2]
    elif tree[:2] == ('un', '&') and tree[2][0] == 'id' and tree[2][1] in ids:
        return True
    elif k == ('call',) and tree[1][:1] == ('id',) and facts:
        args = [tree[2][n] for n in facts.refs(tree[1][1]) if n < len(tree[2])]
        if any(a[0] == 'id' and a[1] in ids or a[0] == 'mem' and a[2] in fields for a in args):
            return True
    if target is not None:
        while target[0] == 'cast':
            target = target[2]
        if target[0] == 'id' and target[1] in ids or target[0] == 'mem' and target[2] in fields \
                or target[0] not in ('id', 'mem') and (memory or target[0] not in ('idx', 'un')):
            return True
    return any(_may_move(x, ids, fields, memory, facts) for x in tree if isinstance(x, (tuple, list)))


def _put(tree, name, place):
    """tree with the name read as the place."""
    if isinstance(tree, list):
        return [_put(x, name, place) for x in tree]
    if not isinstance(tree, tuple):
        return tree
    return place if tree == ('id', name) else tuple(_put(x, name, place) for x in tree)


def _references(stmts, facts):
    """The statements with each local reference (`T &r = p->n;`) read as the place it names, when nothing moves
    that place up to its last use: writes through it are then writes to the place. Others stay as they are."""
    out, rest = [], list(stmts)
    while rest:
        st = rest.pop(0)
        if st[0] == 'decl' and len(st[1]) == 1 and st[2][0].rstrip().endswith('&'):
            (name, place, array), t = st[1][0], st[2][0]
            while place is not None and place[0] == 'cast' and place[1].endswith('&'):
                place = None
            own = facts.etype(place) if place is not None and facts else None
            ids, fields = set(), set()
            if place is not None and not array and _simple(place) and (place[0] in ('id', 'mem', 'idx') or place[:2] == ('un', '*')) \
                    and ('const' not in t or own and plain_type(own) == plain_type(t.rstrip()[:-1])) \
                    and name not in _ids(place, set()) and name not in [n for n, _ in _declared(rest, [])] \
                    and not {n for n, _ in _declared(rest, [])} & _ids(place, set()):
                memory = _address_reads(place, ids, fields)
                last = max((n for n, x in enumerate(rest) if name in _ids(x, set())), default=-1) + 1
                used = _put(rest[:last], name, place)
                if not _may_move(used, ids, fields, memory, facts):
                    rest = used + rest[last:]
                    continue
        out.append(st if st[0] == 'decl' else tuple(_references(x, facts) if isinstance(x, list) else
                                                    _references([x], facts)[0] if isinstance(x, tuple) and x[:1] in _NESTED else x
                                                    for x in st))
    return out


_NESTED = (('block',), ('if',), ('while',), ('do',), ('for',), ('switch',))


def normalise(stmts, facts=None):
    """The statements with memset/memcpy of a known extent, counted fill and copy loops and runs of
    element stores in one form, and sign-bit tests of signed values read as `< 0`."""
    out = []
    for st in stmts:
        out += _normal_stmt(st, facts)
    return _runs(out)


def _normal_stmt(st, facts):
    if st is None:
        return [('block', [])]      # an empty statement (`for (...);`)
    k = st[0]
    if k == 'block':
        return [('block', normalise(st[1], facts))]
    if k == 'if':
        then = _one(_normal_stmt(st[2], facts))
        other = _one(_normal_stmt(st[3], facts)) if st[3] is not None else None
        return [('if', _sign_tests(_conds_in(st[1], facts), facts), then, other)]
    if k == 'while':
        return [('while', _sign_tests(_conds_in(st[1], facts), facts), _one(_normal_stmt(st[2], facts)))]
    if k == 'do':
        return [('do', _one(_normal_stmt(st[1], facts)), _sign_tests(_conds_in(st[2], facts), facts))]
    if k == 'for':
        body = _one(_normal_stmt(st[4], facts))
        c = _sign_tests(_conds_in(st[2], facts), facts) if st[2] is not None else None
        st = ('for', st[1], c, st[3], body)
        f = _loop_fill(st, facts)
        return f if f is not None else [st]
    if k == 'switch':
        return [('switch', st[1], normalise(st[2], facts))]
    if k == 'expr':
        f = _fill(st[1], facts)
        if f is not None:
            return f
        e = st[1]
        if e[0] == 'post':                  # nobody reads which value it gives
            e = ('pre', *e[1:])
        return [('expr', _conds_in(e, facts))]
    if k == 'return' and st[1] is not None:
        return [('return', _conds_in(st[1], facts))]
    return [st]


def _one(stmts):
    return stmts[0] if len(stmts) == 1 else ('block', stmts)


# ---------------------------------------------------------------- symbolic execution

def canon(v):
    """A canonical form of a value tree (hashable)."""
    if not isinstance(v, tuple) or not v:
        return v
    if id(v) in _order.canonical:
        return v
    c = _order.same(_canon(v))
    if id(c) in _order.keys:              # kept, so its id stays its own
        _order.canonical.add(id(c))
    return c


def _canon(v):
    k = v[0]
    if k == 'bin' and len(v) == 4 and isinstance(v[1], str):
        op, a, b = v[1], canon(v[2]), canon(v[3])
        if op in ('>', '>='):
            op, a, b = {'>': '<', '>=': '<='}[op], b, a
        if op in COMMUTATIVE and order_key(a) > order_key(b):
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
        elif c[0] == 'bin' and c[1] in ('!=', '==') and c[2] in (('num', 0), ('flt', 0.0, 'f'), ('flt', 0.0, 'd'), ('id', 'NULL')):
            pol = pol if c[1] == '!=' else not pol
            c = c[3]
        elif c[0] == 'bin' and c[1] == '!=':
            c, pol = ('bin', '==', c[2], c[3]), not pol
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


KNOWN = {'<': lambda a, b: a < b, '<=': lambda a, b: a <= b, '==': lambda a, b: a == b, '!=': lambda a, b: a != b}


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
        for lv in sorted(self.stores, key=order_key):
            self.effects.append(('store', lv, self.stores[lv]))
        self.stores = {}

    def signature(self):
        self.flush()
        conds = tuple(sorted(set(self.conds), key=order_key))
        return (conds, tuple(self.effects), self.ret)


class Runner:
    def __init__(self, locals_, facts=None):
        self.locals = set(locals_)
        self.facts = facts
        self.types = dict(facts.parameters) if facts else {}      # local name -> its declared type (plain_type)
        self.paths = 0
        self.arrays = set()
        self.depth = 0            # loops around the statement being run: one loop's variable is not another's
        self.keep = frozenset()   # names that code after the statements run still reads (local_change)
        self.typed = {}           # order_key of a value read from memory or given by a call -> its type

    def type_of(self, e):
        """The declared type of a place, or None: a local's from this body, anything else from Facts."""
        if e[0] == 'id' and e[1] in self.locals:
            return self.types.get(e[1])
        if e[0] == 'id' and self.facts and e[1] in self.facts.arrays:
            return None
        t = self.facts.etype(e) if self.facts else None
        if t is None and self.facts and self.types:
            t = self.facts.etype_with(e, self.types)
        return plain_type(t) if t else None

    def typed_read(self, e, lv, s):
        """read(lv), with the type of the place e kept for a value nothing of this body made."""
        v = self.read(lv, s)
        t = self.type_of(e)
        if t is None or v[0] == 'uninit':
            return v
        if v[0] in ('read', 'out', 'loopvar', 'after', 'part', 'local?') and self.typed.setdefault(order_key(v), t) == t:
            return v
        return self.converted(t, v)             # stored through a place whose type did not show

    def bounds(self, v):
        """(least, greatest) of a value known to be a narrow integer, or None."""
        if v[0] == 'num':
            return v[1], v[1]
        if v[0] == 'cast' and v[1] in RANGES:
            return RANGES[v[1]]
        if v[0] == 'un' and v[1] == '!' or v[0] == 'bin' and v[1] in ('<', '<=', '==', '!=', '&&', '||'):
            return 0, 1
        if v[0] == 'bin' and v[1] == '&':
            masks = [x[1] for x in v[2:] if x[0] == 'num' and x[1] >= 0]
            if masks:
                return 0, min(masks)
        return RANGES.get(self.typed.get(order_key(v)))

    def is_float(self, v):
        if v[0] == 'flt' or v[0] == 'cast' and plain_type(v[1]) in ('float', 'double'):
            return True
        if v[0] == 'bin' and v[1] in ('+', '-', '*', '/'):
            return self.is_float(v[2]) or self.is_float(v[3])
        if v[0] == 'un' and v[1] == '-':
            return self.is_float(v[2])
        return self.typed.get(order_key(v)) in ('float', 'double')

    def converted(self, t, v):
        """v as a place of type t keeps it: a narrow integer wraps, a negative one becomes large in an unsigned
        place, a float loses its fraction in an integer. v itself when it is known to fit."""
        if t in RANGES:
            low, high = RANGES[t]
            known = self.bounds(v)
            return v if known and low <= known[0] and known[1] <= high else canon(('cast', t, v))
        if t in FOUR_BYTES and t != 'float':
            if self.is_float(v):
                return canon(('cast', t, v))
            if FOUR_BYTES[t] == 'unsigned' and v[0] != 'num':
                known = self.bounds(v)
                if known and known[0] < 0:
                    return ('cast', 'unsigned', v)
        return v

    def binary(self, op, a, b):
        if op == '&':
            a, b = self.masked(a, b), self.masked(b, a)
        return canon(('bin', op, a, b))

    def masked(self, v, mask):
        """v & mask reads the low bits alone when mask keeps no other: a wrap of v to a type that holds them all
        does not show."""
        while v[0] == 'cast' and v[1] in RANGES and v[1] != 'bool' and mask[0] == 'num' \
                and 0 <= mask[1] <= (0xff if 'char' in v[1] else 0xffff) and not self.is_float(v[2]):
            v = v[2]
        return v

    def view(self, e):
        """(place, None) when e is `*&place` or `*(T *)&place` with T the place's own type (const and
        volatile aside): e then is the place. (place, (T, type of place)) when both are scalars of 4
        bytes: e is the place's bits read as a T. Else None."""
        if e[0] != 'un' or e[1] != '*':
            return None
        x, to = e[2], None
        while x[0] == 'cast':
            to = to or x[1]                 # the outermost cast says how the bits are read
            x = x[2]
        if x[0] != 'un' or x[1] != '&':
            return None
        place = x[2]
        if to is None:
            return place, None
        to, own = plain_type(to), self.type_of(place)
        if own is None or not to.endswith('*'):
            return None
        to = to[:-1].rstrip()
        if _kind(to) == _kind(own):
            return place, None
        return (place, (_kind(to), _kind(own))) if _four(to) and _four(own) else None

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
                return ('local', base[1] + self.element(e[2], s))
            if base[0] == 'mem' and not base[3]:
                inner = self.lvalue(base, s)
                if inner[0] == 'local':
                    return ('local', inner[1] + self.element(e[2], s))
            return ('mem', ('idx', self.value(base, s), self.value(e[2], s)))
        if e[0] == 'un' and e[1] == '*':
            seen = self.view(e)
            if seen and seen[1] is None:
                return self.lvalue(seen[0], s)
            return ('mem', ('deref', self.value(e[2], s)))
        if e[0] == 'cast':
            return self.lvalue(e[2], s)
        raise Unsupported(f'lvalue {e[0]}')

    def element(self, i, s):
        v = self.value(i, s)
        return f'[{v[1]}]' if v[0] == 'num' else f'[{order_key(v).hex()}]'

    def read(self, lv, s):
        if lv[0] == 'local':
            if lv[1] in s.env:
                return s.env[lv[1]]
            root = re.match(r'[A-Za-z_]\w*', lv[1]).group(0)
            if root in s.env and s.env[root] == ('uninit',):
                return ('uninit', lv[1])
            if root in s.env and s.env[root][0] in ('loopvar', 'after', 'out'):
                return ('part', s.env[root], lv[1])      # a member of what a loop or a callee wrote
            return ('local?', lv[1])
        place = canon(lv[1])
        if place in s.stores:
            return s.stores[place]
        return _order.same(('read', place, tag(place, s)))

    def write(self, lv, v, s):
        order_key(v)               # refuses a value too big to handle before it is stored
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
            if e[1] in self.arrays and e[1] in self.locals:
                return [(s, ('addr', ('local', e[1])))]          # an array's name is its address
            if e[1] in self.locals:
                return [(s, self.typed_read(e, ('local', e[1]), s))]
            return [(s, self.typed_read(e, ('mem', ('id', e[1])), s))]      # a member or global: a pending store first
        if k == 'un' and e[1] == '*':
            seen = self.view(e)
            if seen and seen[1] is None:
                return self.values(seen[0], s)
            if seen:
                return [(s2, reinterpret(*seen[1], v)) for s2, v in self.values(seen[0], s)]
        if k in ('mem', 'idx') or k == 'un' and e[1] == '*':
            out = []
            for s2, _ in self._eval_parts(e, s):
                if k == 'mem' and e[3] is False and e[1][0] != 'id' and e[1][0] not in ('mem', 'idx') and \
                        not (e[1][0] == 'un' and e[1][1] == '*'):
                    out.append((s2, ('field', self.value(e[1], s2), e[2])))    # a member of a returned struct
                    continue
                lv = self.lvalue(e, s2)
                out.append((s2, self.typed_read(e, lv, s2)))
            return out
        if k == 'un' and e[1] == '&':
            lv = self.lvalue(e[2], s)
            return [(s, ('addr', lv[1] if lv[0] == 'mem' else ('local', lv[1])))]
        if k == 'un':
            return [(s2, ('un', e[1], v)) for s2, v in self.values(e[2], s)]
        if k == 'cast' and e[2][:2] == ('un', '&') and plain_type(e[1]).endswith('*'):
            own = self.type_of(e[2][2])                     # (T *)&place, T the place's own type: its address
            if own and _kind(plain_type(e[1])[:-1].rstrip()) == _kind(own):
                return self.values(e[2], s)
        if k == 'cast' and e[2][0] in ('id', 'mem', 'idx') and plain_type(e[1]) == self.type_of(e[2]):
            return self.values(e[2], s)                     # a place read as the type it has
        if k == 'cast' and plain_type(e[1]) in RANGES:
            return [(s2, self.converted(plain_type(e[1]), v)) for s2, v in self.values(e[2], s)]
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
                    out.append((s2, self.binary(e[1], a, b)))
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
        order = None
        if k == 'call' and e[1][0] == 'id' and '__o' in e[1][1]:       # static_order: the place each argument has
            name, order = static_order.split_name(e[1][1])
            if order and sorted(order) != list(range(len(e[2]))):
                raise Unsupported('order of a static function')
            if order:
                e = ('call', ('id', name), tuple(e[2][order.index(n)] for n in range(len(order))))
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
                args_states = [(s1, {})]
                refs = self.by_reference(e)
                for n in reversed(order or range(len(e[2]))):
                    a = refs.get(n, e[2][n])
                    nxt = []
                    for s2, done in args_states:
                        for s3, v in self.values(a, s2):
                            nxt.append((s3, {**done, n: v}))
                    args_states = nxt
                for s2, args in args_states:
                    args = [args[n] for n in range(len(args))]
                    order_key(tuple(args))
                    s2.flush()
                    given = self.given((f, tuple(args)), s2)
                    s2.effects.append(('call', f, tuple(args)))
                    bump(s2)
                    for n in given:
                        self.write(('local', n), ('out', n, s2.version['calls']), s2)
                    out.append((s2, _order.same(('result', f, tuple(args), s2.version['calls']))))
            return out
        if k == 'asg':
            out = []
            seen = self.view(e[2])
            if seen and seen[1] and e[1] == '=':          # a place written through its bits
                for s1, rhs in self.values(e[3], s):
                    rhs = self.converted(seen[1][0], rhs)
                    self.write(self.lvalue(seen[0], s1), reinterpret(seen[1][1], seen[1][0], rhs), s1)
                    out.append((s1, rhs))
                return out
            for s1, rhs in self.values(e[3], s):
                lv = self.lvalue(e[2], s1)
                if e[1] != '=':
                    old = self.read(lv, s1)
                    rhs = self.binary(e[1][:-1], old, rhs)
                rhs = self.converted(self.type_of(e[2]), rhs)
                self.write(lv, rhs, s1)
                out.append((s1, rhs))
            return out
        if k in ('pre', 'post'):
            lv = self.lvalue(e[2], s)
            old = self.read(lv, s)
            new = self.converted(self.type_of(e[2]), canon(('bin', '+' if e[1] == '++' else '-', old, ('num', 1))))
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
                out.append((s2, _order.same(('newobj', e[1], tuple(args), s2.version['calls']))))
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

    def by_reference(self, e):
        """position -> `&place` for the arguments of a call that a parameter takes by reference."""
        name = e[1][1] if e[1][0] == 'id' else e[1][2] if e[1][0] == 'mem' else None
        out = {}
        for n in self.facts.refs(name.split('::')[-1]) if self.facts and name else ():
            a = e[2][n] if n < len(e[2]) else ('num', 0)
            while a[0] == 'cast' and a[1].endswith('&'):
                a = a[2]
            if a[0] in ('id', 'mem', 'idx') or a[:2] == ('un', '*'):
                out[n] = ('un', '&', a)
        return out

    def given(self, v, s):
        """The locals whose address a call takes, in order: what they hold now is an effect (the callee may
        read it), and the callee may write them."""
        names, todo = [], [v]
        while todo:
            x = todo.pop()
            if not isinstance(x, tuple):
                continue
            if len(x) == 2 and x[0] == 'local' and isinstance(x[1], str):
                n = re.match(r'\w+', x[1]).group(0)
                if n not in names:
                    names.append(n)
            elif x[:1] not in (('result',), ('newobj',), ('read',)):       # what an earlier call gave back is not the address
                todo += x
        for n in sorted(names):
            held = [(k, w) for k, w in s.env.items() if re.match(r'\w+', k).group(0) == n and w != ('uninit',)]
            if held:
                s.effects.append(('given', n, frozenset(held)))
        return sorted(names)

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
        # locals this block declares die once no later statement of the block names them: their values
        # are dropped, so that paths which differ only in a dead flag merge
        declared = [n for st in stmts if st and st[0] == 'decl' for n, _, _ in st[1]]
        later = []
        if declared:
            kept = _pointed_at(stmts, set())          # a pointer to it may outlive its name
            declared = [n for n in declared if n not in kept]
        if declared:
            acc = set()
            for st in reversed(stmts):
                later.append(frozenset(acc))
                _ids(st, acc)
            later.reverse()
        for k, st in enumerate(stmts):
            _order.tick()
            live = [s for s in states if not s.done and not s.flow]
            rest = [s for s in states if s.done or s.flow]
            if not live:
                return states
            nxt = []
            for s in live:
                nxt += self.stmt(st, s)
            if declared:
                dead = [n for n in declared if n not in later[k] and n not in self.keep]
                for s in nxt:
                    for key in [x for x in s.env if x in dead or re.match(r'([A-Za-z_]\w*)', x).group(1) in dead]:
                        del s.env[key]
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
            if atom[0] == 'bin' and atom[1] in KNOWN and atom[2][0] == atom[3][0] == 'num':
                atom = ('num', int(KNOWN[atom[1]](atom[2][1], atom[3][1])))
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
            for (name, init, array), kind in zip(st[1], st[2]):
                self.locals.add(name)
                self.types[name] = kind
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
                            v = self.converted(kind, v)
                            order_key(v)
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
            cv = canon(v)
            # a selector known to be a number (a counter of an unrolled loop) enters one case only: without
            # this every pass forked into every case, 2^passes paths (0x3AED0 ran out of memory, round 58)
            known = cv[0] == 'num' and all(L == 'default' or L[0] == 'num' for L in labels)
            hit = known and any(L != 'default' and L[1] == cv[1] for L in labels)
            for n in starts:
                lab = items[n]
                if known:
                    if lab[0] == 'case' and canon(self.value(lab[1], s1))[1] != cv[1]:
                        continue
                    if lab[0] != 'case' and hit:
                        continue
                t = s1.copy()
                if known:
                    pass
                elif lab[0] == 'case':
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
            if not has_default and not hit:
                f = s1.copy()
                if not known:
                    for L in labels:
                        f.conds.append((canon(('bin', '==', v, L)), False))
                out.append(f)
        self._count(len(out))
        # a case reached by falling into it adds its condition only on the direct path: the same text
        # in two orders gives the same paths either way
        return out

    def assigned(self, st, acc):
        """Locals and memory places a statement may write (for the havoc after a loop)."""
        if isinstance(st, tuple):
            seen = self.view(st) if st[:2] == ('un', '*') else None
            if seen:                                # `*(T volatile *)&x` reads x, it gives its address to nobody
                return self.assigned(seen[0], acc)
            if st and st[0] == 'asg' or st and st[0] in ('pre', 'post'):
                seen = self.view(st[2])
                root = seen[0] if seen else st[2]
                while root[0] in ('mem', 'idx', 'cast') and not (root[0] == 'mem' and root[3]):
                    root = root[1] if root[0] != 'cast' else root[2]
                if root[0] == 'id':
                    acc.add(root[1])
            if st and st[0] == 'un' and st[1] == '&' or st and st[0] == 'call' and st[1][0] == 'mem' and not st[1][3]:
                root = st[2] if st[0] == 'un' else st[1][1]       # a callee may write it
                while root[0] in ('mem', 'idx') and not (root[0] == 'mem' and root[3]):
                    root = root[1]
                if root[0] == 'id':
                    acc.add(root[1])
            if st and st[0] == 'call':
                acc.update(a[1] for a in st[2] if a[0] == 'id' and a[1] in self.arrays)
                for a in self.by_reference(st).values():
                    self.assigned(a, acc)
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

    def stored(self, st, own, acc):
        """The alias classes of memory a statement of a loop may store to. own: names that are locals."""
        if isinstance(st, list):
            for x in st:
                self.stored(x, own, acc)
            return acc
        if not isinstance(st, tuple):
            return acc
        if st and (st[0] == 'asg' or st[0] in ('pre', 'post')):
            seen = self.view(st[2])
            tgt = seen[0] if seen else st[2]
            while tgt[0] == 'cast':
                tgt = tgt[2]
            root = tgt
            while root[0] == 'mem' and not root[3] or root[0] == 'idx' and root[1][0] != 'id' \
                    or root[0] == 'idx' and root[1][1] in self.arrays:
                root = root[1]
            if not (root[0] == 'id' and root[1] in own):
                acc.add(alias_class(tgt))
        for x in st:
            if isinstance(x, (tuple, list)):
                self.stored(x, own, acc)
        return acc

    def once(self, k, c, step, body, s):
        """The states after a loop that runs at most once by a flag or a constant (`int once = 0; while (!once)
        { ...; once = 1; }`, `do { ... } while (0)`, `for (;;) { ...; break; }`), or None when the text
        does not decide it."""
        flag = c[2] if c[0] == 'un' and c[1] == '!' else c[2] if c[0] == 'bin' and c[3][0] == 'num' else c
        if flag[0] != 'num' and not (flag[0] == 'id' and flag[1] in self.locals) or step is not None:
            return None
        out, first = [], [(s.copy(), True)]
        if k != 'do':
            first = self.cond_split(c, first[0][0])
        if len(first) != 1:
            return None
        state, enters = first[0]
        if not enters:
            return [state]
        for r in self.run([body], [state]):
            if r.flow == 'break':
                r.flow = None
            elif not r.done:
                r.flow = None               # continue goes to the test, like the end of the body
                again = self.cond_split(c, r)
                if len(again) != 1 or again[0][1]:
                    return None
                r = again[0][0]
            out.append(r)
        return out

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
        written = self.assigned([body, ('expr', c), ('expr', step or ('num', 0))], set())
        stored = self.stored([body, ('expr', c), ('expr', step or ('num', 0))], self.locals | written, set())
        out = []
        for s0 in states:
            passed = self.once(k, c, step, body, s0)
            if passed is not None:
                out += passed
                continue
            # the body runs from a state where everything the loop writes is unknown
            entry = s0.copy()
            for n in written:
                if n in self.locals:
                    self.write(('local', n), ('loopvar', n, self.depth), entry)
            for a in stored:              # and so is memory of the classes it stores to
                entry.version[a] = entry.version.get(a, 0) + 1
            self.depth += 1
            entry.flush()
            mark = len(entry.effects)
            entry_conds = len(entry.conds)
            sigs, ends = set(), []
            first, tests = [entry], None
            if k != 'do':
                # the test by its values, not its text: a renamed or copied local in it is the same test
                split = self.cond_split(c, entry)
                tests = set()
                for x, p in split:
                    y = x.copy()
                    y.flush()
                    tests.add((tuple(sorted(set(y.conds[entry_conds:]), key=order_key)), tuple(y.effects[mark:]), p))
                tests, first = frozenset(tests), [x for x, p in split if p]
            for b in first:
                for r in self.run([body], [b]):
                    if r.flow == 'continue':
                        r.flow = None
                    if step is not None and not r.done and not r.flow:
                        r = [x for x, _ in self.values(step, r)][0]
                    if not r.done and not r.flow and k == 'do':
                        for x, p in self.cond_split(c, r):
                            x.flush()
                            sig = (tuple(sorted(set(x.conds[entry_conds:]), key=order_key)), tuple(x.effects[mark:]),
                                   'exit' if not p else 'again', x.ret)
                            sigs.add(sig)
                            ends.append((sig, dict(x.env)))
                        continue
                    r.flush()
                    sig = (tuple(sorted(set(r.conds[entry_conds:]), key=order_key)), tuple(r.effects[mark:]),
                           'break' if r.flow == 'break' else ('return' if r.done else 'again'), r.ret)
                    sigs.add(sig)
                    if not r.done:
                        ends.append((sig, dict(r.env)))
            after = s0.copy()
            after.flush()
            self.depth -= 1
            # what the loop starts with in each local it writes, and what each of its paths leaves there
            steps = {n: (self.read(('local', n), s0), frozenset((order_key(sig), env[n]) for sig, env in ends if n in env))
                     for n in written if n in self.locals}
            carried = self.carried(('loop', tests, frozenset(sigs)), steps, self.depth)
            after.effects.append(('loop', 'do' if k == 'do' else 'while', tests, frozenset(sigs), carried))
            bump(after)
            for a in stored:
                after.version[a] = after.version.get(a, 0) + 2
            for n in written:
                if n in self.locals:
                    self.write(('local', n), _order.same(('after', n, after.version['calls'],
                                                          self.carried(('loopvar', n, self.depth), steps, self.depth))), after)
            # paths that return inside the loop
            for sig in sigs:
                if sig[2] == 'return':
                    r = after.copy()
                    r.ret = ('loop-return', sig[3])
                    r.done = True
                    out.append(r)
            out.append(after)
        return out

    @staticmethod
    def carried(v, steps, depth):
        """What one pass leaves in each local whose value from the pass before v depends on: a loop that starts
        or steps its variable another way is another loop."""
        names, todo, seen = set(), [v], set()
        while todo:
            x = todo.pop()
            if isinstance(x, frozenset):
                todo += x
            elif isinstance(x, tuple) and id(x) not in seen:
                seen.add(id(x))
                _order.tick()
                if len(x) == 3 and x[0] == 'loopvar' and x[2] == depth:
                    if x[1] in steps and x[1] not in names:
                        names.add(x[1])
                        todo += [w for _, w in steps[x[1]][1]]
                else:
                    todo += x
        return frozenset((n, steps[n]) for n in names)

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
                        (a1, p1), (a2, p2) = sorted(d, key=order_key)
                        if a1 == a2 and p1 != p2:
                            st = conds.pop(c1)
                            conds.pop(c2)
                            nc = c1 & c2
                            st.conds = sorted(nc, key=order_key)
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


# A search compares every candidate with one start, and never scores a text twice: the start is the
# only summary worth keeping. A summary of a long body with many paths takes ~30 MB (0x131720: 1158
# paths), so 256 of them filled a 2 GB memgate cap within two minutes of a search.
SUMMARY_CACHE = 2


@functools.lru_cache(maxsize=SUMMARY_CACHE)
def _summary(body, types, facts):
    try:
        return summary_uncached(body, types, facts), None      # OutOfTime passes: it is not kept
    except (Unsupported, TooMany, RecursionError, IndexError, Fork) as e:
        return None, e


def summary(body, types=(), facts=None, until=None):
    """The set of path signatures of a body (see the module text); cached. facts: a Facts, for
    the forms whose meaning depends on types (memset/memcpy extents, sign-bit tests). until: a
    time.monotonic() after which OutOfTime is raised."""
    global _order
    _order = Order(until)
    sig, e = _summary(body, tuple(sorted(types)), facts)
    if e is not None:
        raise e
    return sig


def summary_uncached(body, types=(), facts=None):
    stmts = _read(body, types, facts)
    r = Runner(facts.parameters if facts else (), facts)
    try:
        r.arrays = {n for n, own in _declared(stmts, []) if own}     # known before a loop's body is read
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


def _covers(atoms):
    """(number of free truth values, for each atom the set of them it is the `or` of). An atom is one of its own,
    but tests of one value with several masks (x & 1, x & 2, x & 3) share the values of its bits."""
    masks = collections.defaultdict(set)
    parts = []
    for a in atoms:
        x = m = None
        if a[0] == 'bin' and a[1] == '&':
            x, m = (a[2], a[3]) if a[3][0] == 'num' else (a[3], a[2])
        parts.append((x, m[1]) if m and m[0] == 'num' and 0 < m[1] < 1 << 32 else None)
        if parts[-1]:
            masks[x].add(m[1])
    free, cells, out = 0, {}, []
    for x, ms in masks.items():
        for bit in range(32):
            key = (x, tuple(sorted(m for m in ms if m >> bit & 1)))
            if key[1] and key not in cells:
                cells[key], free = 1 << free, free + 1
    for p in parts:
        if p:
            out.append(sum(v for (x, ms), v in cells.items() if x == p[0] and p[1] in ms))
        else:
            out.append(1 << free)
            free += 1
    return free, out


def same_logic(oa, ob, samples=4096):
    """Whether every assignment of the condition atoms reaches the same outcomes in both: the
    conditions compared as formulas, so the order and the spelling of the tests do not matter."""
    atoms = sorted({a for o in (oa, ob) for cs in o.values() for c in cs for a, _ in c}, key=order_key)
    if not atoms:
        return set(oa) == set(ob)
    index = {a: n for n, a in enumerate(atoms)}

    def compile_(o):            # a conjunction as (its atoms, their values), two numbers
        return [(key, [(sum(1 << i for i in {index[a] for a, _ in c}), sum(1 << i for i in {index[a] for a, p in c if p}))
                       for c in cs if len({a for a, _ in c}) == len(c)]) for key, cs in o.items()]
    ca, cb = compile_(oa), compile_(ob)

    def reach(c, bits):
        return {n for n, (_, cs) in enumerate(c) if any(bits & mask == value for mask, value in cs)}
    number = {key: n for n, (key, _) in enumerate(ca)}
    cb.sort(key=lambda kc: number.get(kc[0], len(number)))       # the same outcome, the same number
    if [k for k, _ in ca] != [k for k, _ in cb]:
        return False
    free, covers = _covers(atoms)

    def values(mask):           # the free values the atoms in mask are made of
        return functools.reduce(int.__or__, (c for i, c in enumerate(covers) if mask >> i & 1), 0)
    if free <= 12:
        space = range(1 << free)
    else:
        rng = random.Random(free)
        # random values alone reach no path of many conditions: also the values each path asks for
        paths = [x for _, cs in ca + cb for x in cs][:samples]
        space = itertools.chain((rng.getrandbits(free) for _ in range(samples)),
                                ((rng.getrandbits(free) | values(value)) & ~values(mask & ~value) for mask, value in paths))
    for n, given in enumerate(space):
        if n % 64 == 0:
            _order.tick()
        bits = sum(1 << i for i, c in enumerate(covers) if given & c)
        if reach(ca, bits) != reach(cb, bits):
            return False
    return True


def _read(body, types, facts):
    return normalise(_references(parse_block(tokenize(body), set(types)), facts), facts)


_statements = functools.lru_cache(maxsize=4)(_read)


def _pointed_at(x, acc):
    """The names whose address a statement or expression takes other than as an argument of a call."""
    if isinstance(x, tuple) and x[:1] == ('call',):
        for a in x[2]:
            _pointed_at(a[2] if a[:2] == ('un', '&') else a, acc)
        return _pointed_at(x[1], acc)
    if isinstance(x, tuple) and x[:2] == ('un', '&'):
        root = x[2]
        while root[0] in ('mem', 'idx'):
            root = root[1]
        if root[0] == 'id':
            acc.add(root[1])
    if isinstance(x, (tuple, list)):
        for y in x:
            if isinstance(y, (tuple, list)):
                _pointed_at(y, acc)
    return acc


def _kept_address(x):
    """Whether a body keeps the address of a local: `&x`, an array's name or a reference anywhere but as an
    argument of a call. What a later call does to the local then depends on code far from it."""
    if isinstance(x, list):
        return any(_kept_address(y) for y in x)
    if not isinstance(x, tuple) or not x:
        return False
    if x[0] == 'decl' and any(re.search(r'&', t) for t in x[2]):
        return True
    if x[0] == 'call':
        return any(_kept_address(a[2] if a[:2] == ('un', '&') else a) for a in x[2]) or _kept_address(x[1])
    if x[:2] == ('un', '*') and x[2][0] == 'cast':            # *(T *)&x reads x
        inner = x[2]
        while inner[0] == 'cast':
            inner = inner[2]
        return _kept_address(inner[2] if inner[:2] == ('un', '&') else inner)
    if x[:2] == ('un', '&'):
        return True
    return any(_kept_address(y) for y in x if isinstance(y, (tuple, list)))


def _array_kept(x, arrays):
    """Whether an array's name stands anywhere but before an index or as an argument of a call."""
    if isinstance(x, list):
        return any(_array_kept(y, arrays) for y in x)
    if not isinstance(x, tuple) or not x:
        return False
    if x[0] == 'id':
        return x[1] in arrays
    if x[0] == 'decl':
        return any(_array_kept(init, arrays) for _, init, _ in x[1] if init)
    if x[0] == 'idx':
        return _array_kept(x[2], arrays) or x[1][0] != 'id' and _array_kept(x[1], arrays)
    if x[0] == 'call':
        return any(a[0] != 'id' and _array_kept(a, arrays) for a in x[2]) or _array_kept(x[1], arrays)
    return any(_array_kept(y, arrays) for y in x if isinstance(y, (tuple, list)))


def _bare_declarations(st, acc):
    """name -> type of every `T name;` alone in its declaration."""
    if isinstance(st, (tuple, list)):
        if len(st) == 3 and st[0] == 'decl' and len(st[1]) == 1 and st[1][0][1] is None:
            acc[st[1][0][0]] = st[2][0]
        for x in st:
            if isinstance(x, (tuple, list)):
                _bare_declarations(x, acc)
    return acc


def _without_declarations(st, names):
    if isinstance(st, list):
        return [_without_declarations(x, names) for x in st
                if not (x and x[0] == 'decl' and len(x[1]) == 1 and x[1][0][1] is None and x[1][0][0] in names)]
    if isinstance(st, tuple) and st and st[0] in ('block', 'if', 'while', 'do', 'for', 'switch'):
        return tuple(_without_declarations(x, names) if isinstance(x, (tuple, list)) else x for x in st)
    return st


def local_change(a, b, types=(), facts=None, until=None):
    """True when b differs from a in one run of statements and that run does the same from any state: the same
    effects under the same conditions, the same values left in every local that anything else names. It needs
    no path through the rest of the body, whose paths may be hundreds. False means only that it does not show."""
    global _order
    types = tuple(sorted(types))
    x, y = _statements(a, types, facts), _statements(b, types, facts)
    if x == y:
        return True
    declared = _declared(x, []) + _declared(y, [])
    arrays = {n for n, own in declared if own}
    if any(_kept_address(z) or _array_kept(z, arrays) for z in (x, y)):
        return False
    known = dict(facts.parameters) if facts else {}
    # a declaration without a value does nothing where it stands: only its type counts, when the name is declared once
    bare = [_bare_declarations(z, {}) for z in (x, y)]
    once = [collections.Counter(n for n, _ in _declared(z, [])) for z in (x, y)]
    same = {n: t for n, t in bare[0].items() if bare[1].get(n) == t and once[0][n] == once[1][n] == 1 and n not in known}
    known.update(same)
    x, y = _without_declarations(x, same), _without_declarations(y, same)
    live = set()

    def listed(st):
        return [] if st is None else st[1] if st[0] == 'block' else [st]

    while True:
        p = 0
        while p < min(len(x), len(y)) and x[p] == y[p]:
            p += 1
        q = 0
        while q < min(len(x), len(y)) - p and x[len(x) - 1 - q] == y[len(y) - 1 - q]:
            q += 1
        for st in x[:p]:
            if st[0] == 'decl':
                known.update((n, t) for (n, _, _), t in zip(st[1], st[2]))
        for st in x[len(x) - q:]:
            _ids(st, live)
        x, y = x[p:len(x) - q], y[p:len(y) - q]
        if not x and not y:
            return True
        if len(x) != 1 or len(y) != 1 or x[0][0] != y[0][0] or x[0][0] not in ('block', 'if', 'while', 'do', 'for'):
            break
        s, t = x[0], y[0]
        if s[0] == 'block':
            x, y = s[1], t[1]
            continue
        parts = [n for n in range(1, len(s)) if s[n] != t[n]]
        bodies = {'if': (2, 3), 'while': (2,), 'do': (1,), 'for': (4,)}[s[0]]
        if len(parts) != 1 or parts[0] not in bodies:
            break
        if s[0] != 'if':                          # the next pass, or the test, reads what this one leaves
            if s[0] == 'for' and s[1] and s[1][0] == 'decl':
                known.update((n, ty) for (n, _, _), ty in zip(s[1][1], s[1][2]))
            live |= (_ids(s, set()) | _ids(t, set())) & set(known)       # not what the body declares itself
        x, y = listed(s[parts[0]]), listed(t[parts[0]])

    types = [{(n, t) for st in side if st[0] == 'decl' for (n, _, _), t in zip(st[1], st[2]) if n in live} for side in (x, y)]
    if types[0] != types[1]:                      # what is left there later means something else
        return False
    _order = Order(until)
    ends = []
    for side in (x, y):
        r = Runner(known, facts)
        r.types = dict(known)
        r.arrays = set(arrays)
        r.keep = frozenset(live)
        states = r.run(side, [State()])
        ends.append([(s, s.signature()) for s in states])
    names = {k for side in ends for s, _ in side for k in s.env if re.match(r'\w+', k).group(0) in live}
    sides = [frozenset((sig[0], sig[1], (sig[2], s.done, s.flow, frozenset(
        (k, s.env.get(k, ('local?', k))) for k in names) if not s.done else None)) for s, sig in side) for side in ends]
    return sides[0] == sides[1] or same_logic(outcomes(sides[0]), outcomes(sides[1]))


def equivalent(a, b, types=(), facts=None, until=None):
    """(True | False | None, why). None: not provable, because a body is not readable, has too many paths or too
    big values (MAX_PATHS, MAX_NODES, MAX_TREE), or time.monotonic() passed `until`."""
    try:
        if local_change(a, b, types, facts, until):
            return True, ''
    except OutOfTime:
        return None, 'out of time'
    except (Unsupported, TooMany, RecursionError, IndexError, Fork):
        pass
    sides = []
    for body, name in ((a, 'start'), (b, 'candidate')):
        try:
            sides.append(summary(body, types, facts, until))
        except OutOfTime:
            return None, 'out of time'
        except (Unsupported, TooMany, RecursionError, IndexError, Fork) as e:
            return None, f'{name} not read: {type(e).__name__} {e}'
    try:
        return _compare(*sides)
    except (TooMany, RecursionError) as e:
        return None, f'not compared: {type(e).__name__} {e}'
    except OutOfTime:
        return None, 'out of time'


def _compare(sa, sb):
    if sa == sb:
        return True, ''
    oa, ob = outcomes(sa), outcomes(sb)
    if set(oa) == set(ob):
        return (True, '') if same_logic(oa, ob) else (False, 'a path is taken under other conditions')
    try:
        return False, describe(sa - sb, sb - sa)
    except (TooMany, RecursionError):
        return False, 'the paths differ'


def describe(only_a, only_b):
    """A short reason for a difference in the paths."""
    def effects(sig):
        return {e for e in sig[1]}
    if only_a and only_b:
        a = sorted(only_a, key=order_key)[0]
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
