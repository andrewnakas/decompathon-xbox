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
    return cx.facts(body, {})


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
    other = start.replace('return a', 'return b')
    assert equiv.equivalent(start, other, until=0) == (None, 'out of time')
    assert equiv.equivalent(start, other)[0] is False and equiv.equivalent(start, start) == (True, '')


def test_equiv_bounds_the_parts_it_keeps(monkeypatch):
    monkeypatch.setattr(equiv, 'MAX_NODES', 50)
    equiv._summary.cache_clear()
    long = '\n    int x = a;\n' + ''.join(f'    x = x * {n} + f(x);\n' for n in range(2, 60)) + '    return x;\n'
    assert equiv.equivalent(long, long.replace('x = a;', 'x = b;'))[0] is None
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


def test_a_float_is_not_passed_as_its_bits():
    assert not any(')func_' in b for b in made(steering.float_bits).values())


def test_a_call_through_a_function_cast_is_refused():
    start = mutators.body_of(FLOATS, ADDR)
    call = 'func_0001AAC0(item, scale, kind);'
    assert call in start
    for new in ('((void (__stdcall *)(Item *, int, int))func_0001AAC0)(item, *(int *)&scale, kind);',
                '((void (*)(Item *, int, int))&func_0001AAC0)(item, *(int *)&scale, kind);',
                'void (__stdcall *f)(Item *, int, int) = (void (__stdcall *)(Item *, int, int))func_0001AAC0;\n'
                '    f(item, *(int *)&scale, kind);'):
        for more in ('', '\n    ' + call):                  # also where a plain call to the function stays
            for fakematch in (True, False):
                assert legal.legal(start.replace(call, new + more), start, fakematch=fakematch) == \
                    'a function called as another type'
        assert equiv.equivalent(start, start.replace(call, new), facts=facts(FLOATS))[0] is not True
        assert legal.legal(start.replace(call, new), start.replace(call, new), fakematch=True) is None      # the start's own


def test_a_float_copied_through_its_bits_is_reported_as_unlisted():
    start = mutators.body_of(FLOATS, ADDR)
    for body in made(steering.float_bits).values():
        assert steering.unlisted(body, start) and not steering.unlisted(body, body)
    for body in made(steering.slot_copy).values():
        assert not steering.unlisted(body, start)


# ---------------------------------------------------------------- what a narrow place keeps

NARROW = '''struct Item {
    short count;
    unsigned char kind;
    int total;
    float weight;
    Item *next;
};
int func_0001AAA0(int value);

int func_00011070(Item *item, int index)
{
    short sum = item->count + index;
    short count = item->count;
    int i;
    for (i = 0; i < count; i++)
    {
        func_0001AAA0(i);
    }
    item->total = sum;
    return count + i;
}
'''


def change(old, new, text=NARROW):
    start = mutators.body_of(text, ADDR)
    assert old in start
    return equiv.equivalent(start, start.replace(old, new), facts=facts(text))[0]


def test_equiv_refuses_a_wider_local_that_drops_a_wrap():
    assert change('short sum = item->count + index;', 'int sum = item->count + index;') is not True
    assert change('short sum = item->count + index;', 'int sum = (short)(item->count + index);') is True
    assert change('short count = item->count;', 'int count = item->count;') is True          # known to fit
    assert change('short count = item->count;', 'unsigned long count = item->count;') is not True   # -1 becomes large
    assert change('short count = item->count;', 'char count = item->count;') is not True
    assert change('item->total = sum;', 'item->total = (short)sum;') is True
    assert change('item->total = sum;', 'item->total = (unsigned short)sum;') is not True
    kind = NARROW.replace('item->count', 'item->kind').replace('short count', 'unsigned char count')
    assert change('unsigned char count = item->kind;', 'unsigned long count = item->kind;', kind) is True


def test_equiv_refuses_a_narrow_step_made_wide():
    text = NARROW.replace('int i;', 'short i;')
    assert change('short i;', 'int i;', text) is not True
    text = NARROW.replace('int index)', 'short index)').replace('short sum = item->count + index;', 'index++;').replace(
        'total = sum', 'total = index')
    assert change('index++;', 'index = index + 1;', text) is True
    assert change('item->total = index;', 'item->total = index + 1;', text.replace('index++;', '')) is not True


def test_equiv_a_float_put_in_an_integer_loses_its_fraction():
    text = NARROW.replace('short sum = item->count + index;', 'float sum = item->weight;')
    assert change('float sum', 'int sum', text) is True                      # the store to an int takes it off anyway
    assert change('float sum', 'int sum', text.replace('total = sum', 'weight = sum')) is not True
    assert change('item->total = sum;', 'item->total = (int)sum;', text) is True


def test_equiv_compares_how_a_loop_steps():
    assert change('i++)', 'i += 2)') is not True
    assert change('i = 0;', 'i = 1;') is not True
    assert change('i++)', '++i)') is True
    assert change('i++)', 'i = i + 1)') is True
    assert change('func_0001AAA0(i);', 'func_0001AAA0(i);\n        i = i + index;') is not True


def test_equiv_types_an_expression_of_a_local_the_candidate_adds():
    text = FLOATS.replace('item->kind = kind + 1;', '*(int *)&item->next->weight = kind;')
    start = mutators.body_of(text, ADDR)
    copied = start.replace('*(int *)&item->next->weight = kind;', 'Item *other = item;\n    *(int *)&other->next->weight = kind;')
    f = context(text).facts(start, {})
    assert equiv.equivalent(start, copied, facts=f)[0] is True
    assert context(text).facts(start, {}).etype_with(('mem', ('id', 'other'), 'weight', True), {'other': 'Item *'}) == 'float'


def test_equiv_a_local_lives_as_long_as_a_pointer_to_it():
    start = '\n    Vector3 add;\n    add.x = a;\n    f(out, &add);\n    return 0;\n'
    through = start.replace('f(out, &add);', 'Vector3 *at = &add;\n    f(out, at);')
    assert equiv.equivalent(start, through)[0] is True
    assert equiv.equivalent(start, through.replace('add.x = a;', 'add.x = b;'))[0] is False


def test_equiv_a_loop_in_a_loop_steps_its_own_variable():
    start = ('\n    for (int i = 0; i < n; i++)\n    {\n        int j = i;\n        while (j < n)\n        {\n'
             '            f(j);\n            j++;\n        }\n    }\n')
    outside = start.replace('int j = i;', 'j = i;').replace('    for (int i', '    int j;\n    for (int i', 1)
    assert equiv.equivalent(start, outside)[0] is True
    assert equiv.equivalent(start, outside.replace('j++;', 'j += 2;'))[0] is False
    assert equiv.equivalent(start, outside.replace('        j = i;\n', ''))[0] is not True


def test_equiv_reads_a_test_and_its_opposite_as_one():
    start = '\n    if (t != %s)\n    {\n        f(1);\n    }\n    else\n    {\n        f(2);\n    }\n'
    other = '\n    if (t == %s)\n    {\n        f(2);\n    }\n    else\n    {\n        f(1);\n    }\n'
    for z in ('0.0f', '1.0f', '0', '3', 'other'):
        assert equiv.equivalent(start % z, other % z)[0] is True, z
        assert equiv.equivalent(start % z, start.replace('!=', '==') % z)[0] is False, z


def test_equiv_reads_masks_of_one_value_by_their_bits():
    start = '\n    if ((p->g & 1) || (p->g & 2))\n    {\n        f(1);\n    }\n'

    def against(test):
        return equiv.equivalent(start, start.replace('(p->g & 1) || (p->g & 2)', test))[0]
    assert against('p->g & 3') is True
    assert against('(p->g & 3) && !(p->g & 4) || (p->g & 1) || (p->g & 6) && (p->g & 2)') is True
    for bad in ('p->g & 1', 'p->g & 7', 'p->h & 3', '(p->g & 1) && (p->g & 2)', '(p->g & 3) && !(p->g & 4)'):
        assert against(bad) is False, bad
    many = ' || '.join(f'(p->g & {1 << n})' for n in range(16))             # more values than are all tried
    assert equiv.equivalent(start.replace('(p->g & 1) || (p->g & 2)', many), start.replace(
        '(p->g & 1) || (p->g & 2)', 'p->g & 0xffff'))[0] is True
    assert equiv.equivalent(start.replace('(p->g & 1) || (p->g & 2)', many), start.replace(
        '(p->g & 1) || (p->g & 2)', 'p->g & 0x7fff'))[0] is False


def test_equiv_a_cast_to_the_type_a_place_has_is_nothing():
    assert change('func_0001AAA0(i);', 'func_0001AAA0((int)i);') is True
    assert change('item->total = sum;', 'item->total = (short)sum;') is True
    assert change('func_0001AAA0(i);', 'func_0001AAA0((short)i);') is not True


def test_equiv_a_mask_hides_a_wrap_it_is_within():
    text = NARROW.replace('short sum = item->count + index;', 'unsigned short sum = item->total & 0xff;')
    assert change('= item->total & 0xff;', '= item->total;\n    sum &= 0xff;', text) is True
    wide = text.replace('0xff', '0x1ffff')
    assert change('= item->total & 0x1ffff;', '= item->total;\n    sum &= 0x1ffff;', wide) is not True
    signed = text.replace('unsigned short sum = item->total & 0xff', 'int sum = item->total & 0xffff')
    assert change('= item->total & 0xffff;', '= (signed char)item->total;\n    sum &= 0xffff;', signed) is not True


def test_equiv_reads_a_reference_as_the_place_it_names():
    start = '\n    while (p)\n    {\n        g(p);\n        p->n -= 2;\n        a[i].m = p->q->k;\n        p = p->next;\n    }\n'

    def against(old, new):
        assert old in start
        return equiv.equivalent(start, start.replace(old, new))[0]
    assert against('p->n -= 2;', 'int &r = p->n;\n        r -= 2;') is True
    assert against('g(p);\n        p->n -= 2;', 'int &r = p->n;\n        g(p);\n        r -= 2;') is True
    assert against('p->n -= 2;', 'int &r = p->n;\n        r -= 3;') is False
    assert against('p->n -= 2;', 'int &r = p->m;\n        r -= 2;') is False
    assert against('p->n -= 2;', 'int r = p->n;\n        r -= 2;') is False                      # a copy
    assert against('a[i].m = p->q->k;', 'int &r = a[i].m;\n        r = p->q->k;') is True


def test_equiv_a_reference_stays_where_it_was_bound():
    start = '\n    p->n = 1;\n    p = p->next;\n    p->n = 2;\n    f(p);\n'
    assert equiv.equivalent(start, start.replace('p->n = 1;\n', 'int &r = p->n;\n    r = 1;\n').replace(
        '    p->n = 2;', '    r = 2;'))[0] is not True
    start = '\n    p->q->n = 1;\n    p->q = 0;\n    x[j] = 3;\n    f(p);\n'
    assert equiv.equivalent(start, '\n    int &r = p->q->n;\n    p->q = 0;\n    r = 1;\n    x[j] = 3;\n    f(p);\n')[0] is not True
    start = '\n    x[j].n = 1;\n    j++;\n    x[j].n = 2;\n'
    assert equiv.equivalent(start, '\n    int &r = x[j].n;\n    r = 1;\n    j++;\n    r = 2;\n')[0] is not True
    start = '\n    p->n = 1;\n    ++p;\n    p->n = 2;\n'
    assert equiv.equivalent(start, '\n    int &r = p->n;\n    r = 1;\n    ++p;\n    r = 2;\n')[0] is not True


def test_equiv_reads_references_where_the_whole_body_is_compared():
    start = '\n    f(1);\n    if (a)\n    {\n        p->n--;\n    }\n    g(2);\n    p->m = 1;\n    p->k = 2;\n'
    other = start.replace('p->n--;', 'int &r = p->n;\n        --r;').replace('p->m = 1;\n    p->k = 2;', 'p->k = 2;\n    p->m = 1;')
    assert equiv.summary(start) == equiv.summary(start.replace('p->n--;', 'int &r = p->n;\n        --r;'))
    assert equiv.equivalent(start, other)[0] == equiv.equivalent(start, start.replace('p->m = 1;\n    p->k = 2;', 'p->k = 2;\n    p->m = 1;'))[0]
