"""`xbx bisim` (xbx/workbench/bisim.py) on hand-assembled retail code and hand-built objects: what it must
flag (a constant one ulp off, a compare that differs only for a NaN) and what it must not (registers, block
order, branch sense, a constant spelled by our object against the same value in retail's .rdata).
No game file, no compiler."""
import struct

from xbx import coff, match, units
from xbx.workbench import bisim

import cofftool

FUNC, RDATA = 0x11000, 0x20000
NAME = '?func_00011000@@YAMPAM@Z'


def f32(x):
    return struct.pack('<f', x)


def run(retail, ours, relocs, constants, rdata):
    """bisim of our code (relocs: (offset, constant name)) against retail's code at FUNC, with retail's
    .rdata at RDATA. constants: name -> bytes, each its own COMDAT section in our object."""
    image = cofftool.Image([('.text', FUNC, retail + bytes(0x100), 0), ('.rdata', RDATA, rdata, 0)])
    project = cofftool.Project(image, {FUNC: len(retail)})
    sections = [dict(name='.text', data=ours, flags=cofftool.TEXT, comdat=1,
                     relocs=[(o, n, coff.REL_DIR32) for o, n in relocs])]
    symbols = [dict(name=NAME, section=1, type=cofftool.FUNCTION)]
    for k, (name, data) in enumerate(constants.items(), 2):
        sections.append(dict(name='.rdata', data=data, flags=cofftool.RDATA, comdat=2))
        symbols.append(dict(name=name, section=k))
    obj = coff.Coff(cofftool.build(sections, symbols))
    unit = units.parse('', 'src/nonmatching/func_00011000.cpp')
    matcher = match.Matcher(project)
    verdict = matcher.compare(obj, unit)
    return bisim.run(project, matcher, unit, verdict)


def flagged(result):
    return bool(result['flagged'] or result['only_retail'] or result['only_ours'])


def test_fpu_outcomes():
    assert bisim.fpu_outcomes('jp', 0x05) == {'eq', 'gt', 'un'}      # x < c, skip arm
    assert bisim.fpu_outcomes('jne', 0x01) == {'lt', 'un'}           # !(x >= c)
    assert bisim.fpu_outcomes('je', 0x41) == {'gt'}                  # x <= c, skip arm
    assert bisim.fpu_outcomes('jnp', 0x44) == {'eq'}                 # x == c
    assert bisim.fpu_outcomes('jg', 0x41) is None


def test_a_float_constant_one_ulp_off_is_flagged():
    # retail: fld [esp+4]; fmul [0x20000] (182.04445f = 0x43360B61); ret
    retail = bytes.fromhex('d9442404 d80d') + struct.pack('<I', RDATA) + bytes.fromhex('c3')
    # ours: the same, with the constant spelled 182.04444f (0x43360B60) in our object
    ours = bytes.fromhex('d9442404 d80d 00000000 c3')
    r = run(retail, ours, [(6, '__real@43360b60')], {'__real@43360b60': struct.pack('<I', 0x43360B60)},
            struct.pack('<I', 0x43360B61))
    assert flagged(r)
    assert [d.kind for d in r['flagged']] == ['value']               # the control flow agrees
    assert r['only_retail'] == ['=4:43360b61'] and r['only_ours'] == ['=4:43360b60']
    lines = bisim.report_lines(r, 'test')
    assert any('=4:43360b61 (182.04445' in l for l in lines)


def test_a_compare_that_differs_only_for_nan_is_flagged():
    # retail `return x < c;`: test ah, 5; jp -> 0 (taken for eq, gt, unordered)
    retail = (bytes.fromhex('d9442404 d81d') + struct.pack('<I', RDATA)
              + bytes.fromhex('dfe0 f6c405 7a06 b801000000 c3 33c0 c3'))
    # ours `return !(x >= c);`: test ah, 1; jne -> 1 (taken for lt, unordered)
    ours = bytes.fromhex('d9442404 d81d 00000000 dfe0 f6c401 7503 33c0 c3 b801000000 c3')
    r = run(retail, ours, [(6, '__real@00000000')], {'__real@00000000': f32(0.0)}, f32(0.0))
    kinds = [d.kind for d in r['flagged']]
    assert kinds == ['nan']
    d = r['flagged'][0]
    assert 'eq,gt,un' in d.retail[0] and 'eq,gt' in d.ours[0] and 'un' not in d.ours[0].split('for ')[1]
    assert not r['only_retail'] and not r['only_ours']


def test_codegen_only_differences_are_not_flagged():
    # float f(Item *item) { return item ? item->value * 2.0f : 0.0f; }
    # retail: eax, the null case last, the shared ret reached by a jmp, 2.0f read from its .rdata
    retail = (bytes.fromhex('8b442404 85c0 740b d94008 d80d') + struct.pack('<I', RDATA + 4)
              + bytes.fromhex('eb02 d9ee c3'))
    # ours: ecx, the branch inverted, the null case first, 2.0f from our own constant
    ours = bytes.fromhex('8b4c2404 85c9 7503 d9ee c3 d94108 d80d 00000000 c3')
    r = run(retail, ours, [(0x10, '__real@40000000')], {'__real@40000000': f32(2.0)}, f32(0.0) + f32(2.0))
    assert not flagged(r), bisim.report_lines(r, 'test')
    assert r['pairs'] >= 3


def test_a_different_field_is_flagged():
    retail = bytes.fromhex('8b442404 8b4008 c3')                    # return item->field_08
    ours = bytes.fromhex('8b4c2404 8b410c c3')                      # return item->field_0c
    r = run(retail, ours, [], {}, bytes(4))
    assert r['only_retail'] == ['4:[0x8]'] and r['only_ours'] == ['4:[0xc]']


def test_an_inverted_integer_test_is_flagged():
    # retail: if (flag) return 1; return 0;   ours: if (!flag) return 1; return 0;  (same layout, je vs jne)
    retail = bytes.fromhex('8b442404 85c0 7406 b801000000 c3 33c0 c3')
    ours = bytes.fromhex('8b442404 85c0 7506 b801000000 c3 33c0 c3')
    r = run(retail, ours, [], {}, bytes(4))
    # the sense flips, so the arms pair crosswise and their contents differ: 1 against 0
    assert [d.kind for d in r['flagged']] == ['value', 'value']
    assert not r['only_retail'] and not r['only_ours']              # the function-wide tokens are the same


def _seg(path, retail, ours):
    return bisim.Diff('segment', path, 0, 0, retail, ours, [], [])


def test_a_statement_dropped_from_one_arm_is_flagged():
    # retail `add ebx, 0x20` in two arms of one branch, ours in only the second (the same path as retail's):
    # that path's occurrences pair with each other, so nothing accounts for the one retail has in the first
    diffs = [_seg('entry/t/f', ['add R, 0x20', 'mov R, 4:[R+0x4]'], ['mov R, 4:[R+0x4]', 'nop']),
             _seg('entry/t/t/f', ['add R, 0x20', 'push R'], ['push R', 'add R, 0x20'])]
    out = bisim.unbalanced(diffs)
    assert [(d.path, d.retail, d.ours) for d in out] == [('entry/t/f', ['#0x20'], ['-'])]


def test_a_statement_moved_to_a_deeper_arm_is_still_excused():
    # retail has it in both arms, ours in one arm further down where retail has none: a sunk value
    diffs = [_seg('entry/t/f', ['add R, 0x20', 'push R'], ['push R', 'nop']),
             _seg('entry/t/t', ['add R, 0x20', 'push R'], ['push R', 'nop']),
             _seg('entry/t/t/t', ['push R', 'nop'], ['add R, 0x20', 'push R'])]
    assert bisim.unbalanced(diffs) == []
