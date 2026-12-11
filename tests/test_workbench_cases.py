"""`xbx cases` (xbx/workbench/cases.py) on hand-built functions: switch tables read case by case, bodies in
address order, moved and one-sided bodies. No compiler."""
import struct

from xbx.workbench import bisim, cases

BASE = 0x10000


def function(entries, bytemap=None):
    """mov eax, [esp+4]; dec eax; cmp eax, N; ja default; [movzx eax, byte ptr [eax + B];]
    jmp [eax*4 + T]; three bodies `mov eax, k; ret` at 0x11/0x17/0x1d (+7 with a byte map); default
    `xor eax, eax; ret`; then the table (and the byte map). entries: body numbers 0-2, 3 for the default."""
    bound = (len(bytemap) if bytemap else len(entries)) - 1
    head = bytes.fromhex('8b442404' '48') + bytes([0x83, 0xf8, bound])
    jump_len = 7 + (7 if bytemap else 0)
    start = len(head) + 2 + jump_len
    bodies = [bytes([0xb8, k + 1, 0, 0, 0, 0xc3]) for k in range(3)] + [bytes.fromhex('31c0c3')]
    at, offs = start, []
    for b in bodies:
        offs.append(at)
        at += len(b)
    table = at
    tail = b''.join(struct.pack('<I', BASE + offs[e]) for e in entries)
    head += bytes([0x77, offs[3] - (len(head) + 2)])
    if bytemap:
        head += bytes.fromhex('0fb680') + struct.pack('<I', BASE + table + len(tail))
        tail += bytes(bytemap)
    head += bytes.fromhex('ff2485') + struct.pack('<I', BASE + table)
    code = head + b''.join(bodies) + tail
    return bisim.Retail('t', code, BASE, len(code), BASE, BASE + 0x10000, None, lambda va: False)


def test_reads_the_table_with_its_bias():
    found = cases.switches(function([0, 1, 2]))
    assert len(found) == 1
    off, bias, entries = found[0]
    assert (off, bias) == (0xa, 1)
    assert entries == [0x11, 0x17, 0x1d]


def test_same_order():
    r = cases.compare(function([0, 1, 2]), function([0, 1, 2]))
    assert r['same'] and not r['moved']


def test_moved_body():
    # ours sends case 1 to the second body and case 2 to the first: case 2's body comes first in ours
    r = cases.compare(function([0, 1, 2]), function([1, 0, 2]))
    assert not r['same']
    assert [cases.name(x, False) for x in r['moved']] == ['0x1']
    lines = cases.report_lines(r, 'cases T')
    assert lines[0] == 'cases T: 1 switch(es) in retail, 1 in ours; order differs'
    assert '  placed differently: 0x1' in lines


def test_merged_cases_are_one_sided():
    # retail gives cases 1 and 2 one body, ours two
    r = cases.compare(function([0, 0, 2]), function([0, 1, 2]))
    assert not r['same']
    assert [cases.name(x, False) for x in r['only_r']] == ['0x1..0x2 (2)']
    assert [cases.name(x, False) for x in r['only_o']] == ['0x1', '0x2']


def test_byte_map():
    # cases 1..4 through a byte map onto table entries body0, body2, default
    found = cases.switches(function([0, 2, 3], bytemap=[0, 2, 1, 2]))
    assert len(found) == 1
    _, bias, entries = found[0]
    assert bias == 1
    assert len(entries) == 4 and entries[1] == entries[3] and len(set(entries)) == 3
    bodies = cases.bodies(found)
    assert [cases.name(b, False) for b in bodies] == ['0x1', '0x3', '0x2..0x4 (2)']
