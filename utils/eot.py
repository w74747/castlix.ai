"""
eot.py — تغليف خط TrueType بصيغة Embedded OpenType (EOT) غير مضغوطة.

هذه هي صيغة ملفات ppt/fonts/*.fntdata التي يقرأ منها PowerPoint وLibreOffice الخطوط المضمّنة في ملف PPTX،
فيظهر العرض بخط Tajawal حتى على جهاز لا يحوي الخط. لا تحتاج مكتبات إضافية: نقرأ الجداول اللازمة
(OS/2 وhead وname) مباشرة من ملف الخط.
"""
from __future__ import annotations

import struct
from typing import Dict, Tuple


def _tables(ttf: bytes) -> Dict[str, Tuple[int, int]]:
    n = struct.unpack(">H", ttf[4:6])[0]
    out = {}
    for i in range(n):
        tag, _, off, length = struct.unpack(">4sIII", ttf[12 + 16 * i: 28 + 16 * i])
        out[tag.decode("latin-1")] = (off, length)
    return out


def _names(ttf: bytes, name_off: int) -> Dict[int, str]:
    _, count, str_off = struct.unpack(">HHH", ttf[name_off: name_off + 6])
    out: Dict[int, str] = {}
    for i in range(count):
        pid, eid, lang, nid, length, off = struct.unpack(">6H", ttf[name_off + 6 + 12 * i: name_off + 18 + 12 * i])
        if pid == 3 and eid in (0, 1) and lang == 0x409 and nid not in out:
            raw = ttf[name_off + str_off + off: name_off + str_off + off + length]
            out[nid] = raw.decode("utf-16-be", "replace")
    return out


def ttf_family(ttf: bytes) -> str:
    """اسم عائلة الخط (المعرّف 16 إن وُجد، وإلا 1)."""
    names = _names(ttf, _tables(ttf)["name"][0])
    return names.get(16) or names.get(1) or ""


def ttf_to_eot(ttf: bytes) -> bytes:
    t = _tables(ttf)
    os2, _ = t["OS/2"]
    head, _ = t["head"]
    os2_version = struct.unpack(">H", ttf[os2: os2 + 2])[0]
    weight, fs_type = struct.unpack(">H2xH", ttf[os2 + 4: os2 + 10])
    panose = ttf[os2 + 32: os2 + 42]
    ur = struct.unpack(">4I", ttf[os2 + 42: os2 + 58])
    fs_selection = struct.unpack(">H", ttf[os2 + 62: os2 + 64])[0]
    cp = struct.unpack(">2I", ttf[os2 + 78: os2 + 86]) if os2_version >= 1 else (0, 0)
    checksum_adj = struct.unpack(">I", ttf[head + 8: head + 12])[0]
    names = _names(ttf, t["name"][0])

    def s(nid: int) -> bytes:
        b = (names.get(nid) or "").encode("utf-16-le")
        return struct.pack("<H", len(b)) + b

    body = (
        struct.pack("<I", 0x00020001)              # Version
        + struct.pack("<I", 0)                     # Flags: بلا ضغط ولا تشفير
        + panose
        + struct.pack("<BBIHH", 1, fs_selection & 1, weight, fs_type, 0x504C)
        + struct.pack("<4I", *ur) + struct.pack("<2I", *cp)
        + struct.pack("<I", checksum_adj) + struct.pack("<4I", 0, 0, 0, 0)
        + struct.pack("<H", 0) + s(1)
        + struct.pack("<H", 0) + s(2)
        + struct.pack("<H", 0) + s(5)
        + struct.pack("<H", 0) + s(4)
        + struct.pack("<H", 0) + struct.pack("<H", 0)   # Padding5 + RootStringSize
    )
    total = 8 + len(body) + len(ttf)
    return struct.pack("<II", total, len(ttf)) + body + ttf
