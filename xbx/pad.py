"""Padding between functions: what a linker or an assembler's `align` leaves there."""

# int3 and nop (the compilers' and linker's fill), then MASM's multi-byte fills for `align`
FILLS = (b'\xcc', b'\x90',
         b'\x8b\xff',                          # mov edi, edi
         b'\x8b\xc0',                          # mov eax, eax
         b'\x8d\x49\x00',                      # lea ecx, [ecx+0]
         b'\x8d\x64\x24\x00',                  # lea esp, [esp+0]
         b'\x8d\x9b\x00\x00\x00\x00',          # lea ebx, [ebx+0]
         b'\x8d\xa4\x24\x00\x00\x00\x00')      # lea esp, [esp+0]
MAX_GAP = 15


def is_padding(data):
    """True when data is nothing but fill sequences (an empty string is padding)."""
    data = bytes(data)
    k = 0
    while k < len(data):
        for fill in FILLS:
            if data.startswith(fill, k):
                k += len(fill)
                break
        else:
            return False
    return True


def is_jump_filler(data):
    """True when data, which ends at a 16-byte boundary, is an assembler's filler: a short jmp to its end over nothing
    but fill sequences and, at most, further short jmps to that same end."""
    data = bytes(data)
    if not 2 < len(data) <= MAX_GAP or data[0] != 0xEB:
        return False
    k = 0
    while k < len(data):
        if data[k] == 0xEB and k + 1 < len(data) and k + 2 + data[k + 1] == len(data):
            k += 2
            continue
        fill = next((f for f in FILLS if data.startswith(f, k)), None)
        if fill is None:
            return False
        k += len(fill)
    return True


def _ends_in_ret(image, addr, code):
    end = addr + code
    if image.read(end - 1, 1) == b'\xc3':
        return True
    return code >= 3 and image.read(end - 3, 1) == b'\xc2' and image.read(end - 1, 1) == b'\x00'      # ret n


def before_jump_filler(project, image, addr, size):
    """The bytes of code of a function xbx.toml lists in [rules] jump_filler, when retail's code there ends in a `ret`
    that an assembler's filler follows up to the next 16-byte boundary (is_jump_filler). The function's row (size
    bytes) ends before the jmp or right after it. None for every other function, and when retail holds anything
    else there: the whole row is then compared."""
    if addr not in getattr(project, 'jump_filler', ()):
        return None
    for code in (size, size - 2):
        if code < 1:
            continue
        end = addr + code
        if _ends_in_ret(image, addr, code) and is_jump_filler(image.read(end, -end % 16)):
            return code
    return None
