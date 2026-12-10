"""
fao_data.py — بيانات المحاصيل الرسمية من FAOSTAT (منظمة الأغذية والزراعة): الإنتاج والمساحة والإنتاجية وسعر المنتج.

طريقتان للجلب:
  1. الملفات المجمعة الرسمية (Bulk Download) من bulks-faostat.fao.org، مفتوحة بلا تسجيل ولا مفتاح.
     هي الطريقة الافتراضية: يُنزَّل ملف المجال مرة واحدة (نحو 33 ميغابايت للإنتاج و11 للأسعار)
     ويُحفظ بجوار ملف التخزين المؤقت ويُحدَّث كل 30 يوماً، ثم تُقرأ منه صفوف الدولة فقط.
  2. واجهة FAOSTAT البرمجية، وتتطلب حساباً من بوابة المطورين (رمز Bearer):
     FAOSTAT_USERNAME و FAOSTAT_PASSWORD، أو FAOSTAT_TOKEN. تُستخدم بدل الملفات المجمعة إن ضُبطت.
لتعطيل FAOSTAT كلياً: FAOSTAT_BULK=0 بلا حساب.

المجالات:
  * QCL: Production (طن)، Area harvested (هكتار)، Yield.
  * PP: Producer Price (USD/tonne) — سعر بيع المزارع.
"""
from __future__ import annotations

import csv
import datetime as _dt
import io
import logging
import os
import re
import threading
import time
import zipfile
from typing import Any, Dict, List, Optional

import requests

from utils import data_cache

logger = logging.getLogger("CastlixFAO")

BASE = "https://faostatservices.fao.org/api/v1/"
PAGE = "https://www.fao.org/faostat/en/#data/{domain}"
BULK = {
    "QCL": "https://bulks-faostat.fao.org/production/Production_Crops_Livestock_E_All_Data_(Normalized).zip",
    "PP": "https://bulks-faostat.fao.org/production/Prices_E_All_Data_(Normalized).zip",
}
BULK_MAX_AGE = 30 * 86400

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


def _has_account() -> bool:
    return bool(os.getenv("FAOSTAT_TOKEN") or (os.getenv("FAOSTAT_USERNAME") and os.getenv("FAOSTAT_PASSWORD")))


def enabled() -> bool:
    return _has_account() or os.getenv("FAOSTAT_BULK", "1") != "0"


def _m49(iso3: str) -> Optional[int]:
    """رمز M49 الرسمي (FAOSTAT يستخدمه)؛ جدول Comtrade مع تصحيح استثناءاته، وإلا الرقم الدولي لأي دولة."""
    from utils.trade_data import M49
    got = {"IND": 356, "USA": 840, "FRA": 250, "CHE": 756, "NOR": 578}.get(iso3) or M49.get(iso3)
    if got:
        return got
    try:
        import pycountry
        c = pycountry.countries.get(alpha_3=iso3)
        return int(c.numeric) if c else None
    except (ImportError, ValueError):
        return None


_bulk_locks: Dict[str, threading.Lock] = {d: threading.Lock() for d in BULK}


def _bulk_file(domain: str) -> Optional[str]:
    """مسار ملف المجال المجمع، يُنزَّل عند غيابه أو قِدمه. يعيد None إن تعذر التنزيل ولا نسخة سابقة."""
    from utils.data_cache import _path as cache_path
    folder = os.path.join(os.path.dirname(cache_path()) or ".", "faostat")
    path = os.path.join(folder, f"{domain}.zip")
    with _bulk_locks[domain]:
        fresh = os.path.exists(path) and time.time() - os.path.getmtime(path) < BULK_MAX_AGE
        if fresh:
            return path
        tmp = path + ".part"
        try:
            os.makedirs(folder, exist_ok=True)
            with requests.get(BULK[domain], stream=True, timeout=(20, 120)) as r:
                r.raise_for_status()
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_content(1 << 20):
                        fh.write(chunk)
            zipfile.ZipFile(tmp).testzip()
            os.replace(tmp, path)
            logger.info("FAOSTAT: نُزّل الملف المجمع %s", domain)
            return path
        except (requests.RequestException, OSError, zipfile.BadZipFile) as exc:
            logger.warning("FAOSTAT: تعذر تنزيل الملف المجمع %s: %s", domain, exc)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return path if os.path.exists(path) else None


def _scan_bulk(path: str, m49: int, years: List[int]) -> List[Dict[str, Any]]:
    """صفوف الدولة للسنوات المطلوبة من ملف CSV داخل الملف المضغوط (قراءة متدفقة بلا تحميل الملف كله)."""
    needle = f'"\'{m49:03d}"'
    wanted = {str(y) for y in years}
    out: List[Dict[str, Any]] = []
    with zipfile.ZipFile(path) as zf:
        name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        with zf.open(name) as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")
            header = next(csv.reader([text.readline()]))
            idx = {h: i for i, h in enumerate(header)}
            for line in text:
                if needle not in line:
                    continue
                row = next(csv.reader([line]))
                if len(row) < len(header) or row[idx["Area Code (M49)"]].lstrip("'") != f"{m49:03d}":
                    continue
                if row[idx["Year"]] not in wanted:
                    continue
                if "Months" in idx and row[idx["Months"]] != "Annual value":
                    continue
                out.append({"Item Code": row[idx["Item Code"]], "Item": row[idx["Item"]],
                            "Element": row[idx["Element"]], "Year": row[idx["Year"]],
                            "Unit": row[idx["Unit"]], "Value": row[idx["Value"]]})
    return out


def _bulk_rows(domain: str, iso3: str, item: int, years: List[int]) -> List[Dict[str, Any]]:
    return [r for r in _bulk_country(domain, iso3, years) if str(r.get("Item Code")) == str(item)]


def _bulk_country(domain: str, iso3: str, years: List[int]) -> List[Dict[str, Any]]:
    """كل صفوف الدولة في المجال للسنوات المطلوبة (من الملف المجمع)."""
    m49 = _m49(iso3)
    if not m49:
        return []

    def fetch() -> List[Dict[str, Any]]:
        path = _bulk_file(domain)
        if not path:
            return []
        try:
            return _scan_bulk(path, m49, years)
        except (OSError, zipfile.BadZipFile, KeyError, StopIteration, csv.Error) as exc:
            logger.warning("FAOSTAT: تعذر قراءة الملف المجمع %s: %s", domain, exc)
            return []

    # كل صفوف الدولة في المجال تُخزَّن معاً، فالمحصول الثاني لا يحتاج قراءة الملف مرة أخرى
    return data_cache.cached("faostat_bulk", [domain, iso3, years], 30 * data_cache.DAY, fetch) or []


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
    if not _has_account():
        return _bulk_rows(domain, iso3, item, years)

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
            "url": PAGE.format(domain="QCL"), "official": True, "topic": "faostat", "year": int(ys[-1]),
            "title": f"FAOSTAT — {item_name} في {name_ar or iso3}",
            "content": f"بيانات منظمة الأغذية والزراعة (FAOSTAT) عن {item_name} في {name_ar or iso3}: " + "؛ ".join(parts) + ".",
        })
    return out


# بنود FAOSTAT التجميعية (مجموعات مثل «الحبوب الأولية») رموزها 1700 فأكثر: تُستبعد من ترتيب المنتجات
_AGGREGATE_FROM = 1700


def top_products(iso3: Optional[str], n: int = 10) -> List[Dict[str, Any]]:
    """أكبر المنتجات الزراعية والحيوانية للدولة بالكمية (طن) في أحدث سنة متاحة، من الملف المجمع."""
    if not iso3 or os.getenv("CASTLIX_OFFLINE") == "1" or os.getenv("FAOSTAT_BULK", "1") == "0":
        return []
    this_year = _dt.date.today().year
    rows = _bulk_country("QCL", iso3, list(range(this_year - 6, this_year)))
    prod: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        if r.get("Element") != "Production" or str(r.get("Unit")) != "t":
            continue
        try:
            code = int(str(r.get("Item Code")).lstrip("'"))
        except ValueError:
            continue
        v = _num(r)
        if code >= _AGGREGATE_FROM or not v:
            continue
        cur = prod.get(str(code))
        if not cur or str(r.get("Year")) > cur["year"]:
            prod[str(code)] = {"item": r.get("Item"), "code": code, "year": str(r.get("Year")), "tonnes": v}
    return sorted(prod.values(), key=lambda x: -x["tonnes"])[:n]


def products_finding(iso3: Optional[str], name_ar: str, n: int = 10) -> List[Dict[str, Any]]:
    """مقتطف رسمي بأكبر المنتجات الزراعية للدولة (لمسح الفرص على مستوى الدولة)."""
    top = top_products(iso3, n)
    if not top:
        return []
    year = max(int(t["year"]) for t in top)
    return [{
        "url": PAGE.format(domain="QCL"), "official": True, "topic": "faostat", "year": year,
        "title": f"FAOSTAT — أكبر المنتجات الزراعية والحيوانية في {name_ar or iso3}",
        "content": (f"أكبر المنتجات الزراعية والحيوانية في {name_ar or iso3} بالكمية حسب منظمة الأغذية والزراعة "
                    "(أحدث سنة متاحة لكل منتج): "
                    + "؛ ".join(f"{t['item']}: {t['tonnes']:,.0f} طن ({t['year']})" for t in top) + "."),
        "products": top,
    }]
