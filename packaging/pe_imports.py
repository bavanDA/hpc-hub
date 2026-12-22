"""The DLLs a Windows program imports, read from its PE headers (standard library only, so it runs on any system).

The release build checks the VPN helper and tunnel with --system-only: the helper runs as administrator, and a DLL
that isn't Windows' own (Visual C++'s VCRUNTIME140.dll, a library's) is looked for beside the program and on the PATH,
which need not be admin-only folders. Built with +crt-static (.github/workflows/build.yml), they carry the runtime.

    python packaging/pe_imports.py <program.exe>...                 the DLLs each imports
    python packaging/pe_imports.py --system-only <program.exe>...   exit 1 if any imports a DLL not on SYSTEM
"""

import re
import struct
import sys
from pathlib import Path

API_SET = re.compile(r"(api|ext)-ms-win-[a-z0-9-]+\.dll", re.I)  # Windows' own names, resolved by its loader
# DLLs every supported Windows keeps in System32. A new import fails until it is added here: only one that is there.
SYSTEM = frozenset(f"{name}.dll" for name in (
    "advapi32", "bcrypt", "bcryptprimitives", "combase", "crypt32", "iphlpapi", "kernel32", "kernelbase", "ntdll",
    "ole32", "oleaut32", "rpcrt4", "sechost", "secur32", "shell32", "user32", "userenv", "ws2_32"))


def not_system(names) -> list[str]:
    """The names that are neither one of Windows' API sets nor one of the SYSTEM DLLs."""
    return [n for n in names if not API_SET.fullmatch(n) and n.lower() not in SYSTEM]


def _u16(data: bytes, at: int) -> int:
    return struct.unpack_from("<H", data, at)[0]


def _u32(data: bytes, at: int) -> int:
    return struct.unpack_from("<I", data, at)[0]


def imports(data: bytes) -> list[str]:
    """The DLL names in the program's import and delay-load tables, in their order. ValueError if it isn't a PE."""
    try:
        if data[:2] != b"MZ":
            raise ValueError("not a Windows program (no MZ header)")
        pe = _u32(data, 0x3C)
        if data[pe:pe + 4] != b"PE\0\0":
            raise ValueError("not a Windows program (no PE header)")
        sections, optional_size = _u16(data, pe + 6), _u16(data, pe + 20)
        opt = pe + 24
        magic = _u16(data, opt)
        if magic not in (0x10B, 0x20B):
            raise ValueError(f"unknown optional header {magic:#x}")
        image_base = _u32(data, opt + 28) if magic == 0x10B else struct.unpack_from("<Q", data, opt + 24)[0]
        dirs = opt + (96 if magic == 0x10B else 112)
        table = [struct.unpack_from("<IIIIII", data, opt + optional_size + 40 * i)[2:6] for i in range(sections)]
    except struct.error:
        raise ValueError("not a Windows program (cut short)") from None

    def offset(rva: int) -> int:
        for virtual_size, virtual_address, raw_size, raw_pointer in table:
            if virtual_address <= rva < virtual_address + max(virtual_size, raw_size):
                return rva - virtual_address + raw_pointer
        raise ValueError(f"address {rva:#x} is in no section")

    def name(rva: int) -> str:
        at = offset(rva)
        return data[at:data.index(b"\0", at)].decode("ascii", "replace")

    out: list[str] = []
    try:
        rva = _u32(data, dirs + 8 * 1)  # IMAGE_DIRECTORY_ENTRY_IMPORT
        if rva:
            at = offset(rva)
            while any(data[at:at + 20]):
                out.append(name(_u32(data, at + 12)))
                at += 20
        rva = _u32(data, dirs + 8 * 13)  # IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT
        if rva:
            at = offset(rva)
            while any(data[at:at + 32]):
                attributes, dll = _u32(data, at), _u32(data, at + 4)
                out.append(name(dll if attributes & 1 else dll - image_base))
                at += 32
    except (struct.error, IndexError):
        raise ValueError("not a Windows program (an import table runs past its end)") from None
    return out


def main(argv: list[str]) -> int:
    check = argv[:1] == ["--system-only"]
    programs = argv[1:] if check else argv
    if not programs:
        print(__doc__.strip().splitlines()[-2:][0].strip(), file=sys.stderr)
        return 2
    bad = 0
    for program in programs:
        names = imports(Path(program).read_bytes())
        print(f"{program}: {', '.join(names) or '(none)'}")
        found = not_system(names)
        if check and found:
            print(f"{program} imports DLLs that are not Windows' own ({', '.join(found)}): build Visual C++'s runtime"
                  " in with +crt-static, and link other libraries statically", file=sys.stderr)
            bad = 1
    return bad


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
