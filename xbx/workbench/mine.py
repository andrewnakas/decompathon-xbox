"""`xbx mine`: which source transformations have unlocked matches.

Reads one or more ledgers (read-only) and the unit files they point at, pairs
each variant text with the closest earlier text of the same function (and the
last draft before a match with the matching text), classifies what changed
between the two bodies, and ranks the kinds of change by how many matches and
large drops they came with. Also reports, per search mutator, how often a
child scored better than its parent.

A pair can carry several kinds; a pair with exactly one kind is clean
evidence for it, so the report gives both counts. The classifier reads text,
not a parse: it is a guide to which mutators to build, not a proof.

    xbx mine [--db FILE ...] [--json OUT] [--top N] [--min-ratio R]

With no --db the project's own ledger (<XBX_OUT>/xbx.db) is read.
"""
import argparse, collections, difflib, json, os, re, sqlite3, sys

TOKEN = re.compile(r'0[xX][0-9a-fA-F]+[uUlL]*|\d+\.\d*(?:[eE][-+]?\d+)?[fF]?|\.\d+(?:[eE][-+]?\d+)?[fF]?|\d+[uUlLfF]*'
                   r'|[A-Za-z_]\w*|->|\+\+|--|<<=|>>=|<<|>>|<=|>=|==|!=|&&|\|\||[-+*/%&|^]=|::|\S')
LITERAL = re.compile(r'^(?:0[xX][0-9a-fA-F]+[uUlL]*|\d+\.\d*(?:[eE][-+]?\d+)?[fF]?|\.\d+\S*|\d+[uUlLfF]*)$')
TYPES = {'int', 'long', 'short', 'char', 'unsigned', 'signed', 'float', 'double', 'bool', 'void', 'const'}
DECL = re.compile(r'^(?:const\s+)?(?:(?:unsigned|signed|struct|class)\s+)?[A-Za-z_][\w:]*(?:\s+const)?[\s\*&]+'
                  r'(?:const\s+)?([A-Za-z_]\w*)\s*(?:=|\[|;|\(|$)')
NOT_TYPES = {'return', 'delete', 'else', 'case', 'goto', 'throw', 'new', 'if', 'while', 'for', 'do', 'switch'}
COMPARE = {'<', '>', '<=', '>=', '==', '!='}
COMMUTATIVE = {'+', '*', '&', '|', '^', '==', '!=', '&&', '||'}


def strip_comments(text):
    text = re.sub(r'/\*.*?\*/', ' ', text, flags=re.S)
    return re.sub(r'//[^\n]*', '', text)


def statements(body):
    """[(depth, text)] of a body: split at ; { } (not inside parentheses), comments dropped,
    whitespace collapsed. `for (...)` heads stay one statement."""
    body = strip_comments(body)
    out, cur, depth, paren = [], [], 0, 0
    for ch in body:
        if ch == '(':
            paren += 1
        elif ch == ')':
            paren -= 1
        if paren <= 0 and ch in ';{}':
            s = ' '.join(''.join(cur).split())
            if s:
                out.append((depth, s + (';' if ch == ';' else '')))
            cur = []
            if ch == '{':
                out.append((depth, '{'))
                depth += 1
            elif ch == '}':
                depth -= 1
                out.append((depth, '}'))
            continue
        cur.append(ch)
    s = ' '.join(''.join(cur).split())
    if s:
        out.append((depth, s))
    return out


def tokens(s):
    return TOKEN.findall(s)


def decl_name(s):
    m = DECL.match(s)
    if not m or s.split()[0] in NOT_TYPES:
        return None
    return m.group(1)


def is_decl(s):
    return decl_name(s) is not None and not re.match(r'^[A-Za-z_]\w*\s*(?:=|\(|\[|->|\.)', s)


def counts(stmts, pat):
    r = re.compile(pat)
    return sum(len(r.findall(s)) for _, s in stmts)


def _skeleton(toks):
    return tuple('#' if LITERAL.match(t) else t for t in toks)


def _without_types(toks):
    return tuple(t for t in toks if t not in TYPES)


def _swap_only(ta, tb):
    """Same tokens in another order within one statement, around an operator."""
    return ta != tb and collections.Counter(ta) == collections.Counter(tb)


def _flip(ta, tb):
    """a < b  <->  b > a  (a compare flipped with its operands)."""
    if len(ta) != len(tb):
        return False
    ops_a = [t for t in ta if t in COMPARE]
    ops_b = [t for t in tb if t in COMPARE]
    return ops_a != ops_b and len(ops_a) == len(ops_b) and \
        collections.Counter(t for t in ta if t not in COMPARE) == collections.Counter(t for t in tb if t not in COMPARE)


TEST_TOKENS = {'!', '>', '<', '>=', '<=', '!=', '==', '0', '0u', '0.0f', '(', ')', '&', '0x80', '0x80000000'}


def _test_form(ta, tb):
    """The same test spelled another way: `x` / `x != 0` / `x > 0` / `!(a >= b)` / `a < b`."""
    if not (ta and tb and ta[0] in ('if', 'while', 'else', 'return', 'for') or '?' in ta):
        return False
    core = lambda t: [x for x in t if x not in TEST_TOKENS]
    return ta != tb and core(ta) == core(tb)


def classify(body_a, body_b, outside_a=None, outside_b=None):
    """The set of kinds of change from body_a to body_b."""
    A, B = statements(body_a), statements(body_b)
    kinds = set()
    if outside_a is not None and outside_b is not None:
        oa, ob = ' '.join(strip_comments(outside_a).split()), ' '.join(strip_comments(outside_b).split())
        if oa != ob:
            ta, tb = set(tokens(oa)), set(tokens(ob))
            if '__forceinline' in ta ^ tb or 'inline' in ta ^ tb or re.search(r'__forceinline|inline', ob) and \
                    len(re.findall(r'__forceinline|\binline\b', oa)) != len(re.findall(r'__forceinline|\binline\b', ob)):
                kinds.add('helper_outside')
            elif 'throw' in ta ^ tb or '__stdcall' in ta ^ tb or '__fastcall' in ta ^ tb or '__thiscall' in ta ^ tb:
                kinds.add('callee_decl')
            else:
                kinds.add('decl_outside')
    sa = [s for _, s in A]
    sb = [s for _, s in B]
    if sa == sb:
        if [d for d, _ in A] != [d for d, _ in B]:
            kinds.add('scope')
        return kinds or {'whitespace'}
    ca, cb = collections.Counter(sa), collections.Counter(sb)
    # whole-statement moves
    if ca == cb:
        moved = [s for s in sa if s not in ('{', '}')]
        decls = [s for s in moved if is_decl(s)]
        lcs = difflib.SequenceMatcher(None, sa, sb, autojunk=False)
        changed = {s for op, i1, i2, j1, j2 in lcs.get_opcodes() if op != 'equal' for s in sa[i1:i2] + sb[j1:j2]}
        if changed and all(is_decl(s) for s in changed if s not in ('{', '}')):
            kinds.add('decl_move')
        elif any(s.startswith('case ') for s in changed):
            kinds.add('case_order')
        else:
            kinds.add('stmt_reorder')
        if [d for d, s in A if s in changed] != [d for d, s in B if s in changed]:
            kinds.add('scope')
        return kinds
    # set-level differences
    only_a = list((ca - cb).elements())
    only_b = list((cb - ca).elements())
    na = {decl_name(s) for s in sa if is_decl(s)} - {None}
    nb = {decl_name(s) for s in sb if is_decl(s)} - {None}
    if nb - na:
        kinds.add('local_added')
    if na - nb:
        kinds.add('local_removed')
    ret_a, ret_b = [s for s in sa if s.startswith('return')], [s for s in sb if s.startswith('return')]
    if len(ret_b) > len(ret_a) and set(ret_b) <= set(ret_a) | {'return;'}:
        kinds.add('return_dup')
    elif len(ret_b) < len(ret_a) and set(ret_a) <= set(ret_b) | {'return;'}:
        kinds.add('return_merge')
    elif len(ret_a) != len(ret_b):
        kinds.add('early_return')
    loops = lambda S: (counts(S, r'^for\b'), counts(S, r'^while\b'), counts(S, r'^do\b'))
    if loops(A) != loops(B):
        kinds.add('loop_form')
    if counts(A, r'^else\b') != counts(B, r'^else\b') or counts(A, r'^if\b') != counts(B, r'^if\b'):
        kinds.add('branch_shape')
    if counts(A, r'\?') != counts(B, r'\?'):
        kinds.add('ternary')
    if counts(A, r'^switch\b') != counts(B, r'^switch\b'):
        kinds.add('switch_form')
    case_a = [s for s in sa if s.startswith(('case ', 'default'))]
    case_b = [s for s in sb if s.startswith(('case ', 'default'))]
    if case_a != case_b and collections.Counter(case_a) == collections.Counter(case_b):
        kinds.add('case_order')
    if counts(A, r'\bunsigned\b') != counts(B, r'\bunsigned\b'):
        kinds.add('signedness')
    if counts(A, r'=\s*\{') != counts(B, r'=\s*\{') or counts(A, r'\bmemset\b') != counts(B, r'\bmemset\b'):
        kinds.add('aggregate_init')
    if counts(A, r'(?<![=!<>])=(?!=)[^;]*(?<![=!<>])=(?!=)') != counts(B, r'(?<![=!<>])=(?!=)[^;]*(?<![=!<>])=(?!=)'):
        kinds.add('chain_assign')
    # statement-level edits: pair each removed statement with its most similar added one
    pairs = []
    rest = list(only_b)
    for s in only_a:
        if not rest:
            break
        best = max(rest, key=lambda t: difflib.SequenceMatcher(None, tokens(s), tokens(t), autojunk=False).ratio())
        r = difflib.SequenceMatcher(None, tokens(s), tokens(best), autojunk=False).ratio()
        if r >= 0.5:
            pairs.append((s, best))
            rest.remove(best)
    compound = re.compile(r'^[\w.\->\[\]* ]+(?:[-+*/|&^]|<<|>>)=')
    if len(sb) > len(sa) and sum(bool(compound.match(s)) for s in sb) > sum(bool(compound.match(s)) for s in sa):
        kinds.add('split_expr')
    elif len(sb) < len(sa) and sum(bool(compound.match(s)) for s in sb) < sum(bool(compound.match(s)) for s in sa):
        kinds.add('merge_expr')
    for s, t in pairs:
        ts, tt = tokens(s), tokens(t)
        if _flip(ts, tt):
            kinds.add('compare_flip')
        elif _swap_only(ts, tt):
            kinds.add('operand_swap')
        elif _test_form(ts, tt):
            kinds.add('test_form')
        elif _skeleton(ts) == _skeleton(tt):
            kinds.add('literal_form')
        elif _without_types(ts) == _without_types(tt) or (is_decl(s) and is_decl(t) and decl_name(s) == decl_name(t)
                                                            and ts[-3:] == tt[-3:]):
            kinds.add('type_change')
        elif re.sub(r'\(\s*(?:const\s+)?(?:unsigned\s+)?[A-Za-z_]\w*\s*\**\s*\)', '', s) == \
                re.sub(r'\(\s*(?:const\s+)?(?:unsigned\s+)?[A-Za-z_]\w*\s*\**\s*\)', '', t):
            kinds.add('cast')
        elif ts.count('(') != tt.count('(') and [x for x in ts if x not in '()'] == [x for x in tt if x not in '()']:
            kinds.add('parentheses')
        elif ts.count('[') != tt.count('[') or ('->' in ts) != ('->' in tt):
            kinds.add('access_form')
        elif len(tt) < len(ts) and any(decl_name(x) and decl_name(x) in tt for x in sb if is_decl(x)):
            kinds.add('use_local')
        elif len(tt) > len(ts) and any(decl_name(x) and decl_name(x) in ts for x in sa if is_decl(x)):
            kinds.add('inline_local')
        else:
            kinds.add('rewrite')
    # pure order changes inside an otherwise edited body
    common = [s for s in sa if s in cb]
    common_b = [s for s in sb if s in ca]
    if len(common) > 2:
        sm = difflib.SequenceMatcher(None, common, common_b, autojunk=False)
        if any(op in ('replace', 'insert', 'delete') for op, *_ in sm.get_opcodes()) and \
                collections.Counter(common) == collections.Counter(common_b):
            kinds.add('stmt_reorder')
    if len(only_b) > len(pairs) + 0 and not kinds & {'split_expr', 'local_added', 'return_dup', 'branch_shape'}:
        kinds.add('stmt_added')
    if len(only_a) > len(pairs) and not kinds & {'merge_expr', 'local_removed', 'return_merge', 'branch_shape'}:
        kinds.add('stmt_removed')
    return kinds or {'other'}


# ---------------------------------------------------------------- the data

def _body(text, va):
    from . import permute_lib
    s, e = permute_lib.function_body(text, va)
    return text[s:e], text[:s] + text[e:]


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except OSError:
        return None


def collect(db_paths, min_ratio=0.6, window=40, say=None):
    """[(va, dist_a, dist_b, kinds, how)] from every ledger. how: 'step' (draft to next draft) or
    'final' (last draft to the matching text)."""
    out = []
    for p in db_paths:
        db = sqlite3.connect(f'file:{os.path.abspath(p)}?mode=ro', uri=True)
        rows = db.execute('select va, hash, dist, match, path, t from variant where ok=1 and path is not null '
                          'order by va, t').fetchall()
        by = collections.defaultdict(list)
        for va, h, dist, match, path, t in rows:
            by[va].append((t, 0 if match else dist, path))
        for va, items in by.items():
            texts = []
            for t, dist, path in items:
                text = _read(path)
                if text is None:
                    continue
                try:
                    body, rest = _body(text, va)
                except Exception:  # noqa: BLE001  (no func_XXXXXXXX)
                    continue
                texts.append((dist, body, rest, [l for l in body.split('\n') if l.strip()]))
            for k in range(1, len(texts)):
                db_, bb, rb, lb = texts[k]
                best, r = None, 0.0
                for j in range(max(0, k - window), k):
                    if texts[j][1] == bb:
                        best = None
                        break
                    q = difflib.SequenceMatcher(None, texts[j][3], lb, autojunk=False).quick_ratio()
                    if q > r:
                        rr = difflib.SequenceMatcher(None, texts[j][3], lb, autojunk=False).ratio()
                        if rr > r:
                            best, r = j, rr
                if best is None or r < min_ratio:
                    continue
                da, ba, ra, _ = texts[best]
                if da == 0:
                    continue        # from a match onward: clean-ups, not discovery
                out.append((va, da, db_, classify(ba, bb, ra, rb), 'final' if db_ == 0 else 'step'))
        if say:
            say(f'{p}: {len(by)} functions, {sum(1 for o in out)} pairs so far')
    return out


def mutator_rates(db_paths):
    """search mutator -> [tries, improved the parent, reached a match]"""
    rates = collections.defaultdict(lambda: [0, 0, 0])
    q = '''select c.origin, count(*), sum(case when c.ok=1 and p.ok=1 and (c.match > p.match or c.dist < p.dist
           or (c.dist = p.dist and c.sem < p.sem) or (c.dist = p.dist and c.sem = p.sem and c.lock < p.lock))
           then 1 else 0 end), sum(case when c.match=1 and p.match=0 then 1 else 0 end)
           from variant c join variant p on p.va = c.va and p.hash = c.parent
           where c.origin like 'search:%' group by c.origin'''
    for p in db_paths:
        db = sqlite3.connect(f'file:{os.path.abspath(p)}?mode=ro', uri=True)
        for o, n, s, m in db.execute(q):
            r = rates[o[len('search:'):]]
            r[0] += n
            r[1] += s or 0
            r[2] += m or 0
    return dict(rates)


def rank(pairs):
    """kind -> stats, best first: matches reached, then large drops, then dist removed."""
    st = collections.defaultdict(lambda: dict(pairs=0, clean=0, to_match=0, clean_to_match=0, big_drop=0,
                                              improved=0, worse=0, dist_removed=0, functions=set()))
    for va, da, db_, kinds, how in pairs:
        for k in kinds:
            s = st[k]
            s['pairs'] += 1
            s['clean'] += len(kinds) == 1
            s['functions'].add(va)
            if db_ < da:
                s['improved'] += 1
                s['dist_removed'] += da - db_
            elif db_ > da:
                s['worse'] += 1
            if db_ == 0:
                s['to_match'] += 1
                s['clean_to_match'] += len(kinds) == 1
            if da - db_ >= max(3, da / 2):
                s['big_drop'] += 1
    for s in st.values():
        s['functions'] = len(s['functions'])
    return sorted(st.items(), key=lambda kv: (-kv[1]['to_match'], -kv[1]['big_drop'], -kv[1]['dist_removed']))


def report(pairs, rates, top=40):
    lines = [f'{len(pairs)} pairs of texts ({sum(1 for p in pairs if p[4] == "final")} reaching a match) '
             f'from {len({p[0] for p in pairs})} functions', '',
             f'{"kind":16} {"match":>6} {"clean":>6} {"big":>5} {"better":>6} {"worse":>6} {"dist-":>6} {"pairs":>6} {"funcs":>6}']
    for k, s in rank(pairs)[:top]:
        lines.append(f'{k:16} {s["to_match"]:6d} {s["clean_to_match"]:6d} {s["big_drop"]:5d} {s["improved"]:6d} '
                     f'{s["worse"]:6d} {s["dist_removed"]:6d} {s["pairs"]:6d} {s["functions"]:6d}')
    lines += ['', 'match: pairs whose second text matched; clean: of those, pairs with this kind alone; '
              'big: dist at least halved (and by 3 or more); dist-: dist removed by improving pairs', '']
    if rates:
        lines.append(f'{"search mutator":24} {"tries":>7} {"better":>7} {"rate":>7} {"matches":>7}')
        for m, (n, s, mt) in sorted(rates.items(), key=lambda kv: (-kv[1][2], -kv[1][1] / max(1, kv[1][0]))):
            lines.append(f'{m:24} {n:7d} {s:7d} {s / max(1, n):7.3f} {mt:7d}')
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(prog='xbx mine', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--db', action='append', metavar='FILE', help='a ledger to read (repeatable; default: the project\'s)')
    ap.add_argument('--json', metavar='OUT', help='write the pairs and the ranking as JSON')
    ap.add_argument('--top', type=int, default=40)
    ap.add_argument('--min-ratio', type=float, default=0.6, help='how alike two bodies must be to form a pair')
    a = ap.parse_args(argv)
    dbs = a.db
    if not dbs:
        from . import ledger
        dbs = [ledger.path()]
    pairs = collect(dbs, a.min_ratio, say=lambda m: print(m, file=sys.stderr))
    rates = mutator_rates(dbs)
    print('\n'.join(report(pairs, rates, a.top)))
    if a.json:
        with open(a.json, 'w') as f:
            json.dump(dict(pairs=[(va, da, db_, sorted(k), how) for va, da, db_, k, how in pairs],
                           ranking=rank(pairs), mutators=rates), f, indent=1)
    return 0


if __name__ == '__main__':
    sys.exit(main())
