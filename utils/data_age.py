"""
data_age.py — تنبيه قِدم البيانات: أي مصدر عمر بياناته أكثر من سنتين يوسم بتحذير.

سنة المقتطف تُؤخذ بالترتيب من:
  1. الحقل year (تضعه المصادر الرسمية: البنك الدولي، FAOSTAT، Comtrade، Pink Sheet، PSD...).
  2. تاريخ النشر published_date (من Tavily أو Exa إن توفر).
مقتطفات البحث بلا سنة معروفة لا توسم، فلا نحكم على ما لا نعرف عمره.
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Dict, List, Optional

MAX_AGE_YEARS = 2
_YEAR = re.compile(r"(19|20)\d{2}")


def _this_year(today: Optional[_dt.date] = None) -> int:
    return (today or _dt.date.today()).year


def is_stale(year: Optional[int], today: Optional[_dt.date] = None) -> bool:
    return bool(year) and _this_year(today) - int(year) > MAX_AGE_YEARS


def stale_tag(year: Optional[int]) -> str:
    return f"⚠ بيانات قديمة ({year})"


def finding_year(f: Dict[str, Any]) -> Optional[int]:
    y = f.get("year")
    if isinstance(y, (int, float)) and 1900 < int(y) < 2200:
        return int(y)
    if isinstance(y, str) and _YEAR.search(y):
        return int(_YEAR.search(y).group(0))
    pub = str(f.get("published_date") or "")
    m = _YEAR.search(pub)
    return int(m.group(0)) if m else None


def mark_stale(findings: List[Dict[str, Any]], today: Optional[_dt.date] = None) -> int:
    """يضع stale=True وdata_year على المقتطفات القديمة. يعيد عددها."""
    n = 0
    for f in findings:
        y = finding_year(f)
        if y:
            f["data_year"] = y
        if is_stale(y, today):
            f["stale"] = True
            n += 1
    return n


def stale_note(findings: List[Dict[str, Any]]) -> Optional[str]:
    """ملاحظة للملف إن وُجدت مقتطفات قديمة."""
    old = [f for f in findings if f.get("stale")]
    if not old:
        return None
    oldest = min(f.get("data_year") or 9999 for f in old)
    return (f"{len(old)} من مصادر الملف بياناتها أقدم من {MAX_AGE_YEARS} سنتين (أقدمها {oldest})، "
            "ووُسمت بعبارة «بيانات قديمة» في تذييلات المصادر. يُنصح بتحديثها من المصدر قبل الاعتماد عليها.")
