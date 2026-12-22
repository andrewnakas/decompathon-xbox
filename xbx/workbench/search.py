"""Structural beam search over one function body (`xbx search ADDR`).

Candidates come from mutators (source techniques as enumerations, plus
permute_lib's and local_mutations' mutations sampled at random); each is
scored through scorer.score_text (ledger-cached, origin = 'search:<mutator>',
parent = the parent's text hash), so the ledger learns which mutators pay off.
Beam: the N best states by metrics.key (match, dist, sem, lock); ties keep
whichever came first, so neutral moves are kept as stepping stones.
Every improvement is ablated back toward the starting body (each changed hunk
reverted alone, kept reverted when the result is no worse) and written to
<project.out>/<addr>/search/best_NNNN.cpp (or flag_NNNN.cpp when it adds a
one-use local and is not a MATCH), with a line in search/log.txt.

Compiles run one at a time. The mutators read a body whose block braces stand
on their own lines, so the starting body is put in that form first (and kept
as written if that changes its score, which it should not).

Derived from the h2m workbench of the halo2-decompiled project (GPL-3.0-or-later).
"""
import collections, difflib, itertools, os, random, re, time
from . import classify, equiv, ledger, levers, metrics, mutators, scorer, static_order, steering

SEARCH_TOOL_TIMEOUT = 30  # seconds one compiler run may take during a search (XBX_TOOL_TIMEOUT overrides)
CHECK_SECONDS = 5          # one equivalence check may take this long; a start that needs more is searched unchecked
POOL = 4000                # states kept; past it the best quarter stays (a long search compiles tens of thousands)
PENDING_BYTES = 100 << 20  # text of candidates made and not yet drawn; past it only the beam keeps its own
PAIRS = 0.3                # share of the candidates that get a second mutation before they are scored
STALL = 400                # candidates scored without a gain before the search starts again from other states
SWEEP = 400                # candidates of one state scored before any is drawn at random (Search.sweep)
FINAL_SECONDS = 60         # ... and the check of the MATCH it ends with, and of each candidate that beats the rest
SLOW_START = 0.5           # a start that takes longer (s of processor time) is not checked whole for every candidate
NEAR_CALLS_MIN = 4         # fewer differing instructions than this are next to some call in most functions
NUMBERS = ('match', 'lock', 'dist', 'sem', 'frame', 'first')


# prior weight per mutator from `xbx mine` over the jsrf-decomp lanes' ledgers (2026-12): the kinds of change
# that came with matches, clean (the change alone) first: statement order 54, declaration moves 20, rewrites of
# a test 24, compare flips 11, operand swaps 10, then locals named or inlined, branch shapes, return blocks,
# loop forms, types and signedness, case order, split expressions. Multiplies the class weights below.
PRIORS = dict(swap_stores=3.0, up_reorder=1.5, up_move_statement=1.5, up_reorder_fields=1.5, t4_decl_move=2.5,
              decl_order=2.0, swap_operands=2.0, up_swap_operands=1.0, up_zero_compare=1.5, signedness=1.5,
              t9_width=1.2, up_inline_local=1.5, up_inline_temp=1.5, up_introduce_temp=1.2, t4_arg_local=1.5,
              t4_member_local=1.5, t7_base=1.5, else_wrap=1.5, else_unwrap=1.5, up_swap_if_else=1.5,
              return_chain=2.0, if_to_switch=1.5, mask_split=1.5, tail_into_arms=2.0, tail_out_of_arms=2.0,
              t5_tail_dup=1.5, up_single_exit=1.2, up_early_return=1.2, loop_forms=1.2, unroll=1.5,
              up_do_while=1.0, case_order=2.0, split_expr=2.0, merge_expr=1.5, up_split_decl=1.0,
              up_ternary=1.2, up_chain_assign=1.2, post_increment=1.5, up_redundant_cast=0.3,
              t11_member_alias=0.3, t11_constref=0.3, t2_byref=0.5, t1_inplace=0.5)


class State:
    __slots__ = ('body', 'hash', 'v', 'key', 'flags', 'path', 'order', 'expanded', 'pending', 'sweep', 'exhausted',
                 'targets', 'unmade', 'start')

    def __init__(self, body, digest, v, flags, path, order):
        self.body, self.hash, self.v = body, digest, v
        self.key = metrics.key(v)
        self.flags, self.path, self.order = flags, path, order
        self.expanded, self.pending, self.exhausted = 0, None, False
        self.start = 0                       # the restart it descends from (Search.restart), 0 the first
        self.sweep = None         # candidates to score before any other (Search.sweep)
        self.targets = None       # body lines whose code differs from retail's (Search.targets)
        self.unmade = []          # mutators whose candidates are not made yet (Search.neighbours)


def fmt(v):
    if 'error' in v:
        return 'ERROR'
    if v.get('match'):
        return 'MATCH'
    code = ''
    if v.get('cdist') is not None and (v['cdist'], v.get('csem')) != (v['dist'], v['sem']):
        code = f" (code only: dist {v['cdist']} sem {v['csem']})"
    if v.get('jdist') is not None and v['jdist'] != v.get('cdist', v['dist']):
        code += f" (without moved jumps: {v['jdist']})"
    return f"lock {v['lock']} dist {v['dist']} sem {v['sem']}{code}"


def declaration_conflicts(addr, text):
    """What `xbx match --strict` adds to a matched unit's verdict (names.conflicts): every address the
    text declares otherwise than the matched units of the tree do. The unit of the tree at addr, which
    this text would replace, is left out of the index."""
    from .. import names
    project, compiler, _ = scorer.session()
    tree = scorer.tree_unit(addr)
    known = names.index(project, compiler, skip=[tree] if tree else [])
    verdict, _ = scorer.examine(addr, text, origin='search:declarations', keep=False)
    return names.conflicts(known, verdict, project)


def same_lines(body, a, b):
    """Whether every statement line of body occurs as often as in a or in b, or a count between:
    reverting one hunk of a moved statement (its removal or its insertion alone) doubles or loses
    it, and the text rules do not see that when the equivalence check cannot read the start."""
    def counts(t):
        return collections.Counter(' '.join(mutators.code(x).split()) for x in t.split('\n')
                                   if mutators.code(x).strip() not in ('', '{', '}'))
    n, ca, cb = counts(body), counts(a), counts(b)
    return all(min(ca[k], cb[k]) <= n[k] <= max(ca[k], cb[k]) for k in set(n) | set(ca) | set(cb))


def ledger_rates():
    """origin -> (tries, improvements over the parent) across every function."""
    q = '''select c.origin, count(*), sum(case when c.ok=1 and p.ok=1 and (c.match > p.match or c.dist < p.dist
           or (c.dist = p.dist and c.sem < p.sem) or (c.dist = p.dist and c.sem = p.sem and c.lock < p.lock))
           then 1 else 0 end) from variant c join variant p on p.va = c.va and p.hash = c.parent
           where c.origin like 'search:%' group by c.origin'''
    with ledger._lock:
        rows = ledger.db().execute(q).fetchall()
    return {o[len('search:'):]: (n, s or 0) for o, n, s in rows}


class Search:
    def __init__(self, addr, start=None, seconds=1200, beam=6, seed=0, only=None, log=print, also=(), ancestors=0,
                 pairs=None, stall=None):
        self.pairs = PAIRS if pairs is None else pairs
        self.stall = STALL if stall is None else stall      # 0: one mutation a candidate; never start again
        self.swept = None                           # the key of the best state swept so far
        self.starts, self.current = 0, 0            # restarts made; the one the beam is drawn from (0: all states)
        self.addr, self.seconds, self.width = addr, seconds, beam
        self.also, self.ancestors = list(also), ancestors
        self.project, compiler, _ = scorer.session()
        if not os.environ.get('XBX_TOOL_TIMEOUT'):   # a compile takes a second or two: a wedged one must not eat minutes
            compiler.timeout = min(compiler.timeout, SEARCH_TOOL_TIMEOUT)
        self.rng = random.Random(seed)
        self.say = log
        path = start or scorer.tree_unit(addr)
        if path is None:
            raise ValueError(f'no unit for {addr:08X} in the tree (give --start FILE)')
        self.text0 = scorer.read(path)
        self.body0 = mutators.body_of(self.text0, addr)       # ValueError when the unit has no func_XXXXXXXX
        folders = [os.path.dirname(os.path.abspath(path))] + scorer.unit_dirs(self.project) + list(self.project.includes)
        self.cx = mutators.Ctx(addr, self.text0, seed, folders)
        # what equiv may know of the unit's types: arrays (memset/memcpy extents) and declared types (sign tests)
        self.facts = self.cx.facts(self.body0, levers.arrays_of(self.cx))
        known = mutators.ALL + (steering.STEERING if mutators.FAKEMATCH else []) + levers.LEVERS
        self.mutators = [m for m in known if not only or m.__name__ in only]
        self.out = os.path.join(self.project.workdir(addr), 'search')
        os.makedirs(self.out, exist_ok=True)
        self.logf = open(os.path.join(self.out, 'log.txt'), 'a', encoding='utf-8')
        self.pool, self.seen = {}, set()
        self.compiled = 0                           # states admitted (some leave the pool)
        self.counter = itertools.count()
        self.tries = collections.Counter()
        self.wins = collections.Counter()
        self.errors = collections.Counter()
        self.passed = collections.Counter()       # candidates it let through
        self.refused = collections.Counter()      # candidates the equivalence check refused, per mutator
        self.per_round = 12                         # candidates compiled together (one cl.exe run)
        self.proven = {hash(self.body0)}            # hashes of the bodies shown to do what the start does
        self.verify = False                         # the start is read, but too slowly to check each candidate whole
        self.checked = True                         # whether the start can be read by equiv
        self.region = True                          # draw candidates in differing regions first
        self.compiles = 0
        self.written = 0
        self.deadline = 0                           # set by run(); 0: no time limit (neighbours, draw called alone)
        self.classes, self.hint_keys = [], set()
        self.conflicts = []                         # the best MATCH's declarations the tree has otherwise
        self.final = None                           # the state run() returns

    # ---------------------------------------------------------------- text
    def full(self, body):
        """The unit text with this body, and the helpers the body calls before its function."""
        text = mutators.splice(self.text0, self.addr, body)
        need = [n for n in mutators.HELPERS
                if f'{n}_{self.addr:08x}(' in body and f'{n}_{self.addr:08x}(' not in self.text0]
        need += [n for n in mutators.DECLARATIONS if re.search(r'\b%s\s*\(' % n, body) and not mutators.declares(self.cx, n)]
        return static_order.applied(mutators.with_helpers(text, self.addr, need))

    def tags(self, st):
        """Words after a MATCH that keep it from being taken as it is: UNCHECKED when the body differs
        from the start's and the equivalence check could not read the start (only the text rules held
        the candidates back), CONFLICT when it declares an address otherwise than the tree, UNLISTED when it
        uses a steering form the fakematch rule does not name (steering.unlisted)."""
        out = []
        if st.v.get('match') and not self.checked and hash(st.body) not in self.proven:
            out.append('UNCHECKED')
        if st.v.get('match') and self.conflicts and st is self.final:
            out.append('CONFLICT')
        if st.v.get('match') and steering.unlisted(st.body, self.body0):
            out.append('UNLISTED')
        return ''.join(' ' + t for t in out)

    def show(self, st):
        return fmt(st.v) + self.tags(st)

    def log(self, msg):
        self.say(msg)
        self.logf.write(time.strftime('%H:%M:%S ') + msg + '\n')
        self.logf.flush()

    # ---------------------------------------------------------------- weights
    def weights(self, start):
        try:
            verdict, _ = scorer.examine(self.addr, self.full(start.body), origin='search:start', keep=False)
            d = classify.diagnose(verdict, self.project.image.base, self.project.rows.get(self.addr))
            classes, keys = d['classes'], d['hint_keys']
        except Exception as e:  # noqa: BLE001
            classes, keys = [], set()
            self.log(f'diagnosis failed: {str(e)[-200:]}')
        rates = ledger_rates()
        n_all = sum(n for n, _ in rates.values())
        p = (sum(k for _, k in rates.values()) + 1) / (n_all + 50)   # overall improvement rate
        w = {}
        for m in self.mutators:
            n = m.__name__
            base = (0.5 if n.startswith('up_') else 1.0) * PRIORS.get(n, 1.0)
            for c in classes:
                base += mutators.CLASS_WEIGHTS.get(c, {}).get(n, 1) - 1
            for key, table in mutators.HINT_WEIGHTS.items():
                if key in keys:
                    base *= table.get(n, 1)
            tries, succ = rates.get(n, (0, 0))
            factor = min(3.0, max(0.5, (succ + 20 * p) / (tries + 20) / p))   # shrunk toward the mean
            w[n] = max(0.0, base) * factor
        self.classes, self.hint_keys = classes, keys
        return w

    # ---------------------------------------------------------------- evidence outside the body
    def outside_hint(self, start):
        """A HINT line when retail's evidence points outside the body (evidence.py, `xbx calls`): a callee
        one side calls and the other does not, a call set up in another order, or most of the
        difference within a few instructions of calls. A body rewrite does not fix those."""
        import contextlib, io
        from . import cli as wcli, evidence
        path = os.path.join(self.project.workdir(self.addr),
                            f'e{os.getpid()}' + (os.path.splitext(self.project.unit_glob)[1] or '.cpp'))
        with open(path, 'w', encoding='utf-8') as f:
            f.write(self.full(start.body))
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                verdict, v, rx, ry, ops = wcli._sides(self.addr, path)
        except (SystemExit, Exception):  # noqa: BLE001
            return None
        finally:
            os.remove(path)
        found = evidence.call_set(rx, ry, ops, is_code=wcli.code_target(self.project))
        differing = len(evidence.differing_retail(ops))    # what blame counts: retail's side, each once
        notes = []
        if found.pop(evidence.UNRESOLVED, None):
            notes.append('ours calls a symbol with no address (the problems name it): fix that first')
        for t, e in found.items():
            name = f'{t:08X}' if isinstance(t, int) else f'the indirect call {t}'
            if e['retail'] != e['ours']:
                notes.append(f'{name} called {e["retail"]}x by retail, {e["ours"]}x by ours')
            elif e['setup'] == 'order':
                notes.append(f'{name} set up in another order')
        blame = max((e['blame'] for e in found.values()), default=0)
        if differing >= NEAR_CALLS_MIN and blame * 2 >= differing and not notes:
            t = max(found, key=lambda k: found[k]['blame'])
            notes.append(f'{blame} of {differing} differing retail instructions are next to calls of '
                         + (f'{t:08X}' if isinstance(t, int) else f'the indirect call {t}'))
        if not notes:
            return None
        return ('the difference points outside the body (xbx calls / callsites ' + f'{self.addr:08X}): '
                + '; '.join(notes[:3]))

    # ---------------------------------------------------------------- scoring
    def score(self, items):
        """items: [(body, parent State, mutator, note)] -> [(item, text, v)], one compile at a time.
        A compile the toolchain gives up on comes back as an error and is not recorded."""
        out = []
        try:
            scorer.prefetch(self.addr, [self.full(it[0]) for it in items])
        except Exception as e:  # noqa: BLE001  (each is then compiled alone)
            self.log(f'   batch compile failed: {str(e)[-200:]}')
        for it in items:
            body, parent, mut, note = it
            text = self.full(body)
            v = scorer.score_text(self.addr, text, origin=f'search:{mut}', note=note[:300],
                                  parent=parent.hash if parent else None, keep=False)
            self.compiles += 1
            out.append((it, text, v))
        return out

    def admit(self, body, v, parent, note):
        _, flags = mutators.policy(body, self.body0, self.facts.parameters)
        st = State(body, scorer.digest(self.full(body)), v, flags, (parent.path if parent else []) + ([note] if note else []), next(self.counter))
        st.start = parent.start if parent else 0
        self.compiled += st.hash not in self.pool
        self.pool.setdefault(st.hash, st)
        return self.pool[st.hash]

    # ---------------------------------------------------------------- neighbours
    def targets(self, st):
        """Lines of st's body whose instructions are in a region that differs from retail
        (aligned listings, code before the switch tables), from the compiler's listing."""
        if st.targets is not None or not self.region:
            return st.targets or set()
        st.targets = set()
        try:
            from . import asm
            verdict, v = scorer.examine(self.addr, self.full(st.body), origin='search:start', keep=False)
            if 'error' in v or v.get('match'):
                return st.targets
            row = self.project.rows.get(self.addr)
            theirs = metrics.retail_bytes(verdict, row['_size'] if row else None)
            t_end = metrics._code_end(theirs, self.addr)
            data = asm.strip_pad(verdict.ours)
            o_end = metrics._ours_code_end(data, verdict.mask)
            x = asm.decode(theirs[:t_end], self.addr, floor=self.project.image.base)
            y = asm.ours(data[:o_end], {o for o in verdict.mask if o < o_end}, self.project.image.base)
            offs = set()
            for op, i1, i2, j1, j2 in metrics.aligned(x, y):
                if op == 'equal':
                    continue
                for j in range(j1, max(j2, j1 + 1)):
                    if y:
                        offs.add(y[min(j, len(y) - 1)].off)
            lm = scorer.line_map(self.addr, self.full(st.body))
            if not lm:
                return st.targets
            s0, _ = mutators.function_body(self.full(st.body), self.addr)
            first = self.full(st.body)[:s0].count('\n') + 1           # line (from 1) holding the body's opening brace
            for off in offs:
                cands = [l for o, l in lm if o <= off]
                if cands:
                    st.targets.add(cands[-1] - first)
        except Exception as e:  # noqa: BLE001
            self.log(f'   no region map: {str(e)[-160:]}')
        return st.targets

    @staticmethod
    def touches(a, b, targets):
        """Whether the lines that differ between bodies a and b (as line lists) meet a target line."""
        if not targets:
            return False
        n = min(len(a), len(b))
        p = 0
        while p < n and a[p] == b[p]:
            p += 1
        q = 0
        while q < n - p and a[-1 - q] == b[-1 - q]:
            q += 1
        return any(p - 2 <= t <= len(a) - q + 1 for t in targets)

    def late(self):
        """Whether run()'s time limit has passed."""
        return bool(self.deadline) and time.time() > self.deadline

    def neighbours(self, st):
        """st's candidates by mutator, all of them (draw makes one mutator's at a time)."""
        self.open(st)
        while st.unmade and not self.late():
            self.make(st, st.unmade[0])
        return st.pending

    def open(self, st):
        if st.pending is None:
            st.pending, st.unmade = {}, [m for m in self.mutators if self.w.get(m.__name__, 0) > 0]

    def make(self, st, m):
        """The candidates mutator m makes of st, put in its pending ones: on a long body all mutators together
        take many seconds, so each runs when it is first drawn."""
        st.unmade.remove(m)
        try:
            cands = m(st.body, self.cx)
        except Exception:  # noqa: BLE001  (text the model cannot read)
            cands = []
        keep = [(body, note) for body, note, _ in cands if body != st.body]
        self.rng.shuffle(keep)
        targets = self.targets(st)
        if targets and m.__name__ not in steering.ANYWHERE:     # candidates that change a line of a differing region are drawn first (pop takes the end)
            lines = st.body.split('\n')
            keep.sort(key=lambda bn: self.touches(lines, bn[0].split('\n'), targets))
        if keep:
            st.pending[m.__name__] = keep

    def same(self, body, near=None):
        """Whether equiv shows body to do what the start does, within CHECK_SECONDS and the search's time limit.
        near: the body it was made from. When that one is proven and the statements changed do the same on
        their own, nothing else of the function has to be read."""
        until = time.monotonic() + CHECK_SECONDS
        if self.deadline:
            until = min(until, time.monotonic() + self.deadline - time.time())
        if hash(near) in self.proven:
            try:
                if equiv.local_change(near, body, facts=self.facts, until=until):
                    self.proven.add(hash(body))
                    return True
            except Exception:  # noqa: BLE001  (not read, or out of time)
                pass
        if not self.checked:
            return False
        if equiv.equivalent(self.body0, body, facts=self.facts, until=until)[0] is not True:
            return False
        self.proven.add(hash(body))
        return True

    def sweep(self, st):
        """The steering candidates (and dropped parentheses) that change a line whose code differs, all of them, a
        mutator's turn at a time: few enough to score before drawing, and a match often needs one of them. Only for
        the start and for each state that beats the ones swept before."""
        if not mutators.FAKEMATCH or self.swept is not None and st.key >= self.swept:
            return []
        self.swept = st.key
        lines, targets = st.body.split('\n'), self.targets(st)
        rows = []
        for m in self.mutators:
            if m not in steering.STEERING and m is not mutators.drop_parens or not self.w.get(m.__name__, 0) > 0:
                continue
            try:
                cands = m(st.body, self.cx)
            except Exception:  # noqa: BLE001  (text the model cannot read)
                continue
            row = [(b, m.__name__, note) for b, note, _ in cands
                   if b != st.body and (not targets or self.touches(lines, b.split('\n'), targets))]
            self.rng.shuffle(row)
            rows.append(row)
        out = [c for turn in itertools.zip_longest(*rows) for c in turn if c]
        return out[:SWEEP][::-1]            # pop takes the end

    def draw(self, st):
        """A candidate of st not seen before, or None: st is then exhausted, unless the time
        limit passed (the candidates are checked one at a time, each against the limit)."""
        self.open(st)
        if st.sweep is None:
            st.sweep = self.sweep(st)
        while st.sweep and not self.late():
            body, name, note = st.sweep.pop()
            if self.fresh(body, st, name):
                return body, name, note
        pend, unmade = st.pending, {m.__name__: m for m in st.unmade}
        while pend or unmade:
            if self.late():
                return None
            names = list(pend) + list(unmade)
            name = self.rng.choices(names, [self.chance(n) for n in names])[0]
            if name in unmade:
                self.make(st, unmade.pop(name))
                continue
            body, note = pend[name].pop()
            if not pend[name]:
                del pend[name]
            if self.fresh(body, st, name):
                return body, name, note
        st.exhausted = True
        return None

    def differs(self, body):
        """Whether the check of a whole body, of a candidate that scores better than all before, refuses it."""
        if hash(body) in self.proven:
            return False
        until = min(time.monotonic() + FINAL_SECONDS, time.monotonic() + max(1.0, self.deadline - time.time()))
        same = equiv.equivalent(self.body0, body, facts=self.facts, until=until)[0]
        if same is True:
            self.proven.add(hash(body))
        return same is False

    def chance(self, name):
        """The weight a mutator is drawn with. One that keeps producing neutral moves gives way, and one whose
        candidates the equivalence check refuses is drawn as often as they pass."""
        passed, refused = self.passed[name], self.refused[name]
        return self.w[name] / (1 + self.tries[name] / 300) ** 0.5 * (passed + 2) / (passed + refused + 2)

    def fresh(self, body, st, name):
        """Whether a candidate made from st is to be scored: not seen before, within the text rules, and shown to do
        what the start does."""
        h = scorer.digest(self.full(body))
        if h in self.seen:
            return False
        self.seen.add(h)
        if mutators.policy(body, self.body0, self.facts.parameters)[0]:
            return False
        if not self.same(body, st.body) and self.checked:
            self.refused[name] += 1
            return False
        self.passed[name] += 1
        return True

    def beam(self):
        live = sorted(self.pool.values(), key=lambda s: (s.key, len(s.flags), len(s.path), s.order))
        beam = [s for s in live if not s.exhausted and (not self.current or s.start == self.current)][:self.width]
        if len(live) > POOL:
            self.pool = {s.hash: s for s in live[:POOL // 4] + beam}
        if sum(len(b) for s in live if s.pending for c in s.pending.values() for b, _ in c) > PENDING_BYTES:
            for s in live:
                if s not in beam:         # what was drawn is in `seen`: the rest can be made again
                    s.pending, s.unmade = None, []
        return beam

    def second(self, body, name, note):
        """A drawn candidate with one more mutation on it, for the matches two steps away whose first step alone
        looks worse than the start. The candidate itself when none is found quickly."""
        live = [m for m in self.mutators if self.w.get(m.__name__, 0) > 0]
        for m in self.rng.choices(live, [self.w[m.__name__] for m in live], k=2):
            if self.late():
                break
            try:
                cands = m(body, self.cx)
            except Exception:  # noqa: BLE001
                continue
            for new, more, _ in self.rng.sample(cands, min(len(cands), 3)):
                if new == body or mutators.policy(new, self.body0, self.facts.parameters)[0]:
                    continue
                h = scorer.digest(self.full(new))
                if h in self.seen or not self.same(new, body) and self.checked:
                    continue
                self.seen.add(h)
                self.seen.discard(scorer.digest(self.full(body)))       # it was not scored: others may make it
                return new, 'pair', f'{name}: {note}; {m.__name__}: {more}'
        return body, name, note

    def restart(self):
        """Draw from other states: every second time from all of them again, else from a few that differ from
        each other in what they score, taken anywhere in the better half of the pool."""
        self.starts += 1
        if self.current:
            self.current = 0
            return
        kinds = {}
        for s in sorted(self.pool.values(), key=lambda s: (s.key, s.order)):
            if not s.exhausted:
                kinds.setdefault(tuple(s.v.get(n) for n in NUMBERS), []).append(s)
        kinds = list(kinds.values())
        kinds = kinds[:max(self.width, len(kinds) // 2)]
        if not kinds:
            return
        self.current = self.starts
        for group in self.rng.sample(kinds, min(self.width, len(kinds))):
            self.rng.choice(group).start = self.current

    # ---------------------------------------------------------------- ablation
    def ablate(self, st):
        """Revert hunks of st against the start, kept reverted when no worse:
        first the groups of hunks that share a name the start lacks (a local and
        its uses), then each hunk alone; twice over."""
        a, best = self.body0.split('\n'), st
        names0 = set(re.findall(r'[A-Za-z_]\w*', self.body0))
        for _ in range(2):
            changed = False
            b = best.body.split('\n')
            ops = [o for o in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if o[0] != 'equal']
            if len(ops) <= 1:
                return best
            groups = collections.defaultdict(set)
            for k, o in enumerate(ops):
                for n in set(re.findall(r'[A-Za-z_]\w*', '\n'.join(b[o[3]:o[4]]))) - names0:
                    groups[n].add(k)
            trials = sorted({frozenset(g) for g in groups.values() if 1 < len(g) < len(ops)}, key=len, reverse=True)
            trials += [frozenset([k]) for k in range(len(ops))][:24]
            for group in trials:
                if time.time() > self.deadline:
                    return best
                spans = {ops[k][1:3] for k in group}
                b = best.body.split('\n')
                cur = [o for o in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if o[0] != 'equal']
                sel = [o for o in cur if o[1:3] in spans]
                if len(sel) != len(spans) or len(cur) <= len(sel):
                    continue
                for _, i1, i2, j1, j2 in sorted(sel, key=lambda o: -o[3]):
                    b = b[:j1] + a[i1:i2] + b[j2:]
                body = '\n'.join(b)
                if mutators.policy(body, self.body0, self.facts.parameters)[0]:
                    continue
                if not same_lines(body, self.body0, best.body):
                    continue        # half of a move: a statement lost or doubled
                if not self.same(body, best.body) and self.checked:
                    continue
                self.seen.add(scorer.digest(self.full(body)))
                what = ', '.join(f'{i1}-{i2}' for _, i1, i2, _, _ in sel)
                [(_, text, v)] = self.score([(body, best, 'ablate', f'revert start lines {what}')])
                if 'error' in v or metrics.key(v) > best.key:
                    continue
                best = self.admit(body, v, best, f'ablated: start lines {what} restored')
                changed = True
            if not changed:
                break
        return best

    # ---------------------------------------------------------------- output
    def write(self, st, start, kind=None):
        clean = not st.flags or st.v.get('match')
        self.written += 1
        ext = os.path.splitext(self.project.unit_glob)[1] or '.cpp'
        name = f'{kind or ("best" if clean else "flag")}_{self.written:04d}{ext}'
        path = os.path.join(self.out, name)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(self.full(st.body))
        ledger.set_path(self.addr, st.hash, path)
        diff = [l.rstrip('\n') for l in difflib.unified_diff(self.body0.splitlines(True), st.body.splitlines(True), n=0)
                if not l.startswith(('---', '+++'))]
        self.log(f'{name}: {self.show(st)} (start {fmt(start.v)}) after {self.compiles} candidates'
                 + (f'  FLAGS {"; ".join(st.flags)}' if st.flags else ''))
        for p in st.path:
            self.log(f'    step: {p}')
        for l in diff[:40]:
            self.log(f'    {l}')
        return path

    def check_match(self, best):
        """Sets self.final; for a MATCH, logs what keeps it from being used as it is (tags)."""
        self.final = best
        if not best.v.get('match'):
            return
        try:
            self.conflicts = declaration_conflicts(self.addr, self.full(best.body))
        except Exception as e:  # noqa: BLE001
            self.log(f'   the declaration check failed ({type(e).__name__} {str(e)[:120]}): run xbx match --strict')
        for c in self.conflicts:
            self.log('   CONFLICT: ' + c)
        for form in steering.unlisted(best.body, self.body0):
            self.log(f'   UNLISTED: {form} is not on the owner\'s fakematch list by name: report this match to the '
                     'coordinator before opening a PR')
        if not self.checked and hash(best.body) not in self.proven:
            same, why = equiv.equivalent(self.body0, best.body, facts=self.facts, until=time.monotonic() + FINAL_SECONDS)
            if same is True:            # the start was only too slow to check every candidate against
                self.proven.add(hash(best.body))
                return
            if same is False:
                self.log(f'   not equivalent to the start: {why}')
            self.log('   UNCHECKED: the equivalence check could not read the start; read the MATCH against the '
                     'start before using it')

    # ---------------------------------------------------------------- main loop
    def begin(self):
        """Scores the start (as written, then with its block braces on their own
        lines, which is the body the search works on when both score the same)."""
        [(_, text, v)] = self.score([(self.body0, None, 'start', 'start')])
        if 'error' in v:
            self.log(f'{self.addr:08X}: the start does not compile: {v["error"][-400:]}')
            return None
        norm = mutators.allman(self.body0)
        if norm != self.body0:
            [(_, text2, v2)] = self.score([(norm, None, 'start', 'start, braces on their own lines')])
            if 'error' not in v2 and all(v2[k] == v[k] for k in NUMBERS):
                self.body0, text, v = norm, text2, v2
                self.proven = {hash(norm)}
            else:
                self.log('   the start scores differently with its braces on their own lines; searching it as written')
        return self.admit(self.body0, v, None, '')

    def other_starts(self):
        """More starting points for the beam: the files given with --also and the best --ancestors
        variants of the ledger that have a file, each kept when the text outside the body is the
        start's, it passes legal.py against the start and equiv.py finds it equivalent to it."""
        texts = []
        for p in self.also:
            try:
                texts.append((scorer.read(p), os.path.basename(p)))
            except OSError:
                pass
        if self.ancestors:
            from . import ledger
            for row in ledger.history(self.addr, self.ancestors * 4):
                p = row[8]
                if p and os.path.exists(p) and len(texts) < len(self.also) + self.ancestors:
                    texts.append((scorer.read(p), f'ledger {os.path.basename(p)}'))
        s0, e0 = mutators.function_body(self.text0, self.addr)
        outside = self.text0[:s0] + self.text0[e0:]
        items = []
        for text, name in texts:
            try:
                s1, e1 = mutators.function_body(text, self.addr)
            except ValueError:
                continue
            body = mutators.allman(text[s1:e1]) if self.body0 == mutators.allman(self.body0) else text[s1:e1]
            if text[:s1] + text[e1:] != outside or body == self.body0:
                continue
            if mutators.policy(body, self.body0, self.facts.parameters)[0]:
                self.log(f'   other start {name}: refused by the text rules')
                continue
            if self.checked and not self.same(body):
                self.log(f'   other start {name}: not equivalent to the start')
                continue
            items.append((body, None, 'start', name))
        out = []
        for (body, _, _, name), text, v in (self.score(items) if items else []):
            if 'error' in v:
                continue
            st = self.admit(body, v, None, f'other start: {name}')
            self.seen.add(st.hash)
            self.log(f'   other start {name}: {fmt(v)}')
            out.append(st)
        return out

    def run(self):
        t0 = time.time()
        self.deadline = t0 + self.seconds
        start = self.begin()
        if start is None:
            return None
        if start.v.get('match'):
            self.log(f'{self.addr:08X}: the start is already a MATCH')
            self.check_match(start)
            return start
        if start.v['dist'] == 0 and start.v['lock'] == 0:
            self.log(f'{self.addr:08X}: the code already equals retail up to address fields; what is left is not a '
                     'matter of how the body is written:')
            for p in start.v.get('problems') or ():
                self.log(f'    ! {p}')
            return start
        self.w = self.weights(start)
        try:
            spent = time.process_time()
            equiv.summary(self.body0, facts=self.facts, until=time.monotonic() + CHECK_SECONDS)
            spent = time.process_time() - spent
            if spent > SLOW_START:
                self.checked, self.verify = False, True
                self.log(f'   one check of the whole body takes {spent:.1f} s: candidates are checked where they differ '
                         'from the one they are made from, and the whole body of each that scores better')
        except Exception as e:  # noqa: BLE001
            self.checked, self.verify = False, isinstance(e, equiv.OutOfTime)
            self.log(f'   the equivalence check cannot read the start ({type(e).__name__} {str(e)[:80]}): '
                     'candidates are checked by the text rules only')
        self.log(f'== search {self.addr:08X} start {fmt(start.v)} classes {" ".join(self.classes)}; '
                 f'{len(self.mutators)} mutators, beam {self.width}, {self.seconds:.0f}s')
        hint = self.outside_hint(start)
        if hint:
            self.log('   HINT: ' + hint)
        top = sorted(self.w.items(), key=lambda kv: -kv[1])[:8]
        self.log('   weights: ' + ' '.join(f'{n}={x:.2f}' for n, x in top))
        best = flagged = lowest = start
        self.seen.add(start.hash)
        for st in self.other_starts():
            if st.key < best.key and not st.flags:
                best = st
                self.write(st, start)
        gained, near = self.compiles, {}             # when a gain was last made; the best key of each restart
        while time.time() < self.deadline and not best.v.get('match'):
            if self.stall and self.compiles - gained >= self.stall:
                self.restart()
                gained = self.compiles
            beam = self.beam()
            if not beam and self.current:
                self.restart()
                continue
            if not beam:
                self.log('   neighbourhood exhausted')
                break
            items = []
            ranks = [1.0 / (1 + r) / (1 + s.expanded / 40) for r, s in enumerate(beam)]
            for _ in range(self.per_round):
                if self.late():
                    break
                for _ in range(len(beam) + 2):
                    live = [(s, w) for s, w in zip(beam, ranks) if not s.exhausted]
                    if not live:
                        break
                    st = self.rng.choices([s for s, _ in live], [w for _, w in live])[0]
                    swept = bool(st.sweep)
                    got = self.draw(st)
                    if got and self.pairs and not swept and not st.sweep and self.rng.random() < self.pairs:
                        got = self.second(*got)
                    if got:
                        st.expanded += 1
                        items.append((got[0], st, got[1], got[2]))
                        break
            if not items or self.late():
                continue            # what was drawn after the time limit is not compiled
            for (body, parent, mut, note), text, v in self.score(items):
                self.tries[mut] += 1
                if 'error' in v:
                    self.errors[mut] += 1
                    continue
                st = self.admit(body, v, parent, f'{mut}: {note}')
                if self.verify and st.key < best.key and self.differs(st.body):
                    self.pool.pop(st.hash, None)
                    self.refused[mut] += 1
                    continue
                if st.key < parent.key:
                    self.wins[mut] += 1
                if st.start not in near or st.key < near[st.start]:
                    near[st.start] = st.key
                    gained = self.compiles
                if not st.flags and st.v['lock'] < lowest.v['lock'] and st.key >= best.key:
                    lowest = st     # the lockstep count, even when dist is not the best
                    self.write(st, start, 'lock')
                if st.key < best.key and st.key < flagged.key or (not st.flags and st.key < best.key):
                    a = self.ablate(st)
                    if not a.flags or a.v.get('match'):
                        if a.key < best.key:
                            best = a
                            if a.v.get('lock', 0) < lowest.v['lock']:
                                lowest = a
                            self.write(a, start)
                    elif a.key < flagged.key and a.key < best.key:
                        flagged = a
                        self.write(a, start)
        self.check_match(best)
        self.log(f'== done {self.addr:08X}: start {fmt(start.v)} -> best {self.show(best)} in {time.time() - t0:.0f}s, '
                 f'{self.compiles} candidates scored (ledger hits included), {self.compiled} distinct states that compiled')
        if self.starts:
            self.log(f'   started again {self.starts} times after {self.stall} candidates without a gain')
        self.log('   per mutator (tried/compile errors/improved the parent): ' + ' '.join(
            f'{n}={self.tries[n]}/{self.errors[n]}/{self.wins[n]}' for n in sorted(self.tries, key=lambda n: -self.tries[n])))
        if self.refused:
            self.log('   refused as not equivalent to the start: ' + ' '.join(
                f'{n}={k}' for n, k in self.refused.most_common()))
        return best
