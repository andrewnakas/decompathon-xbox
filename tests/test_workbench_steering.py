"""The steering mutators of `xbx search --fakematch` (steering.py) and what equiv.py reads of their
forms: accepted where the code does the same, refused where it does not. No game file, no compiler."""
import re

import pytest

from xbx.workbench import equiv, legal, mutators, steering

ADDR = 0x11070
UNIT = '''struct Item {
    int kind;
    float weight;
    Item *next;
};

int func_0001AAA0(Item *item, int count);
void func_0001AAB0(int *out);

int func_00011070(Item *item, int count, float scale)
{
    int total = 0;
    Item *node = item;
    func_0001AAB0(&total);
    while (node)
    {
        int kind = node->kind;
        if (kind == 3)
        {
            break;
        }
        total = total + func_0001AAA0(node, count);
        node = node->next;
    }
    item->kind = total;
    return count;
}
'''
BODY = mutators.body_of(UNIT, ADDR)
FLOATS = '''struct Item {
    int kind;
    float weight;
    Item *next;
};

extern float data_00022000[4];
void __stdcall func_0001AAC0(Item *item, float weight, int kind);
float func_0001AAD0(float weight);

void func_00011070(Item *item, float scale, int index)
{
    float weight = item->weight;
    volatile int kind = item->kind;
    item->next->weight = weight;
    func_0001AAC0(item, scale, kind);
    if (weight + item->weight < data_00022000[index])
    {
        item->weight = func_0001AAD0(weight) + scale * weight;
    }
    item->kind = kind + 1;
}
'''


def context(text=UNIT):
    return mutators.Ctx(ADDR, text)


def facts(text=UNIT):
    cx, body = context(text), mutators.body_of(text, ADDR)
    return equiv.Facts({}, lambda t: cx.etype(t, body), cx.refs, cx.prototype)


def same(a, b):
    return equiv.equivalent(a, b, facts=facts())[0]


@pytest.mark.parametrize('mutator', steering.STEERING, ids=lambda f: f.__name__)
def test_what_a_steering_mutator_writes_is_equivalent_and_only_legal_with_fakematch(mutator):
    made = 0
    for text in (UNIT, FLOATS):
        start = mutators.body_of(text, ADDR)
        for body, note, _ in mutator(start, context(text)):
            made += 1
            assert equiv.equivalent(start, body, facts=facts(text))[0] is True, (note, body)
            assert legal.legal(body, start, fakematch=True) is None, note
            mutators.Model(body)
            assert not re.search(r'\)[ \t]*\{|\bdo[ \t]*\{', body), 'braces stand on lines of their own'
    assert made


def test_volatile_goes_on_the_variable_not_on_what_it_points_to():
    bodies = {note: body for body, note, _ in steering.volatile_local(BODY, context())}
    assert set(bodies) == {'total volatile', 'node volatile', 'kind volatile'}
    assert 'Item *volatile node = item;' in bodies['node volatile']
    assert 'volatile int total = 0;' in bodies['total volatile']
    assert 'func_0001AAB0((int *)&total);' in bodies['total volatile']


def test_a_one_pass_loop_keeps_a_later_read_local_in_reach_and_takes_no_break_out_of_its_loop():
    out = [b for b, _, _ in steering.one_pass_loop(BODY, context())]
    head = 'for (int pass = 0; pass < 1; pass++)'
    assert any(f'    Item *node;\n    {head}\n        node = item;\n' in b for b in out)
    assert any(f'    {head}\n        ;\n    return count;' in b for b in out)
    assert any('int once = 0;\n    while (!once)\n' in b for b in out)
    assert not any(re.search(r'\bdo\b', b) for b in out)
    for b in out:
        m = mutators.Model(b)
        at = next(i for i, l in enumerate(m.lines) if l.strip() == 'break;')
        ops, op = [], m.opener[at]
        while op != -1:
            ops.append(m.lines[m.prev_sig(op)].strip())
            op = m.opener[op]
        assert next(l for l in ops if l.startswith(('while', 'for'))) == 'while (node)'


def test_one_pass_loops_are_made_at_every_statement():
    body = '\n' + ''.join(f'    f({n});\n' for n in range(200)) + '    if (count)\n        g(count);\n'
    out = [b for b, _, _ in steering.one_pass_loop(body, context())]
    for n in range(200):
        assert any(f'pass++)\n        f({n});\n' in b for b in out) and any(f'        ;\n    f({n});\n' in b for b in out)
    lone = next(b for b in out if re.search(r'pass\+\+\)\n\s+g\(count\);', b) and 'if (count)\n        for' in b)
    assert equiv.equivalent(body, lone)[0] is True


def test_volatile_reads_name_the_place_and_leave_what_is_written():
    out = {note: body for body, note, _ in steering.volatile_read(BODY, context())}
    assert 'int kind = *(volatile int *)&node->kind;' in out['volatile read of node->kind at line 6']
    assert 'int kind = (*(Item *volatile *)&node)->kind;' in out['volatile read of node at line 6']
    assert 'while (*(Item *volatile *)&node)' in out['volatile read of node at line 4']
    assert not any('item->kind at' in n for n in out)          # only written
    assert not any('total at line 3' in n for n in out)        # only its address is taken
    body = '\n    int n = 0;\n    int list[4];\n    g(list);\n    n += list[n];\n'
    places = {n for _, n, _ in steering.volatile_read(body, context())}
    assert places == {'volatile read of list[n] at line 4', 'volatile read of n at line 4'}


def test_equiv_reads_a_loop_that_runs_once_as_its_body():
    start = '\n    f(a);\n    p->x = 1;\n    return a;\n'
    for other in ('\n    for (int pass = 0; pass < 1; pass++)\n        ;\n    f(a);\n    for (int pass = 0; pass < 1; pass++)\n        p->x = 1;\n    return a;\n',
                  '\n    int once = 0;\n    while (!once)\n    {\n        f(a);\n        p->x = 1;\n        once = 1;\n    }\n    return a;\n',
                  '\n    do\n    {\n        f(a);\n        p->x = 1;\n    } while (0);\n    return a;\n',
                  '\n    for (;;)\n    {\n        f(a);\n        p->x = 1;\n        break;\n    }\n    return a;\n',
                  '\n    int n = 0;\n    while (n < 1)\n    {\n        f(a);\n        n = 1;\n    }\n    p->x = 1;\n    return a;\n'):
        assert equiv.equivalent(start, other) == (True, ''), other


def test_equiv_refuses_a_flag_loop_that_runs_twice_or_not_at_all():
    start = '\n    f(a);\n    return a;\n'
    loop = '\n    int once = %s;\n    while (!once)\n    {\n        f(a);\n        %s\n    }\n    return a;\n'
    assert equiv.equivalent(start, loop % ('0', 'once = 1;'))[0] is True
    assert equiv.equivalent(start, loop % ('1', 'once = 1;'))[0] is False
    assert equiv.equivalent(start, loop % ('0', 'once = 0;'))[0] is False
    assert equiv.equivalent(start, loop % ('0', 'once = a;'))[0] is False


def test_equiv_refuses_a_break_that_leaves_the_one_pass_loop_only():
    start = '\n    while (n)\n    {\n        n = g(n);\n        if (n == 3)\n        {\n            break;\n        }\n    }\n'
    inner = '\n    while (n)\n    {\n        n = g(n);\n        do\n        {\n            if (n == 3)\n            {\n' \
            '                break;\n            }\n        } while (0);\n    }\n'
    assert equiv.equivalent('\n    int n = 9;' + start, '\n    int n = 9;' + inner)[0] is False


def test_equiv_reads_a_loop_test_by_its_values():
    start = '\n    int n = count;\n    int i = 0;\n    while (i < n)\n    {\n        f(i);\n        i++;\n    }\n'
    assert equiv.equivalent(start, start.replace('int i = 0;', 'int m = n;\n    int i = 0;').replace('i < n', 'i < m'))[0] is True
    assert equiv.equivalent(start, start.replace('i < n', 'i < n - 1'))[0] is False


def test_equiv_refuses_a_read_moved_out_of_a_loop_that_stores_there():
    inside = '\n    int i = 0;\n    while (i < p->count)\n    {\n        p->count = f(i);\n        i++;\n    }\n'
    before = inside.replace('int i = 0;', 'int i = 0;\n    int n = p->count;').replace('i < p->count', 'i < n')
    assert equiv.equivalent(inside, before)[0] is False
    assert equiv.equivalent(inside.replace('p->count =', 'p->last ='), before.replace('p->count = f', 'p->last = f'))[0] is True


def test_equiv_volatile_and_views_of_a_place():
    start = '\n    int x = count;\n    item->kind = x;\n    return x;\n'
    assert same(start, start.replace('int x', 'volatile int x')) is True
    assert same(start, start.replace('= count', '= *(volatile int *)&count')) is True
    assert same(start, start.replace('= count', '= *(int volatile *)&count')) is True
    assert same(start, start.replace('= count', '= *(volatile short *)&count')) is False
    assert same(start, start.replace('= count', '= *(volatile float *)&count')) is False
    node = '\n    Item *n = item->next;\n    n->kind = 1;\n'
    assert same(node, node.replace('= item->next', '= *(Item *volatile *)&item->next')) is True
    assert same(node, node.replace('Item *n', 'Item *volatile n')) is True


def test_equiv_follows_the_bits_of_a_value_there_and_back():
    start = '\n    float x = item->weight;\n    item->weight = x;\n    func_0001AAC0(scale);\n'
    there = start.replace('func_0001AAC0(scale)', 'unsigned int bits = *(unsigned int *)&scale;\n    func_0001AAC0(*(float *)&bits)')
    assert same(start, there) is True
    assert same(start, there.replace('*(unsigned int *)&scale', 'scale')) is False       # converts the number
    assert same(start, there.replace('*(float *)&bits', 'bits')) is False


def test_equiv_knows_a_call_may_write_the_local_whose_address_it_takes():
    start = '\n    int x = 1;\n    g(&x);\n    return x;\n'
    assert equiv.equivalent(start, start.replace('g(&x);', 'int y = x;\n    g(&x);').replace('return x', 'return y'))[0] is False
    assert equiv.equivalent(start, start.replace('x = 1', 'x = 2'))[0] is False
    assert equiv.equivalent(start, start.replace('g(&x);', 'int y = 1;\n    x = y;\n    g(&x);'))[0] is True


def test_a_parameter_taken_by_reference_is_written_by_the_call():
    unit = UNIT.replace('void func_0001AAB0(int *out);', 'void func_0001AAB0(int &out, const int &in);').replace(
        'func_0001AAB0(&total)', 'func_0001AAB0(total, count)')
    body = mutators.body_of(unit, ADDR)
    cx = mutators.Ctx(ADDR, unit)
    assert cx.refs('func_0001AAB0') == {0}
    known = equiv.Facts({}, lambda t: cx.etype(t, body), cx.refs)
    held = next(b for b, n, _ in steering.volatile_local(body, cx) if n == 'total volatile')
    assert 'func_0001AAB0((int &)total, count);' in held
    assert equiv.equivalent(body, held, facts=known) == (True, '')
    start = '\n    int total = 0;\n    func_0001AAB0(total, 1);\n    g(total);\n'
    early = '\n    int total = 0;\n    int copy = total;\n    func_0001AAB0(total, 1);\n    g(copy);\n'
    assert equiv.equivalent(start, early, facts=known)[0] is False


# ---------------------------------------------------------------- the check's own bounds

DOUBLED = '\n    int x = a;\n' + '    x += x;\n' * 40 + '    p->y = x;\n    return x;\n'


def test_equiv_gives_up_on_a_value_that_is_huge_written_out():
    # 40 nodes, 2^40 written out: hashing, comparing or printing it would never end
    same_, why = equiv.equivalent(DOUBLED, DOUBLED.replace('p->y', 'p->z'))
    assert same_ is None and 'TooMany' in why


def test_equiv_words_a_refusal_without_printing_the_paths():
    # jsrf 28C60: a repr of every path, wanted only to say what differs, grew by 30 MB a second
    class Loud(tuple):
        def __repr__(self):
            raise AssertionError('a value was printed whole')
    a = frozenset({((), (Loud(('store', ('id', 'x'), ('num', 1))),), None)})
    b = frozenset({((), (Loud(('store', ('id', 'x'), ('num', 2))),), None)})
    assert equiv.describe(a, b) == 'a path changes the store x = 1 to the store x = 2'


def test_equiv_stops_at_its_time_limit_and_does_not_remember_it():
    start = '\n    f(a);\n    return a;\n'
    equiv._summary.cache_clear()
    assert equiv.equivalent(start, start, until=0) == (None, 'out of time')
    assert equiv.equivalent(start, start) == (True, '')


def test_equiv_bounds_the_parts_it_keeps(monkeypatch):
    monkeypatch.setattr(equiv, 'MAX_NODES', 50)
    equiv._summary.cache_clear()
    long = '\n    int x = a;\n' + ''.join(f'    x = x * {n} + f(x);\n' for n in range(2, 60)) + '    return x;\n'
    assert equiv.equivalent(long, long)[0] is None
    equiv._summary.cache_clear()


def test_equiv_tells_paths_of_many_conditions_apart():
    # more atoms than can be tried in full: random values alone never take a path of 20 conditions
    def body(last):
        return '\n' + ''.join(f'    if (a{n})\n    {{\n        return 0;\n    }}\n' for n in range(20)) \
            + f'    if ({last})\n    {{\n        return 1;\n    }}\n    return 2;\n'
    assert equiv.equivalent(body('b'), body('b != 0'))[0] is True
    assert equiv.equivalent(body('b'), body('!b'))[0] is False


# ---------------------------------------------------------------- slots, pairs and bits

def made(mutator, text=FLOATS):
    return {note: body for body, note, _ in mutator(mutators.body_of(text, ADDR), context(text))}


def test_a_parameter_loaded_from_its_slot_at_entry():
    out = made(steering.slot_copy)
    assert set(out) == {f'{x} loaded from its slot at entry' for x in ('item', 'scale', 'index')}
    body = out['item loaded from its slot at entry'].split('\n')
    assert body[1] == '    Item *item_slot = *(Item *volatile *)&item;'
    assert not re.search(r'\bitem\b', '\n'.join(body[2:]))
    assert 'float scale_slot = *(volatile float *)&scale;' in out['scale loaded from its slot at entry']


def test_two_volatile_reads_in_one_statement():
    out = made(steering.volatile_pair)
    assert any('*(volatile float *)&weight + *(volatile float *)&item->weight <' in b for b in out.values())
    assert any('&data_00022000[*(volatile int *)&index]' not in b for b in out.values())
    twice = FLOATS.replace('scale * weight', 'scale * scale')
    assert any('*(volatile float *)&scale * *(volatile float *)&scale' in b for b in made(steering.volatile_pair, twice).values())


def test_a_plain_read_round_a_volatile_local():
    out = made(steering.plain_read)
    assert any('func_0001AAC0(item, scale, *(int *)&kind);' in b for b in out.values())
    assert any('float *volatile' not in b and 'volatile float weight' in b and '= *(float *)&weight;' in b for b in out.values())


def test_a_float_moved_as_its_bits():
    out = made(steering.float_bits)
    assert any('    float weight;\n    *(int *)&weight = *(int *)&item->weight;' in b for b in out.values())
    assert any('*(int *)&item->next->weight = *(int *)&weight;' in b for b in out.values())
    assert any('((void (__stdcall *)(Item *, int, int))func_0001AAC0)(item, *(int *)&scale, kind);' in b for b in out.values())
    assert any('((float (*)(int))func_0001AAD0)(*(int *)&weight)' in b for b in out.values())


def test_equiv_reads_a_function_called_as_another_type_only_when_the_slots_agree():
    start = mutators.body_of(FLOATS, ADDR)
    call = 'func_0001AAC0(item, scale, kind);'

    def against(new):
        assert call in start
        return equiv.equivalent(start, start.replace(call, new), facts=facts(FLOATS))[0]
    good = '((void (__stdcall *)(Item *, int, int))func_0001AAC0)(item, *(int *)&scale, kind);'
    assert against(good) is True
    for bad in (good.replace('*(int *)&scale', 'scale'),                    # converted, not its bits
                good.replace('*(int *)&scale', '(int)scale'),
                good.replace('*(int *)&scale', '*(int *)&weight'),
                good.replace('__stdcall ', ''), good.replace('void (', 'int ('),
                good.replace('int, int', 'short, int'), good.replace('Item *, int, int', 'Item *, int'),
                good.replace('func_0001AAC0', 'func_0001AAD0')):
        assert against(bad) is not True, bad


def test_the_prototype_of_a_free_function():
    text = ('extern "C" int __cdecl f(const Thing *a, unsigned int, float x);\nstruct S { int g(int); };\n'
            'void h(int);\nvoid h(float);\nvoid k()\n{\n    return f(a, b, c);\n}\n')
    assert equiv.prototype(text, 'f') == ('int', '__cdecl', ('const Thing *', 'unsigned int', 'float'))
    assert equiv.prototype(text, 'k') == ('void', '', ())
    assert equiv.prototype(text, 'g') is None and equiv.prototype(text, 'h') is None and equiv.prototype(text, 'z') is None
