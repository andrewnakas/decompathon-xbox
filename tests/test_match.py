"""The matcher and the build gate's linker, checked against each other on a
hand-written object: what the linker writes, the matcher must accept; change
one byte of the image anywhere the unit reaches, and the matcher must refuse."""
import struct

import pytest

from xbx import coff, match, units
from xbx.gates import build as build_gate

import cofftool

FUNC, CALLEE, STRING, GLOBAL = 0x11000, 0x12000, 0x20010, 0x30000
FUNC_NAME = '?func_00011000@@YAHXZ'
STRING_NAME = '??_C@_05CJBACGMB@hello?$AA@'
# push offset "hello"; call func_00012000; mov eax, [data_00030000]; add esp, 4; ret
CODE = bytes.fromhex('68 00000000 e8 00000000 a1 00000000 83c404 c3')


def new_object(code=CODE, extra_sections=(), extra_symbols=(), relocs=None, comdat=1, name=FUNC_NAME):
    relocs = relocs if relocs is not None else [(1, STRING_NAME, coff.REL_DIR32),
                                                 (6, '?func_00012000@@YAXPBD@Z', coff.REL_REL32),
                                                 (11, '?data_00030000@@3HA', coff.REL_DIR32)]
    sections = [dict(name='.text', data=code, flags=cofftool.TEXT, relocs=relocs, comdat=comdat),
                dict(name='.rdata', data=b'hello\0', flags=cofftool.RDATA, comdat=2), *extra_sections]
    symbols = [dict(name=name, section=1, type=cofftool.FUNCTION),
               dict(name=STRING_NAME, section=2),
               dict(name='?func_00012000@@YAXPBD@Z', type=cofftool.FUNCTION),
               dict(name='?data_00030000@@3HA'), *extra_symbols]
    return coff.Coff(cofftool.build(sections, symbols))


def new_project(functions=None):
    image = cofftool.Image([('.text', 0x11000, bytes(0x2000), 0), ('.rdata', 0x20000, bytes(0x100), 0),
                            ('.data', 0x30000, bytes(0x100), 0x100)])
    image.write(CALLEE, b'\xc3')
    return cofftool.Project(image, functions or {FUNC: len(CODE), CALLEE: 1})


def unit_for(text=''):
    return units.parse(text, 'src/funcs/func_00011000.cpp')


def linked(project, obj, unit, name=FUNC_NAME, extra=None):
    """Writes the object into the project's image the way a linker would."""
    blocks = {b.name: b for b in obj.blocks()}
    placement = {blocks[name].key: FUNC, blocks[STRING_NAME].key: STRING, **(extra or {})}
    for addr, data in build_gate.link(project, obj, unit, placement):
        project.image.write(addr, data)
    return placement


@pytest.fixture
def fixture():
    project, obj, unit = new_project(), new_object(), unit_for()
    linked(project, obj, unit)
    return project, obj, unit


def verdict(project, obj, unit, strict=True):
    return match.Matcher(project, strict).compare(obj, unit)


def test_linked_object_matches(fixture):
    project, obj, unit = fixture
    v = verdict(project, obj, unit)
    assert v.ok, v.problems
    assert v.links == {'?func_00012000@@YAXPBD@Z': CALLEE, '?data_00030000@@3HA': GLOBAL}
    assert {name for name, *_ in v.placed} == {FUNC_NAME, STRING_NAME}
    assert project.image.read(FUNC + 1, 4) == struct.pack('<I', STRING)
    assert project.image.read(FUNC + 6, 4) == struct.pack('<i', CALLEE - (FUNC + 10))


def test_one_code_byte(fixture):
    project, obj, unit = fixture
    project.image.write(FUNC + 17, b'\x08')          # add esp, 8
    v = verdict(project, obj, unit)
    assert not v.ok and v.first == 17 and v.differing == 1


def test_one_string_byte(fixture):
    project, obj, unit = fixture
    project.image.write(STRING + 1, b'a')            # "hallo"
    v = verdict(project, obj, unit)
    assert not v.ok and any('differs from retail' in p for p in v.problems)
    assert v.first == -1                             # the function's own bytes are equal


def test_wrong_call_target(fixture):
    project, obj, unit = fixture
    project.image.write(FUNC + 6, struct.pack('<i', CALLEE + 16 - (FUNC + 10)))
    v = verdict(project, obj, unit)
    assert not v.ok and any('retail refers to 0x12010' in p for p in v.problems)


def test_wrong_global(fixture):
    project, obj, unit = fixture
    project.image.write(FUNC + 11, struct.pack('<I', GLOBAL + 4))
    assert not verdict(project, obj, unit).ok


def test_string_elsewhere_still_checked(fixture):
    """Retail may keep the string anywhere; wherever its reference points, the bytes must be it."""
    project, obj, unit = fixture
    project.image.write(0x20040, b'hello\0')
    project.image.write(FUNC + 1, struct.pack('<I', 0x20040))
    assert verdict(project, obj, unit).ok
    project.image.write(FUNC + 1, struct.pack('<I', 0x20080))      # zeros there
    assert not verdict(project, obj, unit).ok


def test_constant_outside_file_backed_data_refused(fixture):
    project, obj, unit = fixture
    project.image.write(FUNC + 1, struct.pack('<I', 0x30100))      # past .data's file-backed bytes
    v = verdict(project, obj, unit)
    assert not v.ok and any('zero-filled' in p for p in v.problems)


def test_unknown_external_strict_and_lenient():
    project = new_project()
    relocs = [(1, STRING_NAME, coff.REL_DIR32), (6, '?Helper@@YAXPBD@Z', coff.REL_REL32),
              (11, '?data_00030000@@3HA', coff.REL_DIR32)]
    obj = new_object(relocs=relocs, extra_symbols=[dict(name='?Helper@@YAXPBD@Z', type=cofftool.FUNCTION)])
    unit = unit_for()
    project.shared_symbols = {'?Helper@@YAXPBD@Z': CALLEE}
    linked(project, obj, unit)
    assert verdict(project, obj, unit).ok                          # the shared table names it
    project.shared_symbols = {}
    strict = verdict(project, obj, unit)
    assert not strict.ok and any('has no address' in p for p in strict.problems)
    lenient = verdict(project, obj, unit, strict=False)
    assert lenient.ok and lenient.assumed == {'?Helper@@YAXPBD@Z': CALLEE}


def test_sym_directive_only_for_special_members():
    project = new_project()
    obj = new_object(name='??0Thing@@QAE@XZ')
    unit = unit_for('/* sym: ??0Thing@@QAE@XZ = 0x11000 */\n')
    linked(project, obj, unit, name='??0Thing@@QAE@XZ')
    assert verdict(project, obj, unit).ok
    plain = new_object(name='?Update@Thing@@QAEXXZ')
    v = verdict(project, plain, unit_for('/* sym: ?Update@Thing@@QAEXXZ = 0x11000 */\n'))
    assert not v.ok and any('special member' in p for p in v.problems)


def test_unused_directives_refused(fixture):
    project, obj, unit = fixture
    v = verdict(project, obj, unit_for('/* sym: ??1Other@@QAE@XZ = 0x12000 */\n/* const: 0x20000 */\n'))
    assert not v.ok and len([p for p in v.problems if 'remove it' in p]) == 2


def test_unverified_data_refused(fixture):
    project, _, unit = fixture
    obj = new_object(extra_sections=[dict(name='.data', data=b'\1\0\0\0', flags=cofftool.RDATA | 0x80000000)],
                     extra_symbols=[dict(name='?g_count@@3HA', section=3)])
    v = verdict(project, obj, unit)
    assert not v.ok and any('unverified data' in p for p in v.problems)


def test_inline_copy_refused(fixture):
    project, _, unit = fixture
    v = verdict(project, new_object(comdat=2), unit)
    assert not v.ok and any('inline copy' in p for p in v.problems)


def test_number_in_the_image_range_needs_a_const():
    code = bytes.fromhex('b8 00000200 c3')           # mov eax, 0x20000; ret
    project = new_project({FUNC: len(code), CALLEE: 1})
    obj = new_object(code=code, relocs=[])
    project.image.write(FUNC, code)
    v = verdict(project, obj, unit_for())
    assert any('0x20000' in p for p in v.problems)
    # the string block is unreferenced in this object, which is a problem of its own
    excused = verdict(project, obj, unit_for('/* const: 0x20000 */\n'))
    assert [p for p in excused.problems if 'unverified' not in p] == []


def test_absolute_memory_operand_cannot_be_excused():
    code = bytes.fromhex('a1 00000300 c3')           # mov eax, [0x30000]; ret
    project = new_project({FUNC: len(code), CALLEE: 1})
    obj = new_object(code=code, relocs=[])
    project.image.write(FUNC, code)
    v = verdict(project, obj, unit_for('/* const: 0x30000 */\n'))
    assert any('declare data_00030000' in p for p in v.problems)


def test_size_and_padding():
    project = new_project()
    padded = new_object(code=CODE + b'\x90')
    linked(project, padded, unit_for())
    assert verdict(project, padded, unit_for()).ok       # a trailing fill byte is not part of the row
    short = new_project({FUNC: len(CODE) + 8, CALLEE: 1})
    linked(short, new_object(), unit_for())
    v = verdict(short, new_object(), unit_for())
    assert not v.ok and any(p.startswith('size:') for p in v.problems)


def test_fill_past_the_row_is_not_compared_when_both_sides_are_padding():
    """Retail's assembler `align` filler after the row against our compiler's fill: both are padding."""
    project = new_project()
    ours = new_object(code=CODE + b'\xcc\xcc\xcc')
    linked(project, ours, unit_for())
    project.image.write(FUNC + len(CODE), b'\x8d\x49\x00')        # lea ecx, [ecx+0]
    v = verdict(project, ours, unit_for())
    assert v.ok, v.problems
    project.image.write(FUNC + len(CODE), b'\x8b\x49\x00')        # code, not fill: still compared
    assert not verdict(project, ours, unit_for()).ok


def test_weak_external_falls_back_to_its_default():
    """A vtable slot naming ??_E (weak) is the ??_G the same object defines."""
    code = bytes.fromhex('c7 01 00000000 c3')        # mov dword [ecx], offset vtable; ret
    deleter = bytes.fromhex('c2 0400')
    project = new_project({FUNC: len(code), CALLEE: 1, 0x11100: len(deleter)})
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1, relocs=[(2, '??_7Thing@@6B@', coff.REL_DIR32)]),
         dict(name='.text', data=deleter, flags=cofftool.TEXT, comdat=2),
         dict(name='.rdata', data=bytes(4), flags=cofftool.RDATA, comdat=2,
              relocs=[(0, '??_EThing@@UAEPAXI@Z', coff.REL_DIR32)])],
        [dict(name=FUNC_NAME, section=1, type=cofftool.FUNCTION),
         dict(name='??_GThing@@UAEPAXI@Z', section=2, type=cofftool.FUNCTION),
         dict(name='??_7Thing@@6B@', section=3),
         dict(name='??_EThing@@UAEPAXI@Z', type=cofftool.FUNCTION, storage=coff.CLASS_WEAK,
              default='??_GThing@@UAEPAXI@Z')]))
    blocks = {b.name: b for b in obj.blocks()}
    placement = {blocks[FUNC_NAME].key: FUNC, blocks['??_7Thing@@6B@'].key: 0x20020,
                 blocks['??_GThing@@UAEPAXI@Z'].key: 0x11100}
    unit = unit_for()
    for addr, data in build_gate.link(project, obj, unit, placement):
        project.image.write(addr, data)
    v = verdict(project, obj, unit)
    assert v.ok, v.problems
    assert v.covers == [0x11100]
    project.image.write(0x20020, struct.pack('<I', CALLEE))    # the slot points somewhere else
    assert not verdict(project, obj, unit).ok


def test_weak_default_named_by_an_undefined_entry():
    """What cl 13.00 writes: the weak ??_E falls back to an undefined ??_G entry,
    and a second entry of the same name is the COMDAT that defines it. Both
    gates must place and compare that COMDAT."""
    code = bytes.fromhex('c7 01 00000000 c3')
    deleter = bytes.fromhex('c2 0400')
    project = new_project({FUNC: len(code), CALLEE: 1, 0x11100: len(deleter)})
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1, relocs=[(2, '??_7Thing@@6B@', coff.REL_DIR32)]),
         dict(name='.text', data=deleter, flags=cofftool.TEXT, comdat=2),
         dict(name='.rdata', data=bytes(4), flags=cofftool.RDATA, comdat=2,
              relocs=[(0, '??_EThing@@UAEPAXI@Z', coff.REL_DIR32)])],
        [dict(name=FUNC_NAME, section=1, type=cofftool.FUNCTION),
         dict(name='??_GThing@@UAEPAXI@Z', section=2, type=cofftool.FUNCTION),
         dict(name='??_GThing@@UAEPAXI@Z', type=cofftool.FUNCTION),    # the entry the weak default names
         dict(name='??_7Thing@@6B@', section=3),
         dict(name='??_EThing@@UAEPAXI@Z', type=cofftool.FUNCTION, storage=coff.CLASS_WEAK,
              default='??_GThing@@UAEPAXI@Z')]))
    blocks = {b.name: b for b in obj.blocks()}
    placement = {blocks[FUNC_NAME].key: FUNC, blocks['??_7Thing@@6B@'].key: 0x20020,
                 blocks['??_GThing@@UAEPAXI@Z'].key: 0x11100}
    unit = unit_for()
    for addr, data in build_gate.link(project, obj, unit, placement):
        project.image.write(addr, data)
    v = verdict(project, obj, unit)
    assert v.ok, v.problems
    assert v.covers == [0x11100]


def test_an_unreferenced_inline_copy_is_dropped():
    """An inline helper the compiler inlined everywhere still leaves its COMDAT
    copy in the object; nothing refers to it, so the linker drops it."""
    code = bytes.fromhex('b8 01000000 c3')                 # mov eax, 1; ret
    helper = bytes.fromhex('8b 44 24 04 c3')               # the helper's own copy
    project = new_project({FUNC: len(code)})
    project.image.write(FUNC, code)
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1),
         dict(name='.text', data=helper, flags=cofftool.TEXT, comdat=2)],
        [dict(name=FUNC_NAME, section=1, type=cofftool.FUNCTION),
         dict(name='?helper@@YAHH@Z', section=2, type=cofftool.FUNCTION)]))
    v = verdict(project, obj, unit_for())
    assert v.ok, v.problems
    assert any('unreferenced COMDAT' in n for n in v.notes)
    blocks = {b.name: b for b in obj.blocks()}
    assert build_gate.link(project, obj, unit_for(), {blocks[FUNC_NAME].key: FUNC}) == [(FUNC, code)]



def eh_case(parents):
    """A function whose code refers to an exception-handling stub (section
    .text$x) that retail has at 0x11800, a row listing `parents`."""
    code = bytes.fromhex('b8 00000000 c3')                 # mov eax, offset stub; ret
    stub = bytes.fromhex('b8 01000000 c3')
    project = new_project({FUNC: len(code), 0x11800: len(stub)})
    project.rows[0x11800].update(kind='eh', parent=parents)
    project.image.write(FUNC, code[:1] + struct.pack('<I', 0x11800) + code[5:])
    project.image.write(0x11800, stub)
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1, relocs=[(1, '__unwind$1', coff.REL_DIR32)]),
         dict(name='.text$x', data=stub, flags=cofftool.TEXT)],
        [dict(name=FUNC_NAME, section=1, type=cofftool.FUNCTION),
         dict(name='__unwind$1', section=2, type=cofftool.FUNCTION, storage=coff.CLASS_STATIC)]))
    return verdict(project, obj, unit_for())


def test_folded_eh_stub_with_several_parents():
    """The linker folds identical exception-handling stubs of different
    functions into one row, whose parent column lists all of them."""
    v = eh_case('00010f00 00011000 00012000')
    assert v.ok, v.problems
    assert v.covers == [0x11800]
    v = eh_case('00010f00 00012000')                       # a stub of other functions only
    assert not v.ok and any('belongs to' in p for p in v.problems)


def test_a_deleting_destructor_retail_took_from_another_object():
    """Our deleting destructor calls the destructor; retail's copy (from the destructor's own object) has it
    inlined. Retail's function there calls operator delete, so ours is left out, uncredited and unwritten."""
    code = bytes.fromhex('c7 01 00000000 c3')
    ours = bytes.fromhex('c2 0400')
    project = new_project({FUNC: len(code), 0x11100: 8, 0x11800: 1})
    project.shared_symbols['??3@YAXPAX@Z'] = 0x11800
    project.rows[0x11100]['calls'] = '00011800'
    project.image.write(0x11100, bytes.fromhex('e8 fb060000 c2 0400'))   # call operator delete; ret 4
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1, relocs=[(2, '??_7Thing@@6B@', coff.REL_DIR32)]),
         dict(name='.text', data=ours, flags=cofftool.TEXT, comdat=2),
         dict(name='.rdata', data=bytes(4), flags=cofftool.RDATA, comdat=2,
              relocs=[(0, '??_GThing@@UAEPAXI@Z', coff.REL_DIR32)])],
        [dict(name=FUNC_NAME, section=1, type=cofftool.FUNCTION),
         dict(name='??_GThing@@UAEPAXI@Z', section=2, type=cofftool.FUNCTION),
         dict(name='??_7Thing@@6B@', section=3)]))
    project.image.write(FUNC, code[:2] + struct.pack('<I', 0x20020) + code[6:])
    project.image.write(0x20020, struct.pack('<I', 0x11100))
    v = verdict(project, obj, unit_for())
    assert v.ok, v.problems
    assert v.covers == [] and len(v.discarded) == 1
    blocks = {b.name: b for b in obj.blocks()}
    written = build_gate.link(project, obj, unit_for(), v.placement, v.discarded)
    assert 0x11100 not in [base for base, _ in written]
    project.rows[0x11100]['calls'] = ''                       # retail's function there is something else
    assert not verdict(project, obj, unit_for()).ok


def test_an_inline_special_member_called_out_of_line():
    """Unwind code calls a base's implicit destructor out of line: its COMDAT copy is placed where the call
    goes and compared there. A copy that differs from retail fails; a plain helper is still refused."""
    def case(name, retail_body):
        code = bytes.fromhex('e8 00000000 c3')                       # call ??1Base; ret
        body = bytes.fromhex('c3')
        project = new_project({FUNC: len(code), 0x11100: 1})
        project.image.write(FUNC, code[:1] + struct.pack('<i', 0x11100 - (FUNC + 5)) + code[5:])
        project.image.write(0x11100, retail_body)
        obj = coff.Coff(cofftool.build(
            [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1, relocs=[(1, name, coff.REL_REL32)]),
             dict(name='.text', data=body, flags=cofftool.TEXT, comdat=2)],
            [dict(name=FUNC_NAME, section=1, type=cofftool.FUNCTION),
             dict(name=name, section=2, type=cofftool.FUNCTION)]))
        return verdict(project, obj, unit_for())
    v = case('??1Base@@QAE@XZ', b'\xc3')
    assert v.ok and v.covers == [0x11100], v.problems
    assert not case('??1Base@@QAE@XZ', b'\xcc').ok
    assert any('second function' in p for p in case('?helper@@YAXXZ', b'\xc3').problems)


def test_data_a_function_keeps_in_its_own_code():
    """A table inside a function's row (the function jumps over it) can be named as data only when the
    project lists it under [names] data_in_code."""
    code = bytes.fromhex('a1 00000000 c3')                          # mov eax, [data_00011104]; ret
    project = new_project({FUNC: len(code), 0x11100: 0x20})
    project.image.write(FUNC, code[:1] + struct.pack('<I', 0x11104) + code[5:])
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1,
              relocs=[(1, '?data_00011104@@3HA', coff.REL_DIR32)])],
        [dict(name=FUNC_NAME, section=1, type=cofftool.FUNCTION), dict(name='?data_00011104@@3HA')]))
    v = verdict(project, obj, unit_for())
    assert any('code section' in p for p in v.problems)
    project.data_in_code = [(0x11104, 0x11110)]
    v = verdict(project, obj, unit_for())
    assert v.ok, v.problems


BSS = coff.UNINITIALIZED | 0xC0000000 | 0x00300000           # uninitialised data, read, write, align 4


def static_case(name, storage=coff.CLASS_STATIC, at=0x30080, bss=True, value=b'\0\0\0\0'):
    """A function that reads a `static` of its own: `mov eax, [name]; ret`, retail's reference at `at`."""
    code = bytes.fromhex('a1 00000000 c3')
    project = new_project({FUNC: len(code)})
    project.image.write(FUNC, code[:1] + struct.pack('<I', at) + code[5:])
    section = dict(name='.bss', data=bytes(4), flags=BSS) if bss else \
        dict(name='.data', data=value, flags=cofftool.RDATA | 0x80000000)
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1, relocs=[(1, name, coff.REL_DIR32)]), section],
        [dict(name=FUNC_NAME, section=1, type=cofftool.FUNCTION),
         dict(name=name, section=2, storage=storage)]))
    return project, obj


def test_file_static_data_is_placed_and_compared():
    """Owner ruling: a unit may define `static` data. It is placed where retail's reference puts it and
    compared there (uninitialised data with zeros); a global stays refused, and a data_ name must agree."""
    project, obj = static_case('_data_00030080')
    v = verdict(project, obj, unit_for())
    assert v.ok, v.problems
    assert ('_data_00030080', 0x30080, 4, 'data') in v.placed
    blocks = {b.name: b for b in obj.blocks()}
    assert (0x30080, bytes(4)) in build_gate.link(project, obj, unit_for(), v.placement)
    project.image.write(0x30080, b'\1')                    # retail's variable starts non-zero
    assert any('differs from retail' in p for p in verdict(project, obj, unit_for()).problems)
    project, obj = static_case('_data_00030080', storage=coff.CLASS_EXTERNAL)
    assert any('uninitialised global' in p for p in verdict(project, obj, unit_for()).problems)
    project, obj = static_case('_data_00030040')            # named for another address
    assert any('its name says 0x30040' in p for p in verdict(project, obj, unit_for()).problems)
    project, obj = static_case('_count')                    # a plain local name: placed and compared all the same
    assert verdict(project, obj, unit_for()).ok
    blocks = {b.name: b for b in obj.blocks()}
    assert blocks['_count'].key in verdict(project, obj, unit_for()).placement


def test_initialised_file_static_data():
    project, obj = static_case('_data_00030080', bss=False, value=b'\x2a\0\0\0')
    assert any('differs from retail' in p for p in verdict(project, obj, unit_for()).problems)
    project.image.write(0x30080, b'\x2a')
    v = verdict(project, obj, unit_for())
    assert v.ok, v.problems
    project, obj = static_case('_data_00030080', storage=coff.CLASS_EXTERNAL, bss=False, value=b'\x2a\0\0\0')
    assert any('defines a global' in p for p in verdict(project, obj, unit_for()).problems)


def rider_case(tmp_path, name='?func_00012000@@YAXXZ', retail_body=b'\x33\xc0\xc3', matched=True):
    """A caller and the body of its callee in one object (owner ruling: riders). The callee at CALLEE has a
    unit of its own in the matched tier when `matched`."""
    code = bytes.fromhex('e8 00000000 c3')                 # call callee; ret
    body = bytes.fromhex('33 c0 c3')                       # xor eax, eax; ret
    project = new_project({FUNC: len(code), CALLEE: len(body)})
    project.matched_dir = str(tmp_path)
    if matched:
        (tmp_path / 'func_00012000.cpp').write_text('')
    project.image.write(FUNC, code[:1] + struct.pack('<i', CALLEE - (FUNC + 5)) + code[5:])
    project.image.write(CALLEE, retail_body)
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1, relocs=[(1, name, coff.REL_REL32)]),
         dict(name='.text', data=body, flags=cofftool.TEXT, comdat=1)],
        [dict(name=FUNC_NAME, section=1, type=cofftool.FUNCTION),
         dict(name=name, section=2, type=cofftool.FUNCTION)]))
    return project, obj


def test_a_rider_equal_to_its_matched_unit(tmp_path):
    project, obj = rider_case(tmp_path)
    v = verdict(project, obj, unit_for())
    assert v.ok, v.problems
    assert v.riders == [CALLEE] and v.covers == []          # credited to the callee's own unit
    assert any('rides along' in n for n in v.notes)
    project, obj = rider_case(tmp_path, retail_body=b'\x31\xc0\xc3')   # its bytes differ from retail's
    assert any('differs from retail' in p for p in verdict(project, obj, unit_for()).problems)


def test_a_rider_needs_its_name_and_its_matched_unit(tmp_path):
    project, obj = rider_case(tmp_path, name='?helper@@YAXXZ')
    project.shared_symbols['?helper@@YAXXZ'] = CALLEE
    assert any('second function' in p for p in verdict(project, obj, unit_for()).problems)
    project, obj = rider_case(tmp_path / 'none', matched=False)
    assert any('matched unit' in p for p in verdict(project, obj, unit_for()).problems)
    assert verdict(project, obj, unit_for(), strict=False).ok


CTOR = '??0Thing@@QAE@XZ'


def member_rider_case(tmp_path, retail_body=b'\x33\xc0\xc3', matched=True, comdat=1, name=CTOR, row=3, parents='00012000',
                      callee_kind='func'):
    """A caller of a constructor whose body is in the same object, and an exception-handling stub that is the
    constructor's by the function table. The caller refers to the stub too, so it is placed before the rider."""
    code = bytes.fromhex('e8 00000000 b8 00000000 c3')     # call constructor; mov eax, offset stub; ret
    body, stub = bytes.fromhex('33 c0 c3'), bytes.fromhex('b8 01000000 c3')
    project = new_project({FUNC: len(code), CALLEE: row, 0x11800: len(stub)})
    project.rows[0x11800].update(kind='eh', parent=parents)
    project.rows[CALLEE]['kind'] = callee_kind
    project.matched_dir = str(tmp_path)
    if matched:
        (tmp_path / 'func_00012000.cpp').write_text('')
    project.image.write(FUNC, code[:1] + struct.pack('<i', CALLEE - (FUNC + 5)) + b'\xb8' + struct.pack('<I', 0x11800) + b'\xc3')
    project.image.write(CALLEE, retail_body)
    project.image.write(0x11800, stub)
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1,
              relocs=[(1, name, coff.REL_REL32), (6, '__unwind$1', coff.REL_DIR32)]),
         dict(name='.text', data=body, flags=cofftool.TEXT, comdat=comdat),
         dict(name='.text$x', data=stub, flags=cofftool.TEXT)],
        [dict(name=FUNC_NAME, section=1, type=cofftool.FUNCTION),
         dict(name=name, section=2, type=cofftool.FUNCTION),
         dict(name='__unwind$1', section=3, type=cofftool.FUNCTION, storage=coff.CLASS_STATIC)]))
    return project, obj


def sym_line(name=CTOR, addr=CALLEE):
    return unit_for(f'/* sym: {name} = {addr:#010x} */')


@pytest.mark.parametrize('name', [CTOR, '??1Thing@@UAE@XZ'])
def test_a_constructor_or_destructor_rides_along(tmp_path, name):
    project, obj = member_rider_case(tmp_path, name=name)
    v = verdict(project, obj, sym_line(name))
    assert v.ok, v.problems
    assert v.riders == [CALLEE] and CALLEE not in v.covers
    assert (name, CALLEE, 3, 'code') in v.placed


def refused(project, obj, unit):
    """The problems of a unit whose constructor is no rider: its stub stays a stranger's and its line unused."""
    v = verdict(project, obj, unit)
    assert not v.ok and v.riders == []
    assert any('stub 0x11800 belongs to the function at 00012000' in p for p in v.problems)
    return v.problems


def test_a_constructor_rider_is_compared_in_full(tmp_path):
    for k in range(3):
        retail = bytearray(b'\x33\xc0\xc3')
        retail[k] ^= 1
        project, obj = member_rider_case(tmp_path, retail_body=bytes(retail))
        v = verdict(project, obj, sym_line())
        assert not v.ok and any(f'{CTOR} at 0x12000 differs from retail: 1 of 3 bytes, first at +{k:#x}' in p
                                for p in v.problems)


def test_a_constructor_rider_needs_its_own_address_in_the_sym_line(tmp_path):
    project, obj = member_rider_case(tmp_path)
    assert any('is not used by the object' in p for p in refused(project, obj, sym_line(addr=0x12010)))
    refused(project, obj, unit_for())                      # and a line at all


def test_a_constructor_rider_needs_a_matched_unit(tmp_path):
    project, obj = member_rider_case(tmp_path, matched=False)
    assert any('is not used by the object' in p for p in refused(project, obj, sym_line()))


@pytest.mark.parametrize('comdat', [2, 3, 4, 6])
def test_an_inline_copy_of_a_constructor_is_no_rider(tmp_path, comdat):
    project, obj = member_rider_case(tmp_path, comdat=comdat)
    assert any('is not used by the object' in p for p in refused(project, obj, sym_line()))


def test_only_constructors_and_destructors_ride_by_a_sym_line(tmp_path):
    for name in ('??4Thing@@QAEAAU0@ABU0@@Z', '??_GThing@@UAEPAXI@Z', '?reset@Thing@@QAEXXZ'):
        project, obj = member_rider_case(tmp_path, name=name)
        assert not verdict(project, obj, sym_line(name)).ok and verdict(project, obj, sym_line(name)).riders == []


def test_a_constructor_rider_does_not_excuse_another_functions_stub(tmp_path):
    project, obj = member_rider_case(tmp_path, parents='00010f00')
    v = verdict(project, obj, sym_line())
    assert not v.ok and any('belongs to the function at 00010f00' in p for p in v.problems)


def test_a_constructor_rider_covers_exactly_one_row(tmp_path):
    project, obj = member_rider_case(tmp_path, row=2)      # the body runs over the row it is placed on
    assert not verdict(project, obj, sym_line()).ok and verdict(project, obj, sym_line()).riders == []


def test_build_gate_accepts_fill_past_the_row_when_both_sides_are_padding():
    project = new_project()
    blob = CODE + b'\xcc\xcc\xcc'
    project.image.write(FUNC, CODE + b'\x8d\x49\x00')               # retail: the row, then MASM `align` filler
    assert build_gate.padded_tail(project, project.image, FUNC, FUNC, blob)
    project.image.write(FUNC + len(CODE), b'\x8b\x49\x00')         # code past the row, not fill
    assert not build_gate.padded_tail(project, project.image, FUNC, FUNC, blob)
    project.image.write(FUNC, b'\x90' + CODE[1:] + b'\x8d\x49\x00')  # a difference inside the row
    assert not build_gate.padded_tail(project, project.image, FUNC, FUNC, blob)


def test_threads_compiling_the_same_source_do_not_share_a_scratch_file(tmp_path):
    """Units of one family hold the same text, so the gates' threads can compile one cache key at once."""
    import threading, types
    from xbx import match as m
    src = tmp_path / 'a.cpp'
    src.write_text('int f(){return 1;}\n')
    project = types.SimpleNamespace(out=str(tmp_path / 'out'), cflags=[], includes=[], root=str(tmp_path))
    unit = types.SimpleNamespace(path=str(src), cflags=[])
    start = threading.Barrier(4)

    class Compiler:
        msvc = 'fake'
        def digests(self): return {}
        def compile(self, source, out, flags, includes):
            start.wait()                                # every thread is inside the compile at once
            with open(out, 'wb') as f:
                f.write(b'OBJ')
            return ''

    m.forget_digests()
    results, errors = [], []
    def run():
        try:
            results.append(m.compile_unit(project, Compiler(), unit, cache=False)[0])
        except Exception as e:                          # the old shared name raised FileNotFoundError here
            errors.append(e)
    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads: t.start()
    for t in threads: t.join()
    m.forget_digests()
    assert errors == [] and results == [b'OBJ'] * 4


def filler_case(tail, ours=b'', row=0, listed=True, code=CODE):
    """(ok, the build gate's word) for a function retail follows with tail, our object with ours; the row holds row
    bytes of the tail."""
    project = new_project({FUNC: len(CODE) + row, CALLEE: 1})
    project.jump_filler = {FUNC} if listed else set()
    linked(project, new_object(), unit_for())
    project.image.write(FUNC + len(CODE), tail)
    obj = new_object(code=code + ours)
    blob = bytearray(project.image.read(FUNC, len(CODE)) + ours)
    if code != CODE:
        blob[-1 - len(ours)] ^= 1
    return verdict(project, obj, unit_for()).ok, build_gate.padded_tail(project, project.image, FUNC, FUNC, bytes(blob))


def test_an_assemblers_jump_filler_is_left_out_only_for_a_listed_function_and_only_as_that_pattern():
    # the code ends at +19: jmp to +32 over 11 bytes of fill
    fill = bytes.fromhex('8da42400000000 8d642400')
    tail = b'\xeb\x0b' + fill
    assert len(CODE) == 19 and len(tail) == 13
    for row in (0, 2):                                       # the row ends before the jmp, or right after it
        for ours in (b'', b'\x90' * 13):
            assert filler_case(tail, ours, row) == (True, True), (row, ours)
        assert not filler_case(tail, b'\x90' * 13, row, listed=False)[0]
        assert not filler_case(tail, b'\x90' * 14, row)[0]            # past the boundary
        assert not filler_case(tail, b'\x90\x40', row)[0]             # code of ours after the ret
        assert not filler_case(b'\xeb\x0a' + fill, b'\x90' * 13, row)[0]     # a jmp somewhere else
        assert not filler_case(b'\xeb\x0b' + b'\x40' + fill[1:], b'\x90' * 13, row)[0]      # code under the jmp
        assert filler_case(tail, b'', row, code=CODE[:-1] + b'\xc2') == (False, False)      # the code itself differs
    # retail 0x14c632: a second jmp to the same boundary among the fill; not one to anywhere else
    assert filler_case(bytes.fromhex('eb0b 8da42400000000 eb02 8bff'), b'\x90' * 13) == (True, True)
    assert not filler_case(bytes.fromhex('eb0b 8da42400000000 eb01 8bff'), b'\x90' * 13)[0]
    assert not filler_case(tail, b'\x90' * 13, 4)[0]          # the row holds more than the jmp


def test_a_listed_hand_written_callee_rides_without_a_unit_and_is_compared(tmp_path):
    for body, ok in ((b'\x33\xc0\xc3', True), (b'\x31\xc0\xc3', False)):
        project, obj = rider_case(tmp_path / str(ok), retail_body=body, matched=False)
        assert not verdict(project, obj, unit_for()).ok                    # not listed
        project.assembly_riders = {FUNC + 0x10: {CALLEE}}
        assert not verdict(project, obj, unit_for()).ok                    # listed for another unit
        project.assembly_riders = {FUNC: {CALLEE}}
        v = verdict(project, obj, unit_for())
        assert v.ok is ok and v.covers == []                               # its bytes count, its row is not credited


def test_jump_filler_may_follow_a_ret_with_an_operand():
    project = new_project({FUNC: 13, CALLEE: 1})
    project.jump_filler = {FUNC}
    tail = b'\xeb\x03' + bytes.fromhex('8d4900')
    project.image.write(FUNC, b'\x90' * 8 + b'\xc2\x08\x00' + tail)
    from xbx.pad import before_jump_filler
    assert before_jump_filler(project, project.image, FUNC, 13) == 11
    project.image.write(FUNC + 8, b'\xc1')
    assert before_jump_filler(project, project.image, FUNC, 13) is None
