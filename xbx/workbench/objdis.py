"""List the code of a compiled object: `xbx objdis FILE.cpp|FILE.obj [NAME...]`.

For small models of a compiler behaviour (a few functions in a scratch file, no retail counterpart),
where `xbx diff` and `xbx asm` do not apply: compile the file with the project's flags (or read an
object `xbx cc` wrote) and print every function, each instruction at its offset in the function, with
the symbol a relocation points at written after it (`call 0x1a  ; ?q@@YAHXZ`). Nothing is skipped:
alignment padding inside a function shows as the nops the compiler wrote, and a switch's jump and index
tables after the code are listed as data (`dd $L309 (+0x14)`, `db 00 01 01 02`), not decoded. NAME arguments keep only the
functions whose (decorated) name contains one of them.
"""
import argparse, os, sys, tempfile

import capstone

from .. import coff

MD = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)


def _data_start(obj, block, targets):
    """Where the code of a block ends and its tables begin: the lowest in-block label that an instruction
    reads memory at (`jmp dword ptr [eax*4 + $L]`, `movzx eax, byte ptr [eax + $L]`), else the block's end."""
    start = block.size
    for ins in MD.disasm(block.data, 0):
        if ins.address >= start:
            break
        if '[' not in ins.op_str:
            continue
        for o in range(ins.address, ins.address + ins.size):
            sym = targets.get(o)
            if sym is not None and sym.section == block.section.index and block.start < sym.value < block.end:
                start = min(start, sym.value - block.start)
    return start


def listing(obj, names=()):
    """Lines for every function of a Coff whose name contains one of names (all when names is empty).
    Code is listed instruction by instruction; a switch's tables after the code as `dd` (a target, with its
    offset in the function) and `db` lines."""
    out = []
    for block in obj.functions():
        if names and not any(n in block.name for n in names):
            continue
        targets = {r.offset - block.start: obj.symbol(r.symbol) for r in block.relocations}
        code_end = _data_start(obj, block, targets)
        out.append(f'{block.name}:  ({block.size:#x} bytes)')
        end = 0
        for ins in MD.disasm(block.data[:code_end], 0):
            text = f'  {ins.address:04x}  {ins.mnemonic} {ins.op_str}'.rstrip()
            named = [targets[o].name for o in range(ins.address, ins.address + ins.size) if o in targets]
            out.append(text + (f'  ; {", ".join(named)}' if named else ''))
            end = ins.address + ins.size
        if end < code_end:
            out.append(f'  {end:04x}  (undecoded: {block.data[end:code_end].hex(" ")})')
        at = code_end
        while at < block.size:
            sym = targets.get(at)
            if sym is not None and at + 4 <= block.size:
                where = (f' (+{sym.value - block.start:#x})'
                         if sym.section == block.section.index and block.start <= sym.value < block.end else '')
                out.append(f'  {at:04x}  dd {sym.name}{where}')
                at += 4
            else:
                stop = min([o for o in targets if o > at] + [block.size])
                out.append(f'  {at:04x}  db {block.data[at:stop].hex(" ")}')
                at = stop
    return out


def main(argv=None):
    p = argparse.ArgumentParser(prog='xbx objdis', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('file', metavar='FILE.cpp|FILE.obj', help='a source to compile with the project flags, or an object')
    p.add_argument('names', nargs='*', metavar='NAME', help='only functions whose name contains one of these')
    a = p.parse_args(argv)
    from .. import project as project_module, toolchain
    try:
        if a.file.lower().endswith('.obj'):
            obj = coff.load(a.file)
        else:
            project = project_module.current()
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, 'objdis.obj')
                toolchain.for_project(project).compile(a.file, path, project.cflags, project.includes)
                obj = coff.load(path)
    except (toolchain.ToolError, project_module.ProjectError, coff.CoffError, OSError) as e:
        sys.exit(f'error: {e}')
    lines = listing(obj, a.names)
    if not lines:
        sys.exit(f'error: no function in {a.file}' + (f' matching {" ".join(a.names)}' if a.names else ''))
    print('\n'.join(lines))
    return 0


if __name__ == '__main__':
    sys.exit(main())
