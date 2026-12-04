"""text_fix.py — إصلاح النصوص التي فُكّ ترميزها خطأً في نتائج البحث."""


def fix_mojibake(s: str) -> str:
    """يصلح العناوين التي فُكّ ترميزها خطأً (مثل â€œ بدل علامة التنصيص)."""
    if not s or not any(m in s for m in ("â€", "Ã", "Ø", "Ù")):
        return s
    raw = bytearray()
    for ch in s:
        try:
            raw += ch.encode("cp1252")
        except UnicodeEncodeError:
            if ord(ch) < 256:
                raw.append(ord(ch))   # بايتات C1 التي لا يعرّفها cp1252
            else:
                return s
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return s
