"""
sourcing.py — قواعد التوثيق المشتركة بين الوكلاء: لا رقم بلا مصدر.

  * بطاقة المصدر: لكل رقم الجهة الناشرة والرابط وتاريخ النشر وتاريخ الاطلاع والجملة الأصلية التي ورد فيها.
  * الجملة الأصلية تُستخرج آلياً من نص المصدر (أو يقدّمها النموذج اللغوي فنتحقق أنها موجودة فعلاً في النص).
  * التحقق المتقاطع: رقمان من مصدرين مستقلين (نطاقين مختلفين) يتقاربان في حدود CROSS_CHECK_TOLERANCE.
  * حداثة الأسعار: مصدر سعر أقدم من PRICE_MAX_AGE_YEARS لا يُعتمد له رقم سعر.
  * وسائل التواصل: مؤشر غير رسمي، لا يكفي وحده لاعتماد رقم بثقة أعلى من منخفضة.
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Dict, List, Optional, Tuple

import config
from utils.data_age import finding_year

MISSING = "غير متوفر"
MISSING_SOURCE = ("غير متوفر: لم يُعثر على مصدر منشور لهذا الرقم. القيمة المعروضة مرجعية للحساب فقط "
                  "وليست تقديراً، والمطلوب لتكون النتيجة موجبة مذكور في حد الجدوى")
# مفاتيح أرقام الأسعار والتكاليف التي يشترط لها مصدر حديث
PRICE_KEYS = ("price", "var_cost", "capex", "fixed_opex")
_SENT = re.compile(r"(?<=[.!?؟؛;\n•])\s+|\n+")
_SPACE = re.compile(r"\s+")


def host(url: str) -> str:
    h = (url or "").split("/")[2] if "://" in (url or "") else ""
    return h[4:] if h.startswith("www.") else h


def _norm(s: str) -> str:
    return _SPACE.sub(" ", (s or "").replace("‏", "").replace("‎", "")).strip().lower()


def sentences(text: str) -> List[str]:
    return [s.strip() for s in _SENT.split(text or "") if s and s.strip()]


def find_quote(value: float, text: str, limit: int = 240) -> Optional[str]:
    """أول جملة في النص يرد فيها الرقم (أو صيغته المئوية) ضمن هامش 2%، أو None."""
    from agents.verifier import literal_match
    for s in sentences(text):
        if literal_match(float(value), s):
            return s[:limit]
    return None


def quote_in(quote: str, text: str) -> bool:
    """هل الجملة المقتبسة موجودة فعلاً في نص المصدر (بعد توحيد المسافات)؟"""
    q = _norm(quote)
    return len(q) >= 8 and q in _norm(text)


def evidence(f: Dict[str, Any], quote: Optional[str] = None, today: Optional[_dt.date] = None) -> Dict[str, Any]:
    """بطاقة مصدر رقم واحد."""
    pub = str(f.get("published_date") or "")[:10] or (str(f.get("data_year") or f.get("year") or "") or None)
    return {
        "url": f.get("url") or "", "title": str(f.get("title") or "")[:120], "publisher": host(f.get("url") or ""),
        "published": pub, "accessed": (today or _dt.date.today()).isoformat(),
        "quote": (quote or "")[:240] or None, "official": bool(f.get("official")), "social": is_social(f),
    }


def evidence_text(ev: Dict[str, Any]) -> str:
    """سطر مختصر يُلحق بمصدر الفرضية: الجهة، وتاريخ النشر والاطلاع، والجملة الأصلية."""
    bits = [ev.get("publisher") or "مصدر"]
    if ev.get("published"):
        bits.append(f"نُشر {ev['published']}")
    bits.append(f"اطُّلع عليه {ev['accessed']}")
    txt = "، ".join(bits)
    if ev.get("quote"):
        txt += f": «{ev['quote']}»"
    return txt


def is_social(f: Dict[str, Any]) -> bool:
    if f.get("social"):
        return True
    h = host(f.get("url") or "")
    return any(h == d or h.endswith("." + d) for d in ("x.com", "twitter.com", *config.SOCIAL_SITES))


def price_fresh(f: Dict[str, Any], today: Optional[_dt.date] = None) -> bool:
    """مصدر السعر حديث بما يكفي؟ المصادر بلا سنة معروفة تُقبل (لا نحكم على ما لا نعرف عمره)."""
    y = finding_year(f)
    if not y:
        return True
    return (today or _dt.date.today()).year - int(y) <= config.PRICE_MAX_AGE_YEARS


def cross_check(a: float, b: float, tol: Optional[float] = None) -> Tuple[str, float]:
    """('agree' أو 'diverge'، الفرق النسبي) بين قيمتين من مصدرين."""
    tol = config.CROSS_CHECK_TOLERANCE if tol is None else tol
    if a <= 0 or b <= 0:
        return "diverge", 1.0
    gap = abs(a - b) / max(a, b)
    return ("agree" if gap <= tol else "diverge"), gap


def independent(f1: Dict[str, Any], f2: Dict[str, Any]) -> bool:
    """مصدران مستقلان: نطاقان مختلفان (لا صفحتان من الموقع نفسه)."""
    h1, h2 = host(f1.get("url") or ""), host(f2.get("url") or "")
    return bool(h1 and h2 and h1 != h2)


def ref_index(v: Any, n_findings: int) -> Optional[int]:
    """رقم مقتطف صالح من مخرجات النموذج اللغوي، أو None."""
    n = int(v) if isinstance(v, (int, float)) or (isinstance(v, str) and v.strip().isdigit()) else None
    return n if n is not None and 1 <= n <= n_findings else None
