"""`xbx riders`: reading declarations out of unit texts and composing a caller
with a callee's whole unit. No game file, no compiler."""
import re

import pytest

from xbx.workbench import riders

CALLER = '''/* fuzzy: 98.2 */
struct Vector3 { float x; float y; float z; };
struct Player {
    virtual void slot0();
    int func_00001000(int id, const Vector3 &at);   // func_00001000(no, declaration, here)
    static void func_00002000(void *data);
    void func_00003000();
};
void __stdcall func_00004000(int values[], unsigned int count);

void Player::func_00003000()
{
    Vector3 at;
    func_00001000(1, at);
}
'''

CALLEE = '''void *operator new(unsigned int size);

struct Point { float v[3]; };
struct Player {
    int func_00001000(int id, Point *at);
};

// The callee.
int Player::func_00001000(int id, Point *at)
{
    return id ? func_00001000(id - 1, at) : 0;
}
'''


def test_declarations_finds_members_statics_and_free_functions():
    d, = riders.declarations(CALLER, 'func_00001000')
    assert (d['cls'], d['ret'], d['params'], d['body']) == ('Player', 'int', ['int id', 'const Vector3 &at'], None)
    d, = riders.declarations(CALLER, 'func_00002000')
    assert d['static'] and d['ret'] == 'void'
    d, = riders.declarations(CALLER, 'func_00004000')
    assert (d['cls'], d['conv'], len(d['params'])) == (None, '__stdcall', 2)


def test_a_call_is_not_a_declaration():
    assert len(riders.declarations(CALLER, 'func_00001000')) == 1


def test_the_definition_is_found_behind_its_declaration():
    first, second = riders.declarations(CALLEE, 'func_00001000')
    assert first['body'] is None and second['body'] and second['cls'] == 'Player'


@pytest.mark.parametrize('text, kind', [
    ('int count', ('val', 'int')), ('unsigned int', ('val', 'unsigned int')), ('const Node *node', ('ptr', 'const Node *')),
    ('Vector3 &at', ('ref', 'Vector3')), ('int values[4]', ('ptr', 'int *')), ('Pair pair', ('obj', 'Pair')),
    ('int count = 0', ('val', 'int')),
])
def test_kind(text, kind):
    assert riders.kind(text) == kind


@pytest.mark.parametrize('text', ['...', 'void (*call)(int)', 'float m[4][4]'])
def test_parameters_it_does_not_read_are_refused(text):
    with pytest.raises(riders.No):
        riders.kind(text)


def test_compose_puts_the_callee_s_types_in_a_namespace_and_forwards_to_it():
    out = riders.compose(CALLER, [('func_00001000', CALLEE)])
    assert 'fuzzy' not in out
    head, inner = out.split('namespace r0 {')
    assert 'operator new' in head and 'operator new' not in inner        # allocation functions stay global
    assert 'func_00001000__b(id - 1, at)' in inner                       # the recursion stays in the body
    assert re.search(r'^int  ?Player::func_00001000\(int a0, const Vector3 &a1\) ', out, re.M)
    assert '(const void *)&a1' in out                                    # a reference here, a pointer there


def test_compose_refuses_what_it_cannot_forward():
    with pytest.raises(riders.No, match='parameter counts'):
        riders.compose(CALLER, [('func_00001000', CALLEE.replace('int id, Point *at', 'int id'))])
    with pytest.raises(riders.No, match='does not declare'):
        riders.compose(CALLER, [('func_00009999', CALLEE)])
    composed = riders.compose(CALLER, [('func_00001000', CALLEE)])
    with pytest.raises(riders.No, match='already'):
        riders.compose(composed, [('func_00001000', CALLEE)])


def test_chain_stops_at_functions_it_has_seen():
    units = {1: 'int func_00000002(int a);\nint func_00000001(int a) { return func_00000002(a); }\n',
             2: 'int func_00000001(int a);\nint func_00000002(int a) { return a ? func_00000001(a) : 0; }\n'}
    read = lambda a: (units.get(a), True)                                # noqa: E731
    text, n = riders.chain(1, {1: [2], 2: [1]}, lambda x, c: True, 3, {1}, read)
    assert n == 1 and text.count('namespace r0') == 1


def test_call_table():
    calls, callers = riders.call_table({1: {'calls': '00000002 00000003 00000002'}, 2: {'calls': ''}, 3: {}})
    assert calls == {1: [2, 3], 2: [], 3: []} and callers == {2: {1}, 3: {1}}


def test_best_wants_an_improvement():
    v = lambda dist, match=False: dict(dist=dist, sem=0, lock=0, match=match)   # noqa: E731
    base = (1, 'as it is', v(4), '')
    assert riders.best([base, (1, 'A', v(4), ''), (1, 'B', None, 'error')]) is None
    assert riders.best([base, (1, 'A', v(2), ''), (1, 'B', v(0, True), '')])[1] == 'B'


def test_compose_keeps_operator_new_and_delete_calls_in_the_body():
    callee = CALLEE.replace('void *operator new(unsigned int size);',
                            'void *__cdecl operator new(unsigned int size);\nvoid __cdecl operator delete(void *memory) throw();')
    callee = callee.replace('    return id ?', '    Point *p = (Point *)operator new(sizeof(Point));\n    operator delete(p);\n    return id ?')
    head, inner = riders.compose(CALLER, [('func_00001000', callee)]).split('namespace r0 {')
    assert 'operator new(unsigned int size);' in head and 'throw();' in head   # declarations move up
    assert '(Point *)operator new(sizeof(Point));' in inner                    # calls stay in the body
    assert 'operator delete(p);' in inner and 'operator delete(p);' not in head


NESTED_CALLER = '''struct List {
    struct Node { Node *next; int value; };
    struct iterator { Node *node; iterator(Node *n) : node(n) {} };
    Node *head;
    Node *func_00002000(Node *next, int value);
    iterator func_00003000(Node *at);
    void push(int value) { head = func_00002000(head, value); func_00003000(head); }
};
'''

NESTED_CALLEE = '''struct List {
    struct Node { Node *next; int value; };
    struct iterator { Node *node; iterator(Node *n) : node(n) {} };
    Node *head;
    Node *func_00002000(Node *next, int value);
    iterator func_00003000(Node *at);
};

List::Node *List::func_00002000(Node *next, int value)
{
    Node *node = next;
    node->value = value;
    return node;
}

List::iterator List::func_00003000(Node *at)
{
    return iterator(at->next);
}
'''


def test_compose_qualifies_types_nested_in_the_class():
    # the adapter sits at namespace scope and the forwarder's result type before List::: both need List::Node
    text = riders.compose(NESTED_CALLER, [('func_00002000', NESTED_CALLEE)])
    adapter = [l for l in text.splitlines() if 'func_00002000__a(' in l and l.startswith('__forceinline')][0]
    assert '(List::Node *)a0' in adapter
    assert re.search(r'^List::Node \*\s+List::func_00002000\(', text, re.M)


def test_compose_returns_a_class_without_a_default_constructor():
    text = riders.compose(NESTED_CALLER, [('func_00003000', NESTED_CALLEE)])
    fwd = [l for l in text.splitlines() if 'List::func_00003000(' in l and '{' in l and 'r0::' in l][0]
    assert 'iterator out;' not in fwd and 'char raw[sizeof(' in fwd


MAKER = '''/* fuzzy: 90.0 */
/* sym: ??0Shot@@QAE@PAUNode@@HPBUVector3@@@Z = 0x00005000 */
/* sym: ??1Shot@@UAE@XZ = 0x00006000 */
/* sym: ??0Node@@QAE@PAU0@H@Z = 0x00007000 */
struct Vector3 { float x; float y; float z; };
struct Node { Node(Node *owner, int id); virtual ~Node(); };
struct Shot : Node {
    Shot(Node *owner, int id, const Vector3 *at);
    virtual ~Shot();
    Vector3 at;
};
Shot *func_00001000(Node *owner, Vector3 *at) { return new Shot(owner, 1, at); }
'''

SHOT = '''/* sym: ??0Object_5000@@QAE@PAUBase@@HPAUVector3@@@Z = 0x00005000 */
/* sym: ??0Base@@QAE@PAU0@H@Z = 0x00007000 */
/* sym: ??_7Object_5000@@6B@ = 0x00020000 */
struct Vector3 { float x; float y; float z; };
struct Base { Base(Base *owner, int id); virtual ~Base(); };
struct Object_5000 : Base {
    Object_5000(Base *owner, int id, Vector3 *at);
    virtual ~Object_5000();
    Vector3 at;
};

Object_5000::Object_5000(Base *owner, int id, Vector3 *where) : Base(owner, id)
{
    at = *where;   // }
}
'''


def test_the_constructor_a_sym_line_names():
    assert riders.special(MAKER, 0x5000) == (False, 'Shot')
    assert riders.special(MAKER, 0x6000) == (True, 'Shot')
    assert riders.special(MAKER, 0x8000) is None
    assert [len(d['params']) for d in riders.member(MAKER, 'Shot', False)] == [3]
    assert len(riders.member(MAKER, 'Shot', True)) == 1


def test_a_constructor_rides_in_a_namespace_of_its_own():
    out = riders.compose(MAKER, [('func_00005000', SHOT)])
    assert 'namespace r0 {' in out and '__forceinline Object_5000::Object_5000(Base *owner' in out
    assert re.search(r'^Shot::Shot\(.*\) : Node\(\(Node \*\)0, \(int\)0\) \{ r0::member_00005000__a\(', out, flags=re.M)
    assert out.count('sym:') == 3                            # the caller's only


def test_a_constructor_in_the_callers_types():
    out = riders.pasted(MAKER, 0x5000, SHOT)
    assert 'Shot::Shot(Node *owner, int id, Vector3 *where) : Node(owner, id)' in out
    assert out.endswith('// }\n}\n')
    assert '??_7Object_5000' in out and out.count('??0Node') == 1
    with pytest.raises(riders.No, match='already'):
        riders.pasted(out, 0x5000, SHOT)


def test_a_member_the_caller_does_not_name_is_skipped():
    with pytest.raises(riders.No, match='does not declare'):
        riders.compose(MAKER, [('func_00007700', SHOT)])
    with pytest.raises(riders.No, match='no definition'):    # its destructor is only declared
        riders.compose(MAKER, [('func_00006000', '/* sym: ??1Object_5000@@UAE@XZ = 0x00006000 */\n' + SHOT)])
    with pytest.raises(riders.No, match='parameter counts'):
        riders.compose(MAKER.replace('int id, const Vector3 *at', 'const Vector3 *at'), [('func_00005000', SHOT)])


def test_placement_new_is_defined_once():
    one = riders.compose(MAKER, [('func_00005000', SHOT)])
    text = MAKER.replace('Shot *func', '/* sym: ??0Shot@@QAE@H@Z = 0x00005500 */\nShot *func').replace(
        'virtual ~Shot', 'Shot(int id);\n    virtual ~Shot')
    other = SHOT.replace('0x00005000', '0x00005500')
    assert one.count(riders.PLACEMENT) == 1
    behind = riders.compose(MAKER, [('func_00005000', one.replace('0x00005000', '0x00005100') + SHOT)])
    assert behind.count(riders.PLACEMENT) == 1 and behind.index(riders.PLACEMENT) < behind.index('namespace r0')
    two = riders.compose(text, [('func_00005000', SHOT), ('func_00005000', other.replace('0x00005500', '0x00005000'))])
    assert two.count(riders.PLACEMENT) == 1
