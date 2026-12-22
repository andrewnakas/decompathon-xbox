"""The honest mutators for in-place updates, helper addresses and the parameter order of a unit's own static
functions: what they write is equivalent where equiv says so, and refused where it is not."""
import re

from xbx.workbench import equiv, legal, mutators, static_order

ADDR = 0x11070
UNIT = '''struct Item { int kind; float weight; Item *next; };
void func_0001AAA0(Item *item, int *out);

static int scale(int value, Item *item, int by);

static int scale(int value, Item *item, int by)
{
    return value * item->kind + by;
}

int func_00011070(Item *item, int count)
{
    int left = count - 1;
    int total = 0;
    func_0001AAA0(item, &total);
    count -= total;
    item->kind = scale(count, item, 3);   // scale(value, item, by)
    if (left)
    {
        item->next->kind = scale(left, item->next, count);
    }
    return count;
}
'''
BODY = mutators.body_of(UNIT, ADDR)


def tried(mutator, text=UNIT):
    """{note: (new body, whether equiv accepts it)}"""
    cx, start = mutators.Ctx(ADDR, text), mutators.body_of(text, ADDR)
    f = cx.facts(start, {})
    return {note: (body, equiv.equivalent(start, body, facts=f)[0]) for body, note, _ in mutator(start, cx)}


def test_an_update_becomes_a_new_local():
    out = tried(mutators.update_to_local)
    body, same = out['count updated into a new local nextCount at line 4']
    assert same is True and 'int nextCount = count - total;' in body and 'return nextCount;' in body
    assert legal.legal(body, BODY, parameters=('item', 'count')) is None
    assert legal.legal(body, BODY) == 'a store is dropped: count'         # it may be a member or a global


def test_a_step_becomes_a_new_local():
    for step in ('count++;', '--count;'):
        out = tried(mutators.update_to_local, UNIT.replace('count -= total;', step))
        body, same = out['count updated into a new local nextCount at line 4']
        assert same is True and f'int nextCount = count {step.strip("count;")[0]} 1;' in body


def test_an_update_the_code_after_the_block_reads_is_refused():
    text = UNIT.replace('    if (left)\n    {\n', '    if (left)\n    {\n        count -= 2;\n')
    out = tried(mutators.update_to_local, text)
    assert out['count updated into a new local nextCount at line 8'][1] is not True


def test_a_local_kept_in_the_variable_it_is_made_from():
    text = UNIT.replace('count -= total;', 'int rest = count - total;').replace('scale(count', 'scale(rest').replace(
        'item->next, count', 'item->next, rest').replace('return count', 'return rest')
    out = tried(mutators.local_to_update, text)
    assert any(same is True and 'count -= total;' in body and 'rest' not in body for body, same in out.values())
    out = tried(mutators.local_to_update)                   # left and the old count are both read later
    assert [same for note, (_, same) in out.items() if note.startswith('left kept in count')]
    assert not any(same for note, (_, same) in out.items() if note.startswith('left kept in count'))


def test_an_address_through_a_helper():
    (body, same), = tried(mutators.t2_address).values()
    assert same is True and 'func_0001AAA0(item, address_00011070(total));' in body
    assert '&value' in mutators.with_helpers(UNIT, ADDR, ['address'])


def test_the_parameter_order_of_a_static_function():
    out = tried(static_order.static_order)
    assert len(out) == 5 and all(same is True for _, same in out.values())
    body, _ = out['parameters of scale in the order 2 0 1']
    assert 'scale__o201(3, count, item);' in body and 'scale__o201(count, left, item->next);' in body
    assert legal.legal(body, BODY) is None
    text = static_order.applied(mutators.splice(UNIT, ADDR, body))
    assert text.count('static int scale(int by, int value, Item *item)') == 2 and '__o' not in text
    assert 'scale(3, count, item);' in text and 'scale(count, left, item->next);' in text
    assert static_order.applied(UNIT) == UNIT
    # a second change starts from the first, and can go back
    cx = mutators.Ctx(ADDR, UNIT)
    again = {note: b for b, note, _ in static_order.static_order(body, cx)}
    assert BODY in again.values() and len(again) == 5


def test_equiv_refuses_arguments_that_only_the_calls_reorder():
    f = equiv.Facts()
    assert equiv.equivalent(BODY, BODY.replace('scale(count, item, 3)', 'scale(3, count, item)'), facts=f)[0] is not True
    assert equiv.equivalent(BODY, BODY.replace('scale(count, item, 3)', 'scale__o201(count, item, 3)'), facts=f)[0] is not True
    assert equiv.equivalent(BODY, BODY.replace('scale(count, item, 3)', 'scale__o20(3, item)'), facts=f)[0] is not True
    calls = BODY.replace('scale(count, item, 3)', 'scale(func_0001AAD0(), item, func_0001AAE0())')
    moved = calls.replace('scale(func_0001AAD0(), item, func_0001AAE0())', 'scale__o201(func_0001AAE0(), func_0001AAD0(), item)')
    assert equiv.equivalent(calls, moved, facts=f)[0] is not True           # the two calls run the other way round


def test_a_static_function_used_elsewhere_keeps_its_order():
    other = UNIT.replace('int func_00011070', 'int other(Item *i)\n{\n    return scale(1, i, 2);\n}\n\nint func_00011070')
    assert not tried(static_order.static_order, other)
    pointer = UNIT.replace('int left = count - 1;', 'void *left = (void *)scale;')
    assert not tried(static_order.static_order, pointer)
    assert not tried(static_order.static_order, re.sub(r'static int scale', 'int scale', UNIT))
