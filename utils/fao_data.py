"""
fao_data.py — بيانات المحاصيل الرسمية من FAOSTAT (منظمة الأغذية والزراعة): الإنتاج والمساحة والإنتاجية وسعر المنتج.

واجهة FAOSTAT تتطلب حساباً مجانياً من بوابة المطورين:
  FAOSTAT_USERNAME و FAOSTAT_PASSWORD (يُجلب رمز دخول صالح لساعة ويُجدد تلقائياً)،
  أو FAOSTAT_TOKEN (رمز جاهز صالح لساعة).
بدون حساب تُتخطى هذه الخطوة بهدوء.

المجالات:
  * QCL: Production (طن)، Area harvested (هكتار)، Yield.
  * PP: Producer Price (USD/tonne) — سعر بيع المزارع.
"""
from __future__ import annotations

import datetime as _dt
import logging
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from utils import data_cache

logger = logging.getLogger("CastlixFAO")

BASE = "https://faostatservices.fao.org/api/v1/"
PAGE = "https://www.fao.org/faostat/en/#data/{domain}"

# أهم المحاصيل: الاسم (عربي/إنجليزي) ← رمز البند في FAOSTAT
ITEMS: Dict[str, int] = {
    "سمسم": 289, "sesame": 289, "فول سوداني": 242, "groundnut": 242, "peanut": 242,
    "قمح": 15, "wheat": 15, "ذرة شامية": 56, "maize": 56, "corn": 56, "أرز": 27, "ارز": 27, "rice": 27,
    "ذرة رفيعة": 83, "sorghum": 83, "دخن": 79, "millet": 79, "شعير": 44, "barley": 44,
    "تمور": 577, "تمر": 577, "dates": 577, "بن": 656, "قهوة": 656, "coffee": 656, "كاكاو": 661, "cocoa": 661,
    "صويا": 236, "soy": 236, "قطن": 328, "cotton": 328, "زيتون": 260, "olive": 260,
    "طماطم": 388, "tomato": 388, "بطاطس": 116, "potato": 116, "بصل": 403, "onion": 403,
    "موز": 486, "banana": 486, "قصب السكر": 156, "sugar cane": 156, "كاجو": 217, "cashew": 217,
    "عباد الشمس": 267, "sunflower": 267, "كسافا": 125, "cassava": 125, "مانجو": 571, "mango": 571,
    "حمص": 191, "chickpea": 191, "عدس": 201, "lentil": 201, "شاي": 667, "tea": 667,
}

_token: Dict[str, Any] = {"value": None, "exp": 0.0}
_lock = threading.Lock()


def enabled() -> bool:
    return bool(os.getenv("FAOSTAT_TOKEN") or (os.getenv("FAOSTAT_USERNAME") and os.getenv("FAOSTAT_PASSWORD")))


def _auth_header() -> Optional[Dict[str, str]]:
    tok = os.getenv("FAOSTAT_TOKEN")
    if tok:
        return {"Authorization": f"Bearer {tok}"}
    with _lock:
        if _token["value"] and _token["exp"] > time.time():
            return {"Authorization": f"Bearer {_token['value']}"}
        try:
            r = requests.post(BASE + "auth/login", timeout=20,
                              data={"username": os.getenv("FAOSTAT_USERNAME"), "password": os.getenv("FAOSTAT_PASSWORD")})
            r.raise_for_status()
            _token["value"] = r.json()["AuthenticationResult"]["AccessToken"]
            _token["exp"] = time.time() + 50 * 60
            return {"Authorization": f"Bearer {_token['value']}"}
        except (requests.RequestException, ValueError, KeyError) as exc:
            logger.warning("FAOSTAT: تعذر تسجيل الدخول: %s", exc)
            return None


def _rows(domain: str, iso3: str, item: int, years: List[int]) -> List[Dict[str, Any]]:
    if os.getenv("CASTLIX_OFFLINE") == "1" or not enabled():
        return []

    def fetch() -> List[Dict[str, Any]]:
        headers = _auth_header()
        if not headers:
            return []
        params = [("area", iso3), ("area_cs", "ISO3"), ("item", str(item)),
                  ("year", ",".join(str(y) for y in years)), ("show_unit", "true"),
                  ("output_type", "objects"), ("limit", "-1")]
        try:
            r = requests.get(BASE + f"data/{domain}", params=params, headers=headers, timeout=30)
            r.raise_for_status()
            return r.json().get("data") or []
        except (requests.RequestException, ValueError) as exc:
            logger.warning("FAOSTAT %s: تعذر جلب %s/%s: %s", domain, iso3, item, exc)
            return []

    return data_cache.cached("faostat", [domain, iso3, item, years], 30 * data_cache.DAY, fetch) or []


def resolve_items(text: str, codes: Optional[List[Any]] = None) -> List[int]:
    """رموز FAOSTAT: من المخطط إن أعطاها أرقاماً صالحة، وإلا من أسماء المحاصيل في وصف المشروع."""
    out: List[int] = []
    for c in codes or []:
        if isinstance(c, (int, float)) or (isinstance(c, str) and c.strip().isdigit()):
            n = int(c)
            if 0 < n < 2000 and n not in out:
                out.append(n)
    low = (text or "").lower()
    for name, code in ITEMS.items():
        # العربية تقبل «ال» التعريف قبل الاسم؛ الإنجليزية بحدود كلمة
        hit = re.search(rf"\b{re.escape(name)}(?:e?s)?\b", low) if name.isascii() else name in low
        if code and hit and code not in out:
            out.append(code)
    return out[:2]


def _num(row: Dict[str, Any]) -> Optional[float]:
    try:
        return float(str(row.get("Value")).replace(",", ""))
    except (TypeError, ValueError):
        return None


def crop_findings(iso3: Optional[str], name_ar: str, items: List[int]) -> List[Dict[str, Any]]:
    """مقتطف رسمي لكل محصول: الإنتاج والمساحة لآخر 5 سنوات وسعر المنتج بالدولار للطن."""
    if not iso3 or not items or not enabled():
        return []
    this_year = _dt.date.today().year
    years = list(range(this_year - 6, this_year))
    out: List[Dict[str, Any]] = []
    for item in items:
        qcl = _rows("QCL", iso3, item, years)
        if not qcl:
            continue
        item_name = qcl[0].get("Item") or str(item)
        series: Dict[str, Dict[str, float]] = {}
        for r in qcl:
            el, v = str(r.get("Element") or ""), _num(r)
            if v is not None and el in ("Production", "Area harvested", "Yield"):
                series.setdefault(el, {})[str(r.get("Year"))] = v
        prod = series.get("Production") or {}
        if not prod:
            continue
        ys = sorted(prod)
        parts = [f"الإنتاج (طن): " + "، ".join(f"{y}: {prod[y]:,.0f}" for y in ys)]
        area = series.get("Area harvested") or {}
        if area:
            last = sorted(area)[-1]
            parts.append(f"المساحة المحصودة {area[last]:,.0f} هكتار ({last})")
        if len(ys) >= 2 and prod[ys[0]] > 0:
            n = int(ys[-1]) - int(ys[0])
            if n > 0:
                cagr = (prod[ys[-1]] / prod[ys[0]]) ** (1 / n) - 1
                parts.append(f"متوسط النمو السنوي للإنتاج {cagr:.1%} ({ys[0]}–{ys[-1]})")
        pp = [r for r in _rows("PP", iso3, item, years)
              if "USD" in str(r.get("Unit") or "") and _num(r) is not None]
        if pp:
            last = max(pp, key=lambda r: str(r.get("Year")))
            parts.append(f"سعر المنتج (المزرعة) {_num(last):,.0f} دولار/طن ({last.get('Year')})")
        out.append({
            "url": PAGE.format(domain="QCL"), "official": True, "topic": "faostat",
            "title": f"FAOSTAT — {item_name} في {name_ar or iso3}",
            "content": f"بيانات منظمة الأغذية والزراعة (FAOSTAT) عن {item_name} في {name_ar or iso3}: " + "؛ ".join(parts) + ".",
        })
    return out
