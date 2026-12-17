"""Retail's evidence outside the body (xbx/workbench/evidence.py), on hand-assembled byte strings.
No game file, no compiler."""
import struct

from xbx.workbench import asm, evidence, metrics

FLOOR = 0x10000
BASE = 0x11000


def call(at, target):
    return b'\xe8' + struct.pack('<i', target - (at + 5))


def code(*parts, base=BASE):
    """Concatenates byte strings; a (callable, arg) part is called with its own address."""
    out = b''
    for p in parts:
        out += p(base + len(out)) if callable(p) else p
    return out


# ------------------------------------------------------------------ the stack pointer

def test_track_esp_follows_pushes_frames_and_stdcall_pops():
    target = 0x12000
    data = code(bytes.fromhex('83ec08'),                 # sub esp, 8
                bytes.fromhex('89442404'),               # mov [esp+4], eax        -> cell -4
                bytes.fromhex('6a01'),                   # push 1
                bytes.fromhex('50'),                     # push eax
                lambda at: call(at, target),             # call (pops 8)
                bytes.fromhex('8b442404'),               # mov eax, [esp+4]        -> cell -4 again
                bytes.fromhex('83c408'),                 # add esp, 8
                bytes.fromhex('c3'))
    ins = evidence.raw(data, BASE)
    st = evidence.track_esp(ins, lambda t: 8 if t == target else None)
    c = evidence.cells(ins, st)
    got = [v[0][0] for v in c.values()]
    assert got == [-4, -4]


def test_track_esp_cdecl_cleanup_and_unknown_callee():
    data = code(bytes.fromhex('51'),                     # push ecx (room for a local)
                bytes.fromhex('6a02'),                   # push 2
                lambda at: call(at, 0x12000),            # call, unknown callee ...
                bytes.fromhex('83c404'),                 # ... add esp, 4: the caller cleans up
                bytes.fromhex('890424'),                 # mov [esp], eax          -> cell -4
                bytes.fromhex('59c3'))
    ins = evidence.raw(data, BASE)
    c = evidence.cells(ins, evidence.track_esp(ins))
    assert [v[0][0] for v in c.values()] == [-4]


def test_ebp_frame_cells():
    data = bytes.fromhex('55' '8bec' '83ec08' '8b45fc' '8b4508' '8be5' '5d' 'c3')
    # push ebp; mov ebp, esp; sub esp, 8; mov eax, [ebp-4]; mov eax, [ebp+8]; mov esp, ebp; pop ebp; ret
    ins = evidence.raw(data, BASE)
    c = evidence.cells(ins, evidence.track_esp(ins))
    assert [v[0][0] for v in c.values()] == [-8, 4]           # first local below the saved ebp; first argument


def test_pops_reads_the_first_ret():
    assert evidence.pops(bytes.fromhex('c20800'), BASE) == 8
    assert evidence.pops(bytes.fromhex('c3'), BASE) == 0
    assert evidence.pops(bytes.fromhex('90'), BASE) is None


# ------------------------------------------------------------------ call sites

def test_call_args_describe_each_argument_in_order():
    target = 0x12000
    data = code(bytes.fromhex('56'),                     # push esi (prologue)
                bytes.fromhex('83ec10'),                 # sub esp, 0x10 (prologue)
                bytes.fromhex('8d442404'),               # lea eax, [esp+4]
                bytes.fromhex('50'),                     # push eax                 arg 3: a local's address
                bytes.fromhex('0fb64e04'),               # movzx ecx, byte [esi+4]
                bytes.fromhex('51'),                     # push ecx                 arg 2: unsigned byte
                bytes.fromhex('6a10'),                   # push 0x10                arg 1: constant 16
                bytes.fromhex('b900000200'),             # mov ecx, 0x20000         this = a global object
                lambda at: call(at, target),
                bytes.fromhex('5ec3'))
    ins = evidence.raw(data, BASE)
    at = next(i.address for i in ins if i.mnemonic == 'call')
    args, regs, cleans = evidence.call_args(ins, at, FLOOR, lambda v: v >= 0x20000)
    assert args[0] == 'constant 16'
    assert 'unsigned byte' in args[1]
    assert args[2] == 'address of a local'
    assert len(args) == 3                                       # the prologue's push esi is not an argument
    assert regs['ecx'] == 'address 0x20000'
    assert cleans == 0


def test_call_args_float_argument_and_summary():
    target = 0x12000
    one = code(bytes.fromhex('51'),                      # push ecx
               bytes.fromhex('d91c24'),                  # fstp dword [esp]
               lambda at: call(at, target), bytes.fromhex('c3'))
    sites = evidence.call_sites({BASE: (one, BASE), BASE + 0x100: (code(bytes.fromhex('51d91c24'),
                                 lambda at: call(at, target), bytes.fromhex('c3'), base=BASE + 0x100), BASE + 0x100)},
                                target, FLOOR)
    assert [s[2] for s in sites] == [['float'], ['float']]
    slots, regs, lines = evidence.summarise_sites(sites, 4)
    assert any('argument 1 is a float at every site' in l for l in lines)
    assert any('pops 4 bytes' in l for l in lines)


# ------------------------------------------------------------------ call sets

def _aligned(x_bytes, y_bytes):
    x, y = asm.decode(x_bytes, BASE, floor=FLOOR), asm.decode(y_bytes, BASE, floor=FLOOR)
    return evidence.raw(x_bytes, BASE), evidence.raw(y_bytes, BASE), metrics.aligned(x, y)


def test_call_set_finds_a_callee_inlined_on_one_side():
    a, b = 0x12000, 0x13000
    retail = code(lambda at: call(at, a), lambda at: call(at, b), bytes.fromhex('c3'))
    ours = code(lambda at: call(at, a), bytes.fromhex('8b4104'), bytes.fromhex('c3'))   # b's body expanded
    rx, ry, ops = _aligned(retail, ours)
    s = evidence.call_set(rx, ry, ops)
    assert s[a]['retail'] == 1 and s[a]['ours'] == 1
    assert s[b]['retail'] == 1 and s[b]['ours'] == 0


def test_call_set_flags_argument_setup_in_another_order():
    a = 0x12000
    retail = code(bytes.fromhex('6a01' '6a02'), lambda at: call(at, a), bytes.fromhex('c3'))
    ours = code(bytes.fromhex('6a02' '6a01'), lambda at: call(at, a), bytes.fromhex('c3'))
    rx, ry, ops = _aligned(retail, ours)
    s = evidence.call_set(rx, ry, ops)
    assert s[a]['setup'] == 'order'
    assert s[a]['blame'] >= 1


def test_call_set_names_a_call_ours_could_not_resolve():
    a = 0x12000
    retail = code(lambda at: call(at, a), bytes.fromhex('c3'))
    ours = code(bytes.fromhex('e800000000'), bytes.fromhex('c3'))       # relocation left unfilled
    rx, ry, ops = _aligned(retail, ours)
    s = evidence.call_set(rx, ry, ops)
    assert s[evidence.UNRESOLVED]['ours'] == 1 and s[a]['ours'] == 0
    assert not any(isinstance(t, int) and t > a for t in s)          # not a call to the next instruction


def test_call_set_counts_each_differing_instruction_once():
    # two calls of one callee whose windows overlap: the differing instruction between them is one
    a = 0x12000
    retail = code(lambda at: call(at, a), bytes.fromhex('6a01'), lambda at: call(at, a), bytes.fromhex('c3'))
    ours = code(lambda at: call(at, a), bytes.fromhex('6a02'), lambda at: call(at, a), bytes.fromhex('c3'))
    rx, ry, ops = _aligned(retail, ours)
    s = evidence.call_set(rx, ry, ops)
    assert len(evidence.differing_retail(ops)) == 1
    assert s[a]['blame'] == 1


def test_call_set_does_not_call_moved_instructions_around_equal_pushes_an_order():
    a = 0x12000
    # push 0; mov ecx, esi; push 0; call  against  push 0; push 0; mov ecx, esi; call: both arguments are 0
    retail = code(bytes.fromhex('6a00' '8bce' '6a00'), lambda at: call(at, a), bytes.fromhex('c3'))
    ours = code(bytes.fromhex('6a00' '6a00' '8bce'), lambda at: call(at, a), bytes.fromhex('c3'))
    rx, ry, ops = _aligned(retail, ours)
    assert evidence.call_set(rx, ry, ops)[a]['setup'] == 'schedule'
    # a lea that moved across a load of a struct copy, the pushes unchanged
    retail = code(bytes.fromhex('8d5724' '8b4604' '894708' '52'), lambda at: call(at, a), bytes.fromhex('c3'))
    ours = code(bytes.fromhex('8b4604' '8d5724' '894708' '52'), lambda at: call(at, a), bytes.fromhex('c3'))
    rx, ry, ops = _aligned(retail, ours)
    assert evidence.call_set(rx, ry, ops)[a]['setup'] == 'schedule'
    # the same two loads pushed in the other order: an argument order
    retail = code(bytes.fromhex('8b4604' '50' '8b4e08' '51'), lambda at: call(at, a), bytes.fromhex('c3'))
    ours = code(bytes.fromhex('8b4e08' '51' '8b4604' '50'), lambda at: call(at, a), bytes.fromhex('c3'))
    rx, ry, ops = _aligned(retail, ours)
    assert evidence.call_set(rx, ry, ops)[a]['setup'] == 'order'


def test_indirect_calls_are_told_apart_by_slot_global_table_local_and_register():
    ins = evidence.raw(bytes.fromhex('ff5014'            # call [eax+0x14]
                                     'ff9184000000'      # call [ecx+0x84]
                                     'ff1530122000'      # call [0x201230]
                                     'ff1485b0a11f00'    # call [eax*4+0x1fa1b0]
                                     'ff542408'          # call [esp+8]
                                     'ffd0'),            # call eax
                       BASE)
    got = [t for _, t in evidence.calls(ins)]
    I = evidence.Indirect
    assert got == [I('slot', 0x14), I('slot', 0x84), I('global', 0x201230), I('table', 0x1fa1b0),
                   I('local', 0), I('reg', 0)]
    assert str(got[0]) == '[slot +0x14]' and str(got[3]) == '[table 0x1fa1b0]'


def test_call_set_counts_virtual_calls_per_vtable_slot():
    # retail calls slot 0x14 twice, ours once and slot 0x18 once: the same number of indirect calls
    retail = code(bytes.fromhex('8b01' 'ff5014' '8b01' 'ff5014' 'c3'))
    ours = code(bytes.fromhex('8b01' 'ff5014' '8b01' 'ff5018' 'c3'))
    rx, ry, ops = _aligned(retail, ours)
    s = evidence.call_set(rx, ry, ops)
    slot = evidence.Indirect('slot', 0x14)
    assert (s[slot]['retail'], s[slot]['ours']) == (2, 1)
    other = evidence.Indirect('slot', 0x18)
    assert (s[other]['retail'], s[other]['ours']) == (0, 1)
    assert None not in s


def test_call_set_skips_table_bytes_that_decode_as_a_call_outside_the_code():
    a = 0x12000
    retail = code(lambda at: call(at, a), bytes.fromhex('c3'), bytes.fromhex('e856eaf965'))   # table bytes after ret
    ours = code(lambda at: call(at, a), bytes.fromhex('c3'), bytes(5))
    rx, ry, ops = _aligned(retail, ours)
    s = evidence.call_set(rx, ry, ops, is_code=lambda t: FLOOR <= t < 0x20000)
    assert set(s) == {a}
    assert len(evidence.call_set(rx, ry, ops)) == 2              # without the predicate it reads as a call


def test_call_set_pairs_an_indirect_call_only_with_a_call():
    # an indirect call aligned with a non-call instruction is not a paired call whose setup is compared
    slot = evidence.Indirect('slot', 0x14)
    retail = code(bytes.fromhex('6a01' '6a02' 'ff5014' 'c3'))
    ours = code(bytes.fromhex('6a02' '6a01' '8b4014' 'c3'))
    rx, ry, ops = _aligned(retail, ours)
    s = evidence.call_set(rx, ry, ops)
    assert s[slot]['ours'] == 0 and s[slot]['setup'] == ''


# ------------------------------------------------------------------ frames

def test_frame_cells_report_two_locals_exchanged():
    # retail: A at [esp+4] (-4 from entry after sub esp, 8), B at [esp] (-8); ours the other way round
    retail = bytes.fromhex('83ec08' '89442404' '891c24' '8b442404' '83c408' 'c3')
    ours = bytes.fromhex('83ec08' '890424' '895c2404' '8b0424' '83c408' 'c3')
    rx, ry, ops = _aligned(retail, ours)
    # the stores are different text, so pair them as a replace of equal length
    f = evidence.frame_cells(rx, ry, ops)
    pairs = {p: q for p, q, *_ in f['pairs']}
    assert pairs == {-4: -8, -8: -4}
    assert f['swaps'] == [(-8, -4)]


# ------------------------------------------------------------------ global blocks

def test_global_blocks_and_absolute_globals():
    is_data = lambda v: 0x20000 <= v < 0x30000
    retail = bytes.fromhex('b900000200' '8b4108' '894110' 'c3')    # mov ecx, 0x20000; mov eax, [ecx+8]; mov [ecx+0x10], eax
    ours = bytes.fromhex('a108000200' 'a310000200' 'c3')           # mov eax, [0x20008]; mov [0x20010], eax
    assert evidence.global_blocks(evidence.raw(retail, BASE), is_data) == {0x20000: [8, 0x10]}
    assert evidence.global_blocks(evidence.raw(ours, BASE), is_data) == {}
    assert evidence.absolute_globals(evidence.raw(ours, BASE), is_data) == {0x20008: 1, 0x20010: 1}


def test_global_block_ends_when_the_register_is_written():
    is_data = lambda v: v >= 0x20000
    data = bytes.fromhex('b900000200' '8b4908' '8b4110' 'c3')      # mov ecx, g; mov ecx, [ecx+8]; mov eax, [ecx+0x10]
    assert evidence.global_blocks(evidence.raw(data, BASE), is_data) == {0x20000: [8]}


# ------------------------------------------------------------------ names in `xbx calls`

def _fake_tree(monkeypatch, tmp_path, files, shared=None):
    import types
    from xbx.workbench import cli, scorer
    paths = {}
    for tier, name, text in files:
        d = tmp_path / tier
        d.mkdir(exist_ok=True)
        (d / name).write_text(text)
        paths.setdefault(tier, []).append((int(name[5:13], 16), str(d / name)))
    project = types.SimpleNamespace(root=str(tmp_path), shared_symbols=dict(shared or {}),
                                    units=lambda tier: sorted(paths.get(tier, [])))
    monkeypatch.setattr(scorer, 'session', lambda: (project, None, None))
    cli._TREE_SYMBOLS.clear()
    return cli


def test_tree_symbols_reads_every_units_sym_lines_and_the_shared_table(monkeypatch, tmp_path):
    cli = _fake_tree(monkeypatch, tmp_path, [
        ('matched', 'func_00011000.cpp', '/* sym: ??0Foo@@QAE@XZ = 0x12340 */\nvoid func_00011000() {}\n'),
        ('nonmatching', 'func_00012000.cpp', '/* sym: ??1Foo@@QAE@XZ = 0x12380 */\n'
                                             '/* sym: ??0Foo@@QAE@XZ = 0x99999 */\nvoid func_00012000() {}\n'),
    ], shared={'_memset': 0x1b0000})
    tree = cli.tree_symbols()
    assert tree['??0Foo@@QAE@XZ'] == 0x12340          # the first line read wins
    assert tree['??1Foo@@QAE@XZ'] == 0x12380
    assert tree['_memset'] == 0x1b0000


def test_guessed_names_only_what_nothing_in_the_tree_maps(monkeypatch, tmp_path):
    import types
    cli = _fake_tree(monkeypatch, tmp_path, [
        ('matched', 'func_00011000.cpp', '/* sym: ??0Foo@@QAE@XZ = 0x12340 */\n'),
    ])
    verdict = types.SimpleNamespace(assumed={'??0Foo@@QAE@XZ': 0x12340, '??0Bar@@QAE@XZ': 0x15000})
    assert cli.guessed(verdict) == ['??0Bar@@QAE@XZ']


def test_call_gaps_lists_only_targets_called_a_different_number_of_times():
    from xbx.workbench import cli
    slot = evidence.Indirect('slot', 0x14)
    found = {0x12000: dict(retail=2, ours=2), slot: dict(retail=3, ours=2), 0x13000: dict(retail=0, ours=1)}
    assert sorted(cli.call_gaps(found), key=str) == sorted([(slot, 3, 2), (0x13000, 0, 1)], key=str)


# ------------------------------------------------------------------ our calls as the linker would place them

def _rider_verdict(placement, links=None):
    """A caller at BASE that calls a function whose body is in the same object (a rider)."""
    from types import SimpleNamespace
    from xbx import coff
    import cofftool
    caller, rider = '?func_00011000@@YAXXZ', '?func_00012000@@YAXXZ'
    data = bytes.fromhex('e800000000' 'c3')
    obj = coff.Coff(cofftool.build(
        [dict(name='.text', data=data, flags=cofftool.TEXT, relocs=[(1, rider, coff.REL_REL32)], comdat=1),
         dict(name='.text', data=bytes.fromhex('33c0c3'), flags=cofftool.TEXT, comdat=1)],
        [dict(name=caller, section=1, type=cofftool.FUNCTION), dict(name=rider, section=2, type=cofftool.FUNCTION)]))
    blocks = {b.name: b for b in obj.functions()}
    return SimpleNamespace(ours=data, mask=[False] * len(data), obj=obj, primary=caller, addr=0x11000,
                           placement={blocks[n].key: at for n, at in placement.items()}, links=links or {}, assumed={})


def _call_target(verdict):
    from xbx.workbench import cli
    data = cli.linked_ours(verdict)
    return (verdict.addr + 5 + int.from_bytes(data[1:5], 'little', signed=True)) & 0xFFFFFFFF


def test_a_call_of_a_rider_goes_where_its_name_says(monkeypatch):
    from xbx.workbench import asm, cli
    monkeypatch.setattr(cli, 'tree_symbols', lambda: {})
    monkeypatch.setattr(asm, 'apply_mask', lambda data, mask: bytes(data))
    rider = '?func_00012000@@YAXXZ'
    assert _call_target(_rider_verdict({})) == 0x12000                       # from its name
    assert _call_target(_rider_verdict({}, {rider: 0x14000})) == 0x14000     # a sym line wins over the name
    assert _call_target(_rider_verdict({rider: 0x2454589B})) == 0x12000      # not where misaligned bytes point
