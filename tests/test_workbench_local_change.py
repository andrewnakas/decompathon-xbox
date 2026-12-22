"""equiv.local_change: a change proven from the changed statements alone, and the cases it must leave to the
check of the whole body."""
import pytest

from xbx.workbench import equiv

START = '''
    int total = first();
    int kind = 0;
    while (total > 0)
    {
        kind = next(kind);
        if (kind == 3)
        {
            data_00020000 = total;
            data_00020004 = kind;
        }
        total--;
    }
    data_00020008 = kind;
    return total;
'''


def local(old, new, start=START, **how):
    assert old in start
    return equiv.local_change(start, start.replace(old, new), facts=equiv.Facts({}, None, None, None, {'p': 'int *'}), **how)


def test_a_change_inside_one_arm_of_a_loop_is_proven_there(monkeypatch):
    monkeypatch.setattr(equiv, 'summary', None)                 # never needed
    assert local('data_00020004 = kind;', 'int copy = kind;\n            data_00020004 = copy;')
    assert local('kind == 3', '3 == kind')
    assert local('total--;', 'total = total - 1;')
    assert local('kind = next(kind);', 'for (int pass = 0; pass < 1; pass++)\n            kind = next(kind);')
    assert local('data_00020008 = kind;\n    return total;', 'int result = total;\n    data_00020008 = kind;\n    return result;')


@pytest.mark.parametrize('old, new', [
    ('data_00020004 = kind;', 'data_00020004 = kind;\n            kind = 0;'),       # kind is read after the arm
    ('data_00020004 = kind;', 'data_00020004 = kind;\n            break;'),
    ('kind = next(kind);', 'kind = next(kind);\n        kind = next(kind);'),
    ('kind = next(kind);', 'int other = next(kind);'),                               # what the next pass reads
    ('total--;', 'total -= 2;'),
    ('int kind = 0;', 'int kind = 1;'),
    ('total > 0', 'total >= 0'),
    ('return total;', 'return kind;'),
])
def test_what_code_further_on_would_notice_is_not_proven(old, new):
    assert not local(old, new)


def test_a_local_whose_address_is_kept_is_left_to_the_whole_check():
    kept = START.replace('int kind = 0;', 'int kind = 0;\n    int *at = &kind;').replace('total--;', 'touch(at);\n        total--;')
    assert not local('data_00020004 = kind;', 'int copy = kind;\n            data_00020004 = copy;', kept)
    array = START.replace('int kind = 0;', 'int kind = 0;\n    int list[4];\n    int *at = list;')
    assert not local('data_00020004 = kind;', 'int copy = kind;\n            data_00020004 = copy;', array)
    passed = START.replace('int kind = 0;', 'int kind = 0;\n    int list[4];\n    fill(list, &kind);')
    assert local('data_00020004 = kind;', 'int copy = kind;\n            data_00020004 = copy;', passed)


def test_a_dead_store_in_the_changed_run_is_no_difference_unless_read():
    assert local('data_00020004 = kind;', 'data_00020004 = kind;\n            int unused = kind;')
    text = START.replace('data_00020008 = kind;', 'data_00020008 = 1;').replace('kind = next(kind);', 'kind = next(1);')
    assert local('data_00020008 = 1;', 'kind = 5;\n    data_00020008 = 1;', text)
    assert not local('data_00020008 = 1;', 'total = 5;\n    data_00020008 = 1;', text)


def test_a_declaration_without_a_value_may_stand_anywhere(monkeypatch):
    text = START.replace('int kind = 0;', 'int kind = 0;\n    int left;').replace('total--;', 'left = total - 1;\n        total = left;')
    moved = text.replace('    int left;\n', '', 1).replace('        kind = next(kind);', '        int left;\n        kind = next(kind);')
    monkeypatch.setattr(equiv, 'Runner', None)                  # nothing is run
    assert equiv.local_change(text, moved)
    monkeypatch.undo()
    assert not equiv.local_change(text, moved.replace('int left;', 'short left;'))
