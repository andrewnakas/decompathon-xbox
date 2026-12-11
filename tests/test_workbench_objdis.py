"""`xbx objdis` (xbx/workbench/objdis.py) on a hand-built object: every function listed at its own offsets,
relocation targets named, the name filter. No compiler."""
from xbx import coff
from xbx.workbench import objdis

import cofftool

F = '?f@@YAHXZ'
G = '?g@@YAXPAH@Z'
Q = '?q@@YAHXZ'

# f: call q; add eax, 4; ret
F_CODE = bytes.fromhex('e800000000' '83c004' 'c3')
# g: mov eax, [esp+4]; mov dword ptr [eax], 0; nop; ret
G_CODE = bytes.fromhex('8b442404' 'c70000000000' '90' 'c3')


def build():
    sections = [dict(name='.text', data=F_CODE, flags=cofftool.TEXT, comdat=1, relocs=[(1, Q, coff.REL_REL32)]),
                dict(name='.text', data=G_CODE, flags=cofftool.TEXT, comdat=1)]
    symbols = [dict(name=F, section=1, type=cofftool.FUNCTION), dict(name=G, section=2, type=cofftool.FUNCTION),
               dict(name=Q, section=0, type=cofftool.FUNCTION)]
    return coff.Coff(cofftool.build(sections, symbols))


def test_lists_every_function_with_relocation_targets():
    lines = objdis.listing(build())
    assert lines[0] == f'{F}:  (0x9 bytes)'
    assert lines[1].startswith('  0000  call ') and lines[1].endswith(f'; {Q}')
    assert lines[2] == '  0005  add eax, 4'
    assert lines[4] == f'{G}:  (0xc bytes)'
    # the second function starts at offset 0 again, and the padding nop is kept
    assert lines[5] == '  0000  mov eax, dword ptr [esp + 4]'
    assert '  000a  nop' in lines


def test_name_filter():
    lines = objdis.listing(build(), ['g@@'])
    assert lines[0] == f'{G}:  (0xc bytes)'
    assert not any(F in l for l in lines)
    assert objdis.listing(build(), ['nothing']) == []


def test_main_reads_an_object(tmp_path, capsys):
    path = tmp_path / 'm.obj'
    path.write_bytes(cofftool.build(
        [dict(name='.text', data=F_CODE, flags=cofftool.TEXT, comdat=1, relocs=[(1, Q, coff.REL_REL32)])],
        [dict(name=F, section=1, type=cofftool.FUNCTION), dict(name=Q, section=0, type=cofftool.FUNCTION)]))
    assert objdis.main([str(path)]) == 0
    assert f'; {Q}' in capsys.readouterr().out


def test_switch_table_listed_as_data():
    # mov eax, [esp+4]; cmp eax, 1; ja 0x12; jmp [eax*4 + $LT]; ret; ret; ret; nop; $LT: dd $L1, $L2
    code = bytes.fromhex('8b442404' '83f801' '7709' 'ff248500000000' 'c3' 'c3' 'c3' '90') + bytes(8)
    label = dict(type=0, storage=coff.CLASS_STATIC, section=1)
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=code, flags=cofftool.TEXT, comdat=1,
              relocs=[(0x0c, '$LT', coff.REL_DIR32), (0x14, '$L1', coff.REL_DIR32), (0x18, '$L2', coff.REL_DIR32)])],
        [dict(name=F, section=1, type=cofftool.FUNCTION),
         dict(label, name='$LT', value=0x14), dict(label, name='$L1', value=0x10), dict(label, name='$L2', value=0x11)]))
    lines = objdis.listing(obj)
    assert lines[4].endswith('; $LT')
    assert lines[-4:] == ['  0012  ret', '  0013  nop', '  0014  dd $L1 (+0x10)', '  0018  dd $L2 (+0x11)']
