"""The beam search and the command line's formatting, with the compiler
replaced by a scoring function over the text. No game file, no compiler."""
import difflib
import os
import re
import struct
import time
import types

import pytest

from xbx.workbench import cli, ledger, mutators, scorer, search, steering

ADDR = 0x11070
BASE = 0x11070

UNIT = '''struct Node {
    Node *next;
    unsigned int flags;
    Node *child;
    void func_00011070();
};

void func_001BA8A0();

void Node::func_00011070() {
    for (Node *node = this; node; node = node->next) {
        if (!(node->flags & 0x80000000)) {
            func_001BA8A0();
            if (node->child) {
                node->child->func_00011070();
            }
        }
    }
}
'''

RETAIL = bytes.fromhex('568bf185f67405') + b'\xe8' + struct.pack('<i', 0x1BA8A0 - (BASE + 12)) + bytes.fromhex('5ec3')
OURS = bytes.fromhex('568bf185f67c05e8000000005ec3')


def step(body, mutator, note):
    """The body a mutator makes for the candidate with this note."""
    cx = mutators.Ctx(ADDR, UNIT)
    return next(b for b, n, _ in mutator(body, cx) if n == note)


@pytest.fixture
def bench(tmp_path, monkeypatch):
    """A project of one unit whose "compiler" scores a text by how many lines
    of its function body differ from a target two rewrites away from the start."""
    start = mutators.allman(mutators.body_of(UNIT, ADDR))
    target = step(step(start, mutators.loop_forms, 'for loop as while'),
                  mutators.t2_byref, 'node->flags read through a reference helper')
    unit = tmp_path / 'src' / 'func_00011070.cpp'
    unit.parent.mkdir()
    unit.write_text(UNIT)
    project = types.SimpleNamespace(
        workdir=lambda addr: str(tmp_path / 'out' / f'{addr:08x}'), unit_glob='func_*.cpp', includes=[],
        matched_dir=str(unit.parent), nonmatching_dir=str(tmp_path / 'none'),
        image=types.SimpleNamespace(base=0x10000), rows={ADDR: dict(_size=len(RETAIL), conv='', owner='game')})
    compiler = types.SimpleNamespace(timeout=120)
    scored = []

    def vector(text):
        body = mutators.body_of(text, ADDR)
        if 'value_00011070(' in body and 'value_00011070(T const &member)' not in text:
            return dict(error='x.cpp(1) : error C2065: value_00011070 : undeclared identifier',
                        problems=['does not compile'])
        a, b = mutators.allman(body).split('\n'), target.split('\n')
        n = sum(max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in
                difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op != 'equal')
        if n == 0:
            return dict(match=1, lock=0, dist=0, sem=0, frame=0, first=-1, problems=[])
        return dict(match=0, lock=n, dist=n, sem=n, frame=0, first=4, problems=['code differs'])

    def score_text(addr, text, origin='manual', note='', parent=None, keep=True):
        h = scorer.digest(text)
        v = ledger.get(addr, h)
        if v is None:
            v = vector(text)
            scored.append((origin, note))
            ledger.put(addr, h, v, parent, origin, note)
        return v

    def examine(addr, text, origin='manual', note='', keep=True):
        verdict = types.SimpleNamespace(ok=False, addr=addr, ours=OURS, mask=frozenset(range(8, 12)), retail=RETAIL,
                                        first=5, defines='?func_00011070@Node@@QAEXXZ', problems=['code differs'])
        return verdict, vector(text)

    monkeypatch.setattr(scorer, 'session', lambda: (project, compiler, None))
    monkeypatch.setattr(scorer, 'salt', lambda: 'test\n')
    monkeypatch.setattr(scorer, 'tree_unit', lambda addr: str(unit) if addr == ADDR else None)
    monkeypatch.setattr(scorer, 'score_text', score_text)
    monkeypatch.setattr(scorer, 'examine', examine)
    monkeypatch.setattr(search, 'declaration_conflicts', lambda addr, text: [])
    monkeypatch.delenv('XBX_TOOL_TIMEOUT', raising=False)
    ledger.use(str(tmp_path / 'out' / 'xbx.db'))
    yield types.SimpleNamespace(project=project, compiler=compiler, target=target, start=start, scored=scored,
                                unit=str(unit), out=tmp_path / 'out' / f'{ADDR:08x}' / 'search')
    ledger.use(None)


def test_search_reaches_a_match_two_rewrites_away_and_writes_it(bench):
    lines = []
    s = search.Search(ADDR, seconds=60, beam=4, seed=1, only={'loop_forms', 't2_byref', 't11_constref'},
                      log=lines.append)
    best = s.run()
    assert best.v['match'] == 1
    assert best.body == bench.target
    # the result is a whole unit: the start's text around the new body, the helper it calls before the function
    assert s.full(best.body).startswith(UNIT[:UNIT.index('void Node::func_00011070()')])
    assert s.full(best.body).index('value_00011070(T const &member)') < s.full(best.body).index('void Node::func_00011070()')
    assert mutators.body_of(s.full(best.body), ADDR) == bench.target
    # written, logged and recorded
    written = sorted(p.name for p in bench.out.iterdir())
    assert written[-1] == 'log.txt' and written[0].startswith('best_0001') and len(written) >= 2
    last = sorted(bench.out.glob('best_*.cpp'))[-1]
    assert last.read_text() == s.full(best.body)
    assert any(l.startswith('== search 00011070 start lock') and 'classes semantic' in l for l in lines)
    assert any(l.startswith('== done 00011070') and '-> best MATCH' in l for l in lines)
    assert (bench.out / 'log.txt').read_text().count('\n') == len(lines)
    rows = ledger.history(ADDR)
    assert rows[0][3] == 1 and rows[0][8] == str(last)          # the match, with the file that holds it
    assert rows[0][1].startswith('search:')
    assert bench.compiler.timeout == search.SEARCH_TOOL_TIMEOUT   # a wedged compile may not eat the time limit


def test_a_match_with_a_form_the_rule_does_not_name_is_unlisted(bench, monkeypatch):
    monkeypatch.setattr(search.steering, 'unlisted', lambda body, start: ['a float copied through its bits'] if body != start else [])
    lines = []
    s = search.Search(ADDR, seconds=60, beam=4, seed=1, only={'loop_forms', 't2_byref', 't11_constref'}, log=lines.append)
    assert s.run().v['match'] == 1
    assert any('-> best MATCH UNLISTED in' in l for l in lines)
    assert any(l.strip().startswith('UNLISTED: a float copied through its bits') and 'report this match' in l for l in lines)
    assert cli.search_result('\n'.join(lines))['best'] == 'MATCH UNLISTED'


def test_a_match_the_equivalence_check_could_not_read_is_unchecked(bench, monkeypatch):
    real = search.equiv.summary
    def summary(body, types=(), facts=None, until=None):
        if body == bench.start:
            raise search.equiv.Unsupported("trailing ['new', '(', '0x6c']")
        return real(body, types, facts, until)
    monkeypatch.setattr(search.equiv, 'local_change', lambda *args, **how: False)
    monkeypatch.setattr(search.equiv, 'summary', summary)
    lines = []
    s = search.Search(ADDR, seconds=60, beam=4, seed=1, only={'loop_forms', 't2_byref', 't11_constref'},
                      log=lines.append)
    best = s.run()
    assert best.v['match'] == 1 and not s.checked
    assert any(l.startswith('== done 00011070') and '-> best MATCH UNCHECKED in' in l for l in lines)
    assert any(l.startswith('best_') and ': MATCH UNCHECKED (start' in l for l in lines)
    assert any(l.strip().startswith('UNCHECKED:') for l in lines)
    r = cli.search_result('\n'.join(lines))
    assert r['best'] == 'MATCH UNCHECKED' and r['file'].startswith('best_')


def test_a_match_that_declares_an_address_otherwise_is_a_conflict(bench, monkeypatch):
    clash = '0x20c3ac is declared as ?data_0020C3AC@@3PAHA here and as ?data_0020C3AC@@3PAIA in src/funcs/x.cpp'
    seen = []
    monkeypatch.setattr(search, 'declaration_conflicts', lambda addr, text: seen.append(text) or [clash])
    lines = []
    s = search.Search(ADDR, seconds=60, beam=4, seed=1, only={'loop_forms', 't2_byref', 't11_constref'},
                      log=lines.append)
    best = s.run()
    assert best.v['match'] == 1 and seen == [s.full(best.body)]
    assert any(l.startswith('== done 00011070') and '-> best MATCH CONFLICT in' in l for l in lines)
    r = cli.search_result('\n'.join(lines))
    assert r['best'] == 'MATCH CONFLICT' and r['conflicts'] == [clash]


def test_search_result_reads_a_start_that_already_matches():
    r = cli.search_result('0003E230: the start is already a MATCH\n   CONFLICT: 0x1 is declared as a here\n')
    assert r['best'] == 'MATCH CONFLICT' and r['conflicts'] == ['0x1 is declared as a here']
    r = cli.search_result('error: no unit\n')
    assert r['best'] is None and r['note'] == 'error: no unit'


def test_search_all_lines_take_extra_start_files():
    assert cli.list_line('0003E230') == (0x3E230, None, [])
    assert cli.list_line('3E230 a.cpp') == (0x3E230, 'a.cpp', [])
    assert cli.list_line('3E230 a.cpp b.cpp c.cpp') == (0x3E230, 'a.cpp', ['b.cpp', 'c.cpp'])


def test_search_works_on_the_body_with_its_braces_on_their_own_lines(bench):
    s = search.Search(ADDR, seconds=60, beam=2, seed=0, only={'loop_forms'}, log=lambda l: None)
    s.run()
    assert s.body0 == bench.start != mutators.body_of(UNIT, ADDR)
    assert ('search:start', 'start') in bench.scored
    assert ('search:start', 'start, braces on their own lines') in bench.scored


def test_search_learns_mutator_rates_from_the_ledger(bench):
    search.Search(ADDR, seconds=60, beam=4, seed=1, only={'loop_forms', 't2_byref'}, log=lambda l: None).run()
    rates = search.ledger_rates()
    assert set(rates) <= {'loop_forms', 't2_byref', 'ablate', 'start', 'pair'}
    assert rates['loop_forms'][0] >= 1 and rates['loop_forms'][1] >= 1      # tried, and improved its parent
    # a second search starts from the ledger: nothing it already scored is scored again
    before = len(bench.scored)
    again = search.Search(ADDR, seconds=60, beam=4, seed=1, only={'loop_forms', 't2_byref'}, log=lambda l: None)
    assert again.run().v['match'] == 1
    assert len(bench.scored) == before
    assert again.w['loop_forms'] > 0


def test_search_stops_where_the_body_is_not_what_differs(bench, monkeypatch):
    same = dict(match=0, lock=0, dist=0, sem=0, frame=0, first=8, problems=['func_001BA8A0 is 0x1ba8a0, retail refers to 0x1ba8b0'])
    monkeypatch.setattr(scorer, 'score_text', lambda *a, **k: dict(same))
    lines = []
    best = search.Search(ADDR, seconds=60, log=lines.append).run()
    assert best.v['match'] == 0
    assert any('equals retail up to address fields' in l for l in lines)
    assert any(l.strip().startswith('! func_001BA8A0 is') for l in lines)
    assert not list(bench.out.glob('*.cpp'))


@pytest.fixture
def clock(monkeypatch):
    """search.py's clock, moved on by hand: a slow step is one that moves it."""
    now = [1000.0]
    monkeypatch.setattr(search, 'time', types.SimpleNamespace(time=lambda: now[0], monotonic=time.monotonic, process_time=time.process_time, strftime=lambda f: '00:00:00 '))
    return now


def slow(fn, now, seconds):
    def run(body, cx):
        now[0] += seconds
        return fn(body, cx)
    run.__name__ = fn.__name__
    return run


def test_the_time_limit_holds_while_the_first_round_s_candidates_are_made(bench, clock):
    # 836F0 (2,137 B): one mutator took minutes over the start's body and the search ran 7.5 min past
    # a 170 s limit with nothing scored. The limit is checked between mutators and between candidates.
    lines = []
    s = search.Search(ADDR, seconds=170, beam=4, seed=1, only={'loop_forms', 't2_byref', 't11_constref'},
                      log=lines.append)
    s.mutators = [slow(m, clock, 100) for m in s.mutators]
    t0 = clock[0]
    best = s.run()
    assert clock[0] - t0 == 200                  # two mutators made their candidates, the third was not started
    assert best.body == s.body0 and not best.v['match']
    assert [o for o, _ in bench.scored] == ['search:start', 'search:start']   # as written, braces on their own lines
    assert any(l.startswith('== done 00011070') for l in lines)
    assert not any('neighbourhood exhausted' in l for l in lines)   # cut short, not exhausted


def test_the_time_limit_is_checked_between_the_candidates_of_a_round(bench, clock, monkeypatch):
    checks = []
    real = search.equiv.equivalent

    def equivalent(a, b, **how):                 # a slow equivalence check, as on a long body
        checks.append(b)
        clock[0] += 30
        return real(a, b, **how)
    monkeypatch.setattr(search.equiv, 'equivalent', equivalent)
    monkeypatch.setattr(search.equiv, 'local_change', lambda *args, **how: False)
    s = search.Search(ADDR, seconds=100, beam=4, seed=1, only={'loop_forms', 't2_byref', 't11_constref'},
                      log=lambda l: None)
    s.run()
    assert 1 <= len(checks) <= 4                 # 100 s at 30 s a candidate, not the round's 12
    assert [o for o, _ in bench.scored] == ['search:start', 'search:start']   # drawn after the limit: not compiled


def test_without_a_time_limit_the_candidates_are_all_made(bench):
    s = search.Search(ADDR, seconds=60, beam=4, seed=1, only={'loop_forms', 't2_byref'}, log=lambda l: None)
    s.w = {m.__name__: 1.0 for m in s.mutators}
    st = s.begin()
    assert s.deadline == 0 and set(s.neighbours(st)) == {'loop_forms', 't2_byref'} and not st.unmade


def test_search_needs_a_unit_with_the_function(bench, tmp_path):
    with pytest.raises(ValueError):
        search.Search(0x12340)                                   # no unit in the tree
    other = tmp_path / 'other.cpp'
    other.write_text('void func_00099990()\n{\n}\n')
    with pytest.raises(ValueError):
        search.Search(ADDR, start=str(other))                    # a unit without func_00011070


# ------------------------------------------------------------------ the command line's formatting

def test_fmt():
    assert cli.fmt(dict(match=1, lock=0, dist=0, sem=0, frame=0, first=-1)) == 'MATCH'
    assert cli.fmt(dict(match=0, lock=21, dist=8, sem=10, frame=-4, first=3)) == \
        'lock   21  dist    8  sem  10  frame -4  first +0x3'
    assert cli.fmt(dict(match=0, lock=0, dist=0, sem=0, frame=0, first=-1)).endswith('first -')
    error = ('cl.exe failed (2):\nv_1.cpp\n'
             'Z:\\home\\someone\\project\\build\\xbx\\00011070\\v_1.cpp(19) : error C2065: \'x\' : undeclared identifier\n')
    assert cli.fmt(dict(error=error)) == "ERROR v_1.cpp(19) : error C2065: 'x' : undeclared identifier"
    assert cli.fmt(dict(error='cl.exe gave no result in 120s, 3 times')) == 'ERROR cl.exe gave no result in 120s, 3 times'


def test_why_lists_problems_or_the_compiler_s_messages():
    assert cli.why(dict(match=1)) == []
    assert cli.why(dict(match=0, problems=['a', 'b'])) == ['    ! a', '    ! b']
    assert cli.why(dict(error='one\ntwo', problems=['does not compile']), '  ') == ['    one', '    two']
    assert cli.why(dict(error='no code', problems=['the object defines no function'])) == \
        ['    ! the object defines no function']


def test_variants_are_separated_by_a_line_of_equals_signs():
    text = 'int a;\n=====\nint b = 1 == 2;\n==========   \nint c;\n'
    assert [v.strip() for v in cli.SEPARATOR.split(text)] == ['int a;', 'int b = 1 == 2;', 'int c;']


def test_arguments():
    p = cli.parser()
    a = p.parse_args(['score', '0x11070', 'a.cpp', 'b.cpp'])
    assert (a.cmd, a.addr, a.files) == ('score', 0x11070, ['a.cpp', 'b.cpp'])
    assert p.parse_args(['diff', '00011070']).file is None
    a = p.parse_args(['try', '11070', 'v.txt', '--start', 'base.cpp'])
    assert (a.addr, a.files, a.start) == (0x11070, ['v.txt'], 'base.cpp')
    a = p.parse_args(['triage', '--owner', 'game'])
    assert (a.items, a.owner) == ([], 'game')
    a = p.parse_args(['search', '11070', '--time-limit', '30', '--beam', '2'])
    assert (a.addr, a.time_limit, a.beam, a.start) == (0x11070, 30.0, 2, None)
    with pytest.raises(SystemExit):
        p.parse_args(['score', 'not-hex'])


def test_show_keeps_paths_outside_the_current_directory_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'sub').mkdir()
    assert cli.show(str(tmp_path / 'sub' / 'a.cpp')) == os.path.join('sub', 'a.cpp')
    assert cli.show('/somewhere/else/a.cpp') == '/somewhere/else/a.cpp'


def test_function_span_through_sym_lines():
    """Units whose function is a constructor, destructor or override have no func_ name: the
    workbench finds them through the /* sym: */ line that gives them the unit's address."""
    from xbx.workbench import permute_lib as pl
    dtor = ('/* sym: ??1Thing@@UAE@XZ = 0x000728C0 */\n'
            'struct Thing { virtual ~Thing(); };\nThing::~Thing()\n{\n    x = 1;\n}\n')
    ctor = ('/* sym: ??0Thing@@QAE@XZ = 0x00012100 */\n'
            'struct Thing { Thing(); };\nThing::Thing()\n{\n    y = 2;\n}\n')
    ovr = ('/* sym: ?func_00011C90@Thing@@UAEXXZ = 0x000728D0 */\n'
           'struct Thing { virtual void func_00011C90(); };\nvoid Thing::func_00011C90()\n{\n    z = 3;\n}\n')
    for text, addr, body in ((dtor, 0x728c0, 'x = 1;'), (ctor, 0x12100, 'y = 2;'), (ovr, 0x728d0, 'z = 3;')):
        s, e = pl.function_body(text, addr)
        assert text[s:e].strip() == body


def test_function_span_for_operators():
    from xbx.workbench import permute_lib as pl
    member = ('/* sym: ??4Thing@@QAEAAU0@ABU0@@Z = 0x0016AAD0 */\n'
              'struct Thing { Thing &operator=(const Thing &); int a; };\n'
              'Thing &Thing::operator=(const Thing &o)\n{\n    a = o.a;\n    return *this;\n}\n')
    free = ('/* sym: ??8@YA_NABU_GUID@@0@Z = 0x0015FA30 */\n'
            'bool operator==(const _GUID &a, const _GUID &b)\n{\n    return memcmp(&a, &b, 16) == 0;\n}\n')
    s, e = pl.function_body(member, 0x16aad0)
    assert member[s:e].strip().startswith('a = o.a;')
    s, e = pl.function_body(free, 0x15fa30)
    assert 'memcmp' in free[s:e]


def test_function_span_for_a_constructor_with_initializers():
    from xbx.workbench import permute_lib as pl
    text = ('/* sym: ??0Thing@@QAE@PAUNode@@H@Z = 0x000C3860 */\n'
            'struct Node { Node(Node *, int); };\nstruct Thing : Node { Thing(Node *, int); int a; };\n'
            'Thing::Thing(Node *owner, int id)\n    : Node(owner, id), a(0)\n{\n    a = 2;\n}\n')
    s, e = pl.function_body(text, 0xc3860)
    assert text[s:e].strip() == 'a = 2;'
    # a ternary's colon after a call is not an initializer list
    assert pl._definition_brace('f(x) : y;', 1) is None


def test_ablation_does_not_split_a_moved_statement():
    # round 58, 0x9E910 (start unreadable by equiv): a move of func_0009D990() was ablated by restoring its
    # old line alone, which called it twice; a hunk revert must leave each line counted as in start or parent
    start = 'int a = f();\ng();\nint b = h();\nreturn a + b;'
    moved = 'int a = f();\nint b = h();\ng();\nreturn a + b;'
    doubled = 'int a = f();\ng();\nint b = h();\ng();\nreturn a + b;'
    lost = 'int a = f();\nint b = h();\nreturn a + b;'
    assert search.same_lines(start, start, moved)
    assert search.same_lines(moved, start, moved)
    assert not search.same_lines(doubled, start, moved)
    assert not search.same_lines(lost, start, moved)
    # a rewrite of a line and its revert are both fine
    split = 'int a = f();\ng();\nint b = h();\nint r = a;\nr += b;\nreturn r;'
    assert search.same_lines(start, start, split) and search.same_lines(split, start, split)


def test_a_start_too_slow_to_check_is_searched_unchecked_and_its_match_is_checked_at_the_end(bench, monkeypatch):
    # jsrf 28C60: one check took 14 s, so a search compared a handful of candidates in all
    real = search.equiv.summary

    def summary(body, types=(), facts=None, until=None):
        if until is not None and until < time.monotonic() + search.CHECK_SECONDS + 1:
            raise search.equiv.OutOfTime('time limit')
        return real(body, types, facts, until)
    monkeypatch.setattr(search.equiv, 'summary', summary)
    lines = []
    s = search.Search(ADDR, seconds=60, beam=4, seed=1, only={'loop_forms', 't2_byref', 't11_constref'}, log=lines.append)
    best = s.run()
    assert best.v['match'] == 1 and not s.checked and hash(best.body) in s.proven
    assert any('cannot read the start (OutOfTime' in l for l in lines)
    assert any('-> best MATCH in' in l for l in lines)


def test_a_search_keeps_a_bounded_number_of_states_and_candidates(bench, monkeypatch):
    monkeypatch.setattr(search, 'POOL', 20)
    monkeypatch.setattr(search, 'PENDING_BYTES', 1000)
    s = search.Search(ADDR, seconds=60, beam=2, seed=1, only={'loop_forms', 't2_byref'}, log=lambda l: None)
    s.w = {m.__name__: 1.0 for m in s.mutators}
    st = s.begin()
    v = dict(st.v)
    states = [st] + [s.admit(st.body + f'// {n}\n', dict(v, dist=v['dist'] + n), st, '') for n in range(1, 60)]
    for x in states:
        s.neighbours(x)
    kept = s.beam()
    assert kept == states[:2] and len(s.pool) == 5
    assert all(x.pending for x in kept) and all(x.pending is None for x in states[2:5])
    assert s.neighbours(states[5])                # made again when it comes back


THREE = {'loop_forms', 't2_byref', 't11_constref'}


def test_pairs_put_two_mutations_on_a_candidate_before_it_is_scored(bench):
    s = search.Search(ADDR, seconds=60, beam=4, seed=1, only=THREE, log=lambda l: None, pairs=1)
    best = s.run()
    assert best.body == bench.target
    notes = [note for origin, note in bench.scored if origin == 'search:pair']
    assert notes and all(re.match(r'\w+: .*; \w+: ', n) for n in notes)
    bench.scored.clear()
    single = search.Search(ADDR, seconds=60, beam=4, seed=1, only=THREE, log=lambda l: None, pairs=0)
    single.run()
    assert not single.tries['pair']


def test_a_restart_draws_from_states_that_score_differently(bench):
    s = search.Search(ADDR, seconds=60, beam=2, seed=0, only=THREE, log=lambda l: None)
    start = s.begin()
    vectors = [dict(match=0, lock=d, dist=d, sem=0, frame=0, first=0, problems=[]) for d in (1, 1, 1, 1, 2, 3)]
    made = [s.admit(s.body0 + ' ' * (k + 1), v, start, 'x') for k, v in enumerate(vectors)]
    assert {x.v['dist'] for x in s.beam()} == {1}
    s.restart()
    beam = s.beam()
    assert s.current == 1 and len(beam) == 2 and len({x.v['dist'] for x in beam}) == 2
    child = s.admit(s.body0 + '\n\n', vectors[-1], beam[0], 'y')
    assert child.start == 1 and made[0].start in (0, 1)
    s.restart()                                      # and every second time from all of them again
    assert s.current == 0 and {x.v['dist'] for x in s.beam()} == {1}


def test_a_stalled_search_starts_again(bench, monkeypatch):
    lines = []
    monkeypatch.setattr(scorer, 'score_text', lambda addr, text, origin='manual', note='', parent=None, keep=True: dict(
        match=0, lock=9, dist=9, sem=9, frame=0, first=4, problems=['code differs']))
    s = search.Search(ADDR, seconds=2, beam=2, seed=1, only=THREE, log=lines.append, stall=5)
    assert not s.run().v['match']
    assert s.starts and any('started again' in l for l in lines)


def test_the_start_is_swept_before_anything_is_drawn(bench, monkeypatch):
    monkeypatch.setattr(mutators, 'FAKEMATCH', True)
    s = search.Search(ADDR, seconds=60, beam=2, seed=0, log=lambda l: None, pairs=0)
    st = s.begin()
    s.w = s.weights(st)
    want = s.sweep(st)
    assert want and {n for _, n, _ in want} <= {m.__name__ for m in steering.STEERING} | {'drop_parens'}
    targets, lines = s.targets(st), st.body.split('\n')
    assert not targets or all(s.touches(lines, b.split('\n'), targets) for b, _, _ in want)
    s.swept = None
    got = []
    while st.sweep is None or st.sweep:
        got.append(s.draw(st)[1])
    assert set(got) <= {n for _, n, _ in want} and len(got) <= len(want)
    assert s.sweep(st) == []                                    # only a state that beats it is swept again
    monkeypatch.setattr(mutators, 'FAKEMATCH', False)
    s.swept = None
    assert s.sweep(st) == []


def test_a_mutator_whose_candidates_are_refused_is_drawn_less(bench):
    s = search.Search(ADDR, seconds=60, beam=2, seed=0, log=lambda l: None)
    s.w = {'a': 30.0, 'b': 1.0}
    assert s.chance('a') == 30 and s.chance('b') == 1
    s.refused['a'] = 86
    assert s.chance('a') < s.chance('b')
    s.passed['a'] = 86
    assert s.chance('a') > 10


def test_a_start_slow_to_check_has_only_its_better_candidates_checked_whole(bench, monkeypatch):
    monkeypatch.setattr(search, 'SLOW_START', -1)
    whole = []
    real = search.equiv.equivalent
    monkeypatch.setattr(search.equiv, 'equivalent', lambda a, b, *x, **y: whole.append(b) or real(a, b, *x, **y))
    lines = []
    s = search.Search(ADDR, seconds=60, beam=4, seed=1, only=THREE, log=lines.append)
    best = s.run()
    assert best.v['match'] and len(whole) <= 6 < s.compiles
    assert not any('UNCHECKED' in l for l in lines) and any('one check of the whole body takes' in l for l in lines)
    refused = []
    monkeypatch.setattr(search.equiv, 'equivalent', lambda a, b, *x, **y: refused.append(b) or (False, 'no'))
    monkeypatch.setattr(search.equiv, 'local_change', lambda *x, **y: False)
    s = search.Search(ADDR, seconds=3, beam=4, seed=1, only=THREE, log=lambda l: None)
    assert not s.run().v['match'] and refused
