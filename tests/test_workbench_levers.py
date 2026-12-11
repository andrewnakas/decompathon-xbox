"""The search's newer rewrites (levers.py), its rules of what review accepts (legal.py)
and its equivalence check (equiv.py), on small bodies. No game file, no compiler."""
import random

from xbx.workbench import equiv, legal, levers, mine, mutators


def bodies(fn, body, cx=None):
    return [b for b, _, _ in fn(body, cx)]


class Cx:
    """A stand-in for mutators.Ctx: the types of a few names."""
    def __init__(self, types):
        self.t = types

    def etype(self, expr, body):
        return self.t.get(expr.strip())


# ------------------------------------------------------------------ levers

def test_split_expr_splits_a_float_sum_and_keeps_x_times_minus_c():
    body = '\n    r = x * -2.0f + k;\n'
    out = bodies(levers.split_expr, body, Cx({'r': 'float', 'x * -2.0f': 'float', 'k': 'float', 'x': 'float'}))
    assert '\n    r = x * -2.0f;\n    r += k;\n' in out


def test_split_expr_refuses_what_would_change_the_value():
    # int target of a float sum: truncating early changes the result
    assert not bodies(levers.split_expr, '\n    n = f - 1.0f;\n', Cx({'n': 'int', 'f': 'float'}))
    # the second operand reads the target
    assert not bodies(levers.split_expr, '\n    x = a + x;\n', Cx({'x': 'int', 'a': 'int'}))
    # a division on an integer: (short)a / b is not a / b
    assert not bodies(levers.split_expr, '\n    s = a / b;\n', Cx({'s': 'int', 'a': 'int', 'b': 'int'}))
    # no types known: nothing
    assert not bodies(levers.split_expr, '\n    r = a + b;\n', None)


def test_merge_expr_is_the_reverse_and_adds_no_parentheses():
    out = bodies(levers.merge_expr, '\n    r = a * b;\n    r += c;\n')
    assert out == ['\n    r = a * b + c;\n']
    assert not bodies(levers.merge_expr, '\n    r = a + b;\n    r *= c;\n')       # would need (a + b) * c


def test_swap_operands_flips_compares_and_leaves_casts_and_declarators():
    out = bodies(levers.swap_operands, '\n    if (i < count)\n    {\n        f();\n    }\n')
    assert any('if (count > i)' in b for b in out)
    out = bodies(levers.swap_operands, '\n    g((Vector3 *)&p->m);\n    Node *n = a * b;\n')
    assert not any('& (Vector3' in b for b in out)                          # a cast's & is not an operator
    assert not any('n * Node' in b for b in out)                           # nor a declarator's *
    assert any('Node *n = b * a;' in b for b in out)


def test_swap_operands_keeps_two_calls_in_their_order():
    assert not bodies(levers.swap_operands, '\n    x = f() + g();\n')


def test_swap_stores_exchanges_independent_member_stores_only():
    body = '\n    p->a = 0;\n    p->b = 1;\n    q = new T;\n    p->c = 2;\n'
    out = bodies(levers.swap_stores, body)
    assert '\n    p->b = 1;\n    p->a = 0;\n    q = new T;\n    p->c = 2;\n' in out
    assert all('p->c = 2;\n    q = new T;' not in b for b in out)           # an allocation is a call


def test_else_wrap_and_return_chain():
    body = '\n    if (a)\n    {\n        return 1;\n    }\n    if (b)\n    {\n        return 1;\n    }\n    x = 2;\n    return 0;\n'
    chained = bodies(levers.return_chain, body)
    assert chained and 'else if (b)' in chained[0] and '    else\n    {\n        x = 2;' in chained[0]
    assert equiv.equivalent(body, chained[0])[0] is True
    wrapped = bodies(levers.else_wrap, body)
    assert wrapped and all(equiv.equivalent(body, w)[0] is True for w in wrapped)


def test_tail_into_arms_and_back():
    body = '\n    if (c)\n    {\n        a = 1;\n    }\n    else\n    {\n        a = 2;\n    }\n    f(a);\n    return a;\n'
    into = bodies(levers.tail_into_arms, body)
    assert into and into[0].count('f(a);') == 2
    assert equiv.equivalent(body, into[0])[0] is True
    back = bodies(levers.tail_out_of_arms, into[0])
    assert any(b.count('f(a);') == 1 for b in back)


def test_mask_split_both_ways():
    out = bodies(levers.mask_split, '\n    if (x->flags & 5)\n    {\n        f();\n    }\n')
    assert any('if ((x->flags & 1) || (x->flags & 4))' in b for b in out)
    out = bodies(levers.mask_split, '\n    if ((v & 0x10) || (v & 0x20))\n    {\n        f();\n    }\n')
    assert any('if (v & (0x10 | 0x20))' in b for b in out) and any('if (v & 0x30)' in b for b in out)


def test_case_order_moves_groups_that_end_in_a_jump():
    body = ('\n    switch (k)\n    {\n    case 1:\n        a = 1;\n        break;\n    case 2:\n        a = 2;\n        break;\n'
            '    default:\n        a = 0;\n        break;\n    }\n')
    out = bodies(levers.case_order, body)
    assert out and out[0].index('case 2:') < out[0].index('case 1:')
    assert all(equiv.equivalent(body, b)[0] is True for b in out)


def test_unroll_and_post_increment():
    body = '\n    for (int i = 0; i < 3; i++)\n    {\n        v[i] = 0;\n    }\n'
    out = bodies(levers.unroll, body)
    assert out == ['\n    v[0] = 0;\n    v[1] = 0;\n    v[2] = 0;\n']
    assert equiv.equivalent(body, out[0])[0] is True
    out = bodies(levers.post_increment, '\n    list[count++] = v;\n')
    assert out == ['\n    list[count] = v;\n    count++;\n']
    assert bodies(levers.post_increment, out[0]) == ['\n    list[count++] = v;\n']


def test_signedness_leaves_counters_tested_against_zero():
    assert bodies(levers.signedness, '\n    int i;\n    for (i = 0; i < n; i++)\n    {\n        f(i);\n    }\n')
    assert not bodies(levers.signedness, '\n    int k = n - 1;\n    while (k >= 0)\n    {\n        k--;\n    }\n')


def test_if_to_switch_is_equivalent():
    body = '\n    if (mode == 2)\n    {\n        f(1);\n    }\n    else\n    {\n        f(0);\n    }\n'
    out = bodies(levers.if_to_switch, body)
    assert out and 'case 2:' in out[0] and 'default:' in out[0]
    assert equiv.equivalent(body, out[0])[0] is True


def test_every_lever_runs_on_odd_text_without_raising():
    rng = random.Random(1)
    words = ['if (a)', '{', '}', 'else', 'x = y + z;', 'return 1;', 'switch (k)', 'case 1:', 'break;', 'for (;;)',
             'p->a = 0;', 'while (n--)', 'do', 'f(a, b);', 'int i = 0;']
    for _ in range(200):
        body = '\n' + '\n'.join('    ' + rng.choice(words) for _ in range(rng.randint(1, 12))) + '\n'
        for fn in levers.LEVERS:
            try:
                fn(body, None)
            except ValueError:
                pass            # unbalanced braces: Model refuses the text


# ------------------------------------------------------------------ legal

def test_redundant_parentheses():
    assert legal.redundant_parens('x = (a * b) + c;') == 1
    assert legal.redundant_parens('x = (a * b) * c;') == 1
    assert legal.redundant_parens('x = a * (b * c);') == 0        # another association: not redundant
    assert legal.redundant_parens('x = a * (b + c);') == 0
    assert legal.redundant_parens('y = (float)a * b;') == 0
    assert legal.redundant_parens('u = *(int *)&f;') == 0
    assert legal.redundant_parens('if ((a & 1) == 0) x = 1;') == 0
    assert legal.redundant_parens('return (x);') == 1


def test_legal_refuses_what_review_refuses():
    start = '\n    a = f(x);\n    p->b = a;\n    return a;\n'
    assert legal.legal(start, start) is None
    assert legal.legal('\n    {\n        a = f(x);\n    }\n    p->b = a;\n    return a;\n', start) == 'bare block'
    assert legal.legal('\n    a = (f(x));\n    p->b = a;\n    return a;\n', start) == 'redundant parentheses'
    assert legal.legal('\n    a = f(x);\n    return a;\n', start).startswith('a store is dropped')
    assert legal.legal('\n    a = 0;\n    p->b = a;\n    return a;\n', start).startswith('a call is dropped')
    assert legal.legal('\n    a = f(x);\n    int c = a;\n    p->b = c;\n    return a;\n', start).startswith('alias')
    assert legal.legal('\n    a = f(x);\n    p->b = a;\n    p->b = a;\n    return a;\n', start) == \
        'a statement written twice in a row'
    assert legal.legal('\n    a = f(x);\n    a;\n    p->b = a;\n    return a;\n', start) == 'a statement that does nothing'
    assert legal.legal('\n    volatile int v = f(x);\n    p->b = v;\n    return v;\n', start) == 'volatile'


def test_policy_drops_the_banned_samplers():
    names = {m.__name__ for m in mutators.ALL}
    assert 'up_wrap_block' not in names and 'up_parenthesise' not in names


# ------------------------------------------------------------------ equiv: the two search winners the lanes found wrong

DROPPED_STORE_START = '''
    if (second == 0)
    {
        third = 0;
        mark = 0;
        return 0;
    }
    else
    {
        if (second == 1)
        {
            third = 1;
            mark = 0;
            return 0;
        }
        else if (second < limit)
        {
            third = 0;
            mark = 0;
            return 0;
        }
        else
        {
            third = 1;
            mark = 0;
            return 0;
        }
    }
'''

# a statement move and an ablation lost `mark = 0` on the second == 1 path
DROPPED_STORE_WINNER = '''
    if (second == 0)
    {
        third = 0;
        mark = 0;
        return 0;
    }
    if (second == 1)
    {
        third = 1;
        return 0;
    }
    if (second < limit)
    {
        third = 0;
        mark = 0;
        return 0;
    }
    mark = 0;
    third = 1;
    return 0;
'''

RETURN_START = '''
    long result = object->open(argument);
    if (result >= 0)
        return 0;
    if (result == 0x800401F1)
        return 0;
    if (inner) {
        inner->release();
        inner = 0;
    }
    return result;
'''

# an early-return rewrite and an arm swap: returns 0 where the start returns the result
RETURN_WINNER = '''
    long result = object->open(argument);
    if (result >= 0)
        return 0;
    if (inner)
    {
        if (result == 0x800401F1)
            return 0;
        if (inner != 0)
        {
            inner->release();
            inner = 0;
        }
    }
    else
    {
        result = 0;
    }
    return result;
'''

# the same start rewritten correctly (the search's other result for it)
RETURN_GOOD = '''
    long result = object->open(argument);
    if (result >= 0)
    {
        result = 0;
    }
    else
    {
        if (result == 0x800401F1)
            return 0;
        if (inner != 0)
        {
            inner->release();
            inner = 0;
        }
    }
    return result;
'''


def test_equiv_refuses_a_dropped_store_on_one_path():
    same, why = equiv.equivalent(DROPPED_STORE_START, DROPPED_STORE_WINNER)
    assert same is False and 'mark' in why


def test_equiv_refuses_a_changed_return_value():
    same, why = equiv.equivalent(RETURN_START, RETURN_WINNER)
    assert same is False        # with inner null and result < 0 the start returns result, the winner 0


def test_equiv_accepts_the_correct_rewrite_of_the_same_start():
    assert equiv.equivalent(RETURN_START, RETURN_GOOD) == (True, '')


def test_equiv_accepts_ordinary_choices_of_form():
    start = '\n    int t = p->a + 1;\n    q->b = t;\n    if (!(x > 0))\n        return 0;\n    return t * 2;\n'
    for other in ('\n    q->b = p->a + 1;\n    if (x <= 0)\n        return 0;\n    return (p->a + 1) * 2;\n',
                  '\n    int t;\n    t = p->a;\n    t += 1;\n    q->b = t;\n    if (0 < x)\n    {\n        return 2 * t;\n    }\n'
                  '    else\n    {\n        return 0;\n    }\n',
                  '\n    int t = p->a + 1;\n    q->b = t;\n    return x > 0 ? t * 2 : 0;\n'):
        assert equiv.equivalent(start, other) == (True, ''), other


def test_equiv_sees_changed_arguments_swapped_arms_and_moved_reads():
    start = '\n    if (c)\n        f(a, 1);\n    else\n        f(a, 0);\n'
    assert equiv.equivalent(start, '\n    if (c)\n        f(a, 0);\n    else\n        f(a, 1);\n')[0] is False
    assert equiv.equivalent(start, '\n    if (c)\n        f(1, a);\n    else\n        f(a, 0);\n')[0] is False
    # a read moved past a store to the same member is another value
    assert equiv.equivalent('\n    v = p->x;\n    q->x = 0;\n    r->y = v;\n',
                            '\n    q->x = 0;\n    v = p->x;\n    r->y = v;\n')[0] is False
    # past a store to another member it is the same
    assert equiv.equivalent('\n    v = p->x;\n    q->z = 0;\n    r->y = v;\n',
                            '\n    q->z = 0;\n    v = p->x;\n    r->y = v;\n')[0] is True


def test_equiv_reads_loops_and_says_when_it_cannot_read():
    a = '\n    for (i = 0; i < n; i++)\n    {\n        s += v[i];\n    }\n    return s;\n'
    b = '\n    i = 0;\n    while (i < n)\n    {\n        s += v[i];\n        i++;\n    }\n    return s;\n'
    assert equiv.equivalent(a, b)[0] is True
    assert equiv.equivalent(a, '\n    goto out;\nout:\n    return s;\n')[0] is None


# ------------------------------------------------------------------ mine

def test_mine_classifies_simple_changes():
    assert mine.classify('\n    a = 1;\n    b = 2;\n', '\n    b = 2;\n    a = 1;\n') == {'stmt_reorder'}
    assert 'compare_flip' in mine.classify('\n    if (a < b) f();\n', '\n    if (b > a) f();\n')
    assert 'test_form' in mine.classify('\n    if (x) f();\n', '\n    if (x > 0) f();\n')
    assert 'split_expr' in mine.classify('\n    x = a + b;\n', '\n    x = a;\n    x += b;\n')
    assert mine.classify('\n    int a;\n    int b;\n    f(a, b);\n', '\n    int b;\n    int a;\n    f(a, b);\n') == {'decl_move'}


def test_equiv_accepts_a_call_argument_hoisted_into_a_local():
    start = "\n    value = f(value, g(size, 1.0f), 0.5f);\n"
    hoisted = "\n    float target = g(size, 1.0f);\n    value = f(value, target, 0.5f);\n"
    assert equiv.equivalent(start, hoisted)[0] is True


def test_negation_needs_no_parentheses_and_reads_arrows():
    from xbx.workbench.permute_lib import _negate
    assert _negate('((T *)o)->f(x)') == '!((T *)o)->f(x)'
    assert _negate('p->q[3]') == '!p->q[3]'
    assert _negate('p->x < 3') == 'p->x >= 3'
    assert _negate('a & 1') == '!(a & 1)'


def test_equiv_reads_a_32_bit_cast_of_bit_operations_as_the_same_value():
    start = "\n    int value = (alpha << 24) | color;\n    f(1, value);\n"
    cast = "\n    int value = (alpha << 24) | color;\n    f(1, (unsigned int)value);\n"
    assert equiv.equivalent(start, cast)[0] is True
    assert equiv.equivalent("\n    f(1, x);\n", "\n    f(1, (unsigned int)x);\n")[0] is False


def test_equiv_reads_a_member_back_from_its_pending_store():
    start = "\n    if (d < 5) {\n        yaw = r + n + 0x71c;\n    }\n    f(yaw);\n"
    split = "\n    if (d < 5) {\n        yaw = r + n;\n        yaw += 0x71c;\n    }\n    f(yaw);\n"
    assert equiv.equivalent(start, split)[0] is True


def test_equiv_lets_a_read_move_across_a_call_but_not_a_store():
    start = "\n    int v = this->a;\n    g();\n    f(v);\n"
    moved = "\n    g();\n    int v = this->a;\n    f(v);\n"
    assert equiv.equivalent(start, moved)[0] is True
    store = "\n    this->a = 1;\n    g();\n"
    assert equiv.equivalent(store, "\n    g();\n    this->a = 1;\n")[0] is False


def test_equiv_reads_operator_functions():
    body = '\n    p->frame = (Frame *)operator new(0x6c);\n    p->frame->operator=(q);\n    ::operator delete[](r);\n'
    assert equiv.equivalent(body, body)[0] is True
    other = body.replace('0x6c', '0x70')
    same, why = equiv.equivalent(body, other)
    assert same is False and 'operator new' in why


# ------------------------------------------------------------------ the lanes' hand levers: fills, sign tests, chains, flags

class Arrays(Cx):
    """Cx with the arrays a declaration text gives (what arrays_of reads from the unit's context)."""
    def __init__(self, types, decls):
        super().__init__(types)
        self.arrays = equiv.array_table(decls)


DECLS = 'struct Scene { int cells[16]; unsigned char rows[4][0x14]; Item items[12]; float v[3]; };'


def facts(cx):
    return equiv.Facts(getattr(cx, 'arrays', {}), lambda t: cx.etype(t, ''))


def test_array_table_reads_members_locals_and_leaves_out_parameters_and_clashes():
    t = equiv.array_table('struct A { int cells[16]; char m[4][0x14]; Foo *ptrs[2]; int both[3]; };\n'
                          'void f(int param[4]);\nextern Rec table[];\nstruct B { int *both; };\n')
    assert t['cells'] == ('int', (16,)) and t['m'] == ('char', (4, 20)) and t['ptrs'] == ('Foo *', (2,))
    assert t['table'] == ('Rec', (None,))
    assert 'param' not in t and 'both' not in t


def test_zero_fill_loop_and_memset_both_ways_and_equivalent():
    cx = Arrays({'p->cells[0]': 'int'}, DECLS)
    loop = '\n    int i;\n    for (i = 0; i < 16; i++)\n    {\n        p->cells[i] = 0;\n    }\n    f();\n'
    out = bodies(levers.zero_fill, loop, cx)
    assert out == ['\n    memset(p->cells, 0, sizeof(p->cells));\n    f();\n']      # the counter's lone declaration goes too
    assert equiv.equivalent(loop, out[0], facts=facts(cx))[0] is True
    assert legal.legal(out[0], loop) is None
    back = bodies(levers.zero_fill, out[0], cx)
    assert back and 'p->cells[i] = 0;' in back[0] and 'i < 0x10' in back[0]
    assert equiv.equivalent(out[0], back[0], facts=facts(cx))[0] is True
    # elements that are not scalars: a memset per element
    per = bodies(levers.zero_fill, '\n    memset(p->items, 0, sizeof(p->items));\n', cx)
    assert per and 'memset(&p->items[i], 0, sizeof(p->items[i]));' in per[0]
    assert equiv.equivalent('\n    memset(p->items, 0, sizeof(p->items));\n', per[0], facts=facts(cx))[0] is True


def test_zero_fill_without_the_declaration_spells_the_count_and_equiv_refuses_a_short_fill():
    cx = Arrays({}, '')
    loop = '\n    for (int i = 0; i < 9; i++)\n    {\n        buf[i] = 0;\n    }\n'
    out = bodies(levers.zero_fill, loop, cx)
    assert out == ['\n    memset(buf, 0, 9 * sizeof(buf[0]));\n']
    assert equiv.equivalent(loop, out[0])[0] is True
    assert equiv.equivalent(loop, '\n    memset(buf, 0, 8 * sizeof(buf[0]));\n')[0] is False
    # sizeof a pointer is not the array's: not read as a fill without the declaration
    assert equiv.equivalent(loop, '\n    memset(buf, 0, sizeof(buf));\n')[0] is not True
    # the counter read after the loop keeps the loop
    assert not bodies(levers.zero_fill, '\n    int i;\n    for (i = 0; i < 4; i++)\n    {\n        a[i] = 0;\n    }\n    g(i);\n', cx)


def test_zero_rows_per_row_memset_and_one_memset_of_the_2d_array():
    cx = Arrays({}, DECLS)
    rows = '\n    for (int j = 0; j < 4; j++)\n    {\n        memset(p->rows[j], 0, 0x14);\n    }\n'
    out = bodies(levers.zero_rows, rows, cx)
    assert out == ['\n    memset(p->rows, 0, sizeof(p->rows));\n']
    assert equiv.equivalent(rows, out[0], facts=facts(cx))[0] is True
    back = bodies(levers.zero_rows, out[0], cx)
    assert back and 'memset(p->rows[j], 0, sizeof(p->rows[j]));' in back[0]
    assert equiv.equivalent(out[0], back[0], facts=facts(cx))[0] is True
    # a row only partly cleared is not the whole array
    assert equiv.equivalent(rows.replace('0x14', '0x13'), out[0], facts=facts(cx))[0] is False


def test_copy_fill_loop_memcpy_and_struct_copy():
    cx = Arrays({'p->v[0]': 'float', 'q->v[0]': 'float', 'a': 'Vector3', 'b': 'Vector3', 'n[0]': 'short'}, DECLS)
    body = '\n    for (int k = 0; k < 3; k++)\n    {\n        p->v[k] = q->v[k];\n    }\n    a = b;\n'
    out = bodies(levers.copy_fill, body, cx)
    assert '\n    memcpy(p->v, q->v, sizeof(p->v));\n    a = b;\n' in out
    assert any('memcpy(&a, &b, sizeof(a));' in b for b in out)
    assert all(equiv.equivalent(body, b, facts=facts(cx))[0] is True for b in out)
    back = bodies(levers.copy_fill, '\n    memcpy(p->v, q->v, sizeof(p->v));\n    memcpy(&a, &b, sizeof(a));\n', cx)
    assert any('p->v[i] = q->v[i];' in b for b in back) and any('    a = b;' in b for b in back)
    # another element type converts: not a copy of the bytes
    assert not bodies(levers.copy_fill, '\n    for (int k = 0; k < 3; k++)\n    {\n        p->v[k] = n[k];\n    }\n', cx)
    assert equiv.equivalent('\n    a = b;\n', '\n    memcpy(&a, &b, sizeof(a));\n')[0] is not True   # types unknown


def test_split_expr_gives_the_multiply_and_add_forms():
    cx = Cx({'a': 'int', 'b': 'int', 'x': 'int', 'c': 'int'})
    out = bodies(levers.split_expr, '\n    a = b * 12;\n', cx)
    assert '\n    a = b;\n    a *= 12;\n' in out
    out = bodies(levers.split_expr, '\n    x = a * 12 + c;\n', cx)
    assert '\n    x = a * 12;\n    x += c;\n' in out
    assert equiv.equivalent('\n    x = a * 12 + c;\n', '\n    x = a * 12;\n    x += c;\n')[0] is True
    assert bodies(levers.merge_expr, '\n    x = a * 12;\n    x += c;\n') == ['\n    x = a * 12 + c;\n']


def test_else_if_chain_both_ways():
    nested = ('\n    if (a)\n    {\n        f();\n    }\n    else\n    {\n        if (b)\n        {\n            g();\n        }\n'
              '        else\n        {\n            h();\n        }\n    }\n')
    chain = '\n    if (a)\n    {\n        f();\n    }\n    else if (b)\n    {\n        g();\n    }\n    else\n    {\n        h();\n    }\n'
    assert bodies(levers.else_if_chain, nested) == [chain]
    assert nested in bodies(levers.else_if_chain, chain)
    assert equiv.equivalent(nested, chain)[0] is True
    # an else block with more than the if is left alone
    assert not bodies(levers.else_if_chain, nested.replace('        if (b)', '        k();\n        if (b)'))


def test_sign_test_only_on_signed_ints_and_in_conditions():
    cx = Cx({'x': 'int', 'u': 'unsigned int', 'p->flags': 'long'})
    body = '\n    if (x < 0 && y)\n    {\n        f();\n    }\n    if (u < 0)\n    {\n        g();\n    }\n    r = x < 0;\n'
    out = bodies(levers.sign_test, body, cx)
    assert out == ['\n    if (x & 0x80000000 && y)\n    {\n        f();\n    }\n    if (u < 0)\n    {\n        g();\n    }\n    r = x < 0;\n']
    assert equiv.equivalent(body, out[0], facts=facts(cx))[0] is True
    assert equiv.equivalent(body, out[0])[0] is False            # without the types it is not read
    back = bodies(levers.sign_test, '\n    if (!(p->flags & 0x80000000))\n    {\n        f();\n    }\n', cx)
    assert '\n    if (p->flags >= 0)\n    {\n        f();\n    }\n' in back
    # an unsigned value: the mask is not a sign test
    assert equiv.equivalent('\n    if (u & 0x80000000)\n        g();\n', '\n    if (u < 0)\n        g();\n', facts=facts(cx))[0] is False


def test_found_flag_both_ways():
    dup = ('\n    if (a)\n    {\n        f();\n        t(1);\n    }\n    else if (b)\n    {\n        g();\n        t(1);\n    }\n'
           '    else\n    {\n        h();\n    }\n    return 0;\n')
    out = bodies(levers.found_flag, dup)
    assert len(out) == 1
    flag = out[0]
    assert 'int found = 0;' in flag and flag.count('found = 1;') == 2 and flag.count('t(1);') == 1 and 'if (found)' in flag
    assert equiv.equivalent(dup, flag)[0] is True
    assert dup in bodies(levers.found_flag, flag)
    # every arm ending the same is tail_out_of_arms' work, not a flag
    assert not bodies(levers.found_flag, dup.replace('        h();\n', '        h();\n        t(1);\n'))


def test_found_flag_inside_a_loop_and_not_past_a_local_of_its_arm():
    body = ('\n    for (i = 0; i < n; i++)\n    {\n        if (k == 3)\n        {\n            a[i] = 5;\n            f(i);\n        }\n'
            '        else if (k == 4)\n        {\n            a[i] = 6;\n            f(i);\n        }\n        g();\n    }\n')
    out = bodies(levers.found_flag, body)
    assert out and all(equiv.equivalent(body, b)[0] is True for b in out)   # the dead flag does not split paths
    local = ('\n    if (c)\n    {\n        T *t = get();\n        use(t);\n    }\n    else if (d)\n    {\n        T *t = get();\n'
             '        use(t);\n    }\n')
    assert not bodies(levers.found_flag, local)


def test_found_flag_not_for_a_tail_of_one_arm():
    # int found = 0; if (c) { x(); found = 1; } if (found) return;  names nothing repeated: steering only
    one = '\n    if (c)\n    {\n        x();\n        return;\n    }\n    y();\n'
    assert not bodies(levers.found_flag, one)
    one_of_three = ('\n    if (a)\n    {\n        f();\n        t(1);\n    }\n    else if (b)\n    {\n        g();\n    }\n'
                    '    else\n    {\n        h();\n    }\n')
    assert not bodies(levers.found_flag, one_of_three)
    # the way back (a flag already in the source, set in one arm) still removes it
    flag = '\n    int found = 0;\n    if (c)\n    {\n        x();\n        found = 1;\n    }\n    if (found)\n    {\n        return;\n    }\n    y();\n'
    assert bodies(levers.found_flag, flag)


def test_equiv_keeps_few_summaries_and_the_start_stays_cached():
    # a search compares many one-off candidates with one start: a big cache of ~30 MB summaries ran a
    # search of 0x131720 out of its 2 GB memgate cap (round 58); the start must still be a cache hit
    assert equiv._summary.cache_info().maxsize <= 16
    equiv._summary.cache_clear()
    start = 'int x = a;\nif (x) {\n    f();\n}\nreturn x;'
    for k in range(40):
        equiv.equivalent(start, start.replace('return x;', 'return x + %d - %d;' % (k, k)))
    assert equiv._summary.cache_info().currsize <= equiv.SUMMARY_CACHE
    hits = equiv._summary.cache_info().hits
    equiv.equivalent(start, start.replace('f();', 'f(); ;'))
    assert equiv._summary.cache_info().hits > hits


def test_equiv_enters_one_case_of_a_switch_on_a_known_counter():
    # 0x3AED0 (round 58): a switch on the counter of an unrolled loop forked into every case on every pass
    loop = '''for (unsigned int j = 0; j < 4; j++) {
    for (unsigned int k = 0; k < 5; k++) {
        switch (j) {
        case 1:
            p[i + 1][k] = 5 - k;
            break;
        default:
            p[i + j][k] = 0x30570 + k * 0xe10;
            break;
        }
    }
}'''
    assert len(equiv.summary_uncached(loop)) == 1
    unrolled = loop.replace('switch (j) {', 'switch (j) {\n        case 3:\n            p[i + 3][k] = 0x30570 + k * 0xe10;\n            break;')
    assert equiv.equivalent(loop, unrolled)[0] is True          # case 3 does what default did
    wrong = loop.replace('5 - k', '6 - k')
    assert equiv.equivalent(loop, wrong)[0] is False
    fall = loop.replace('            p[i + 1][k] = 5 - k;\n            break;', '            p[i + 1][k] = 5 - k;')
    assert equiv.equivalent(loop, fall)[0] is False             # case 1 now falls into default
    # a selector that is not known still forks
    open_ = 'switch (x) {\ncase 1:\n    f();\n    break;\ndefault:\n    g();\n    break;\n}'
    assert len(equiv.summary_uncached(open_)) == 2
