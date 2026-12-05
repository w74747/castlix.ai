"""
usda_psd.py — USDA FAS PSD (Production, Supply and Distribution): إنتاج واستهلاك واستيراد وتصدير السلع الزراعية
لكل دولة، مع تقدير USDA للسنة التسويقية الجارية والقادمة. مفتوح بلا مفتاح عبر الملفات المجمعة (CSV مضغوط).

يُنزَّل ملف مجموعة السلعة (اللحوم، الحبوب، البذور الزيتية...) مرة ويُحدَّث كل 14 يوماً، ثم تُقرأ صفوف الدولة فقط.
الروابط قابلة للتغيير بالمتغير PSD_BASE_URL. لتعطيله: USDA_PSD=0.

الأعمدة المتوقعة: Commodity_Description, Country_Name, Market_Year, Attribute_Description, Unit_Description, Value.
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
from utils.country_data import COUNTRY_EN

logger = logging.getLogger("CastlixUSDAPSD")

PAGE = "https://apps.fas.usda.gov/psdonline/app/index.html#/app/advQuery"
MAX_AGE = 14 * 86400

# السلعة ← (المجموعة، بداية Commodity_Description بأحرف صغيرة، الاسم العربي)
COMMODITIES: Dict[str, tuple] = {
    "beef": ("livestock", "meat, beef", "لحم البقر والعجول"),
    "chicken": ("livestock", "meat, chicken", "لحم الدجاج"),
    "pork": ("livestock", "meat, swine", "لحم الخنزير"),
    "wheat": ("grains_pulses", "wheat", "القمح"),
    "corn": ("grains_pulses", "corn", "الذرة الشامية"),
    "rice": ("grains_pulses", "rice, milled", "الأرز"),
    "barley": ("grains_pulses", "barley", "الشعير"),
    "sorghum": ("grains_pulses", "sorghum", "الذرة الرفيعة"),
    "millet": ("grains_pulses", "millet", "الدخن"),
    "soybean": ("oilseeds", "oilseed, soybean", "فول الصويا"),
    "soybean_oil": ("oilseeds", "oil, soybean", "زيت الصويا"),
    "soybean_meal": ("oilseeds", "meal, soybean", "كسب الصويا"),
    "palm_oil": ("oilseeds", "oil, palm", "زيت النخيل"),
    "peanut": ("oilseeds", "oilseed, peanut", "الفول السوداني"),
    "peanut_oil": ("oilseeds", "oil, peanut", "زيت الفول السوداني"),
    "sunflower_oil": ("oilseeds", "oil, sunflowerseed", "زيت عباد الشمس"),
    "cottonseed": ("oilseeds", "oilseed, cottonseed", "بذرة القطن"),
    "sugar": ("sugar", "sugar, centrifugal", "السكر"),
    "coffee": ("coffee", "coffee, green", "البن"),
    "cotton": ("cotton", "cotton", "القطن"),
    "milk": ("dairy", "dairy, milk, fluid", "الحليب السائل"),
    "milk_powder": ("dairy", "dairy, dry whole milk powder", "الحليب المجفف"),
    "cheese": ("dairy", "dairy, cheese", "الأجبان"),
    "butter": ("dairy", "dairy, butter", "الزبدة"),
}

KEYWORDS: Dict[str, str] = {
    "لحم بقر": "beef", "لحوم": "beef", "لحم": "beef", "أبقار": "beef", "ابقار": "beef", "عجول": "beef", "مسلخ": "beef",
    "beef": "beef", "cattle": "beef", "meat": "beef",
    "دجاج": "chicken", "دواجن": "chicken", "poultry": "chicken", "chicken": "chicken",
    "قمح": "wheat", "طحين": "wheat", "دقيق": "wheat", "مخبز": "wheat", "wheat": "wheat", "flour": "wheat",
    "ذرة شامية": "corn", "أعلاف": "corn", "اعلاف": "corn", "maize": "corn", "corn": "corn", "feed": "corn",
    "أرز": "rice", "ارز": "rice", "rice": "rice", "شعير": "barley", "barley": "barley",
    "ذرة رفيعة": "sorghum", "sorghum": "sorghum", "دخن": "millet", "millet": "millet",
    "صويا": "soybean", "soy": "soybean", "زيت النخيل": "palm_oil", "palm oil": "palm_oil",
    "فول سوداني": "peanut", "groundnut": "peanut", "peanut": "peanut", "عباد الشمس": "sunflower_oil", "sunflower": "sunflower_oil",
    "زيت": "soybean_oil", "زيوت": "palm_oil", "سكر": "sugar", "sugar": "sugar", "قهوة": "coffee", "coffee": "coffee",
    "قطن": "cotton", "cotton": "cotton", "حليب": "milk", "ألبان": "milk", "البان": "milk", "dairy": "milk", "milk": "milk",
    "أجبان": "cheese", "جبن": "cheese", "cheese": "cheese", "زبدة": "butter", "butter": "butter",
}

# ISO3 ← Country_Name في PSD (ألمانيا ضمن الاتحاد الأوروبي)
NAMES: Dict[str, str] = {**COUNTRY_EN, "DEU": "European Union"}

ATTRS = [("production", "الإنتاج"), ("imports", "الواردات"), ("exports", "الصادرات"),
         ("domestic consumption", "الاستهلاك المحلي"), ("total use", "الاستهلاك المحلي")]

_locks: Dict[str, threading.Lock] = {}
_glock = threading.Lock()


def enabled() -> bool:
    return os.getenv("USDA_PSD", "1") != "0" and os.getenv("CASTLIX_OFFLINE") != "1"


def select(text: str, limit: int = 2) -> List[str]:
    low = (text or "").lower()
    out: List[str] = []
    for kw, key in sorted(KEYWORDS.items(), key=lambda kv: -len(kv[0])):
        hit = re.search(rf"(?<![a-z]){re.escape(kw)}", low) if kw.isascii() else kw in low
        if hit and key not in out:
            out.append(key)
    return out[:limit]


def _url(group: str) -> str:
    base = os.getenv("PSD_BASE_URL", "https://apps.fas.usda.gov/psdonline/downloads/")
    return f"{base.rstrip('/')}/psd_{group}_csv.zip"


def _file(group: str) -> Optional[str]:
    from utils.data_cache import _path as cache_path
    folder = os.path.join(os.path.dirname(cache_path()) or ".", "usda_psd")
    path = os.path.join(folder, f"{group}.zip")
    with _glock:
        lock = _locks.setdefault(group, threading.Lock())
    with lock:
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < MAX_AGE:
            return path
        tmp = path + ".part"
        try:
            os.makedirs(folder, exist_ok=True)
            with requests.get(_url(group), stream=True, timeout=(20, 120)) as r:
                r.raise_for_status()
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_content(1 << 20):
                        fh.write(chunk)
            zipfile.ZipFile(tmp).testzip()
            os.replace(tmp, path)
            return path
        except (requests.RequestException, OSError, zipfile.BadZipFile) as exc:
            logger.warning("USDA PSD: تعذر تنزيل %s: %s", group, exc)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return path if os.path.exists(path) else None


def scan(path: str, country: str, prefixes: List[str], since: int) -> List[Dict[str, Any]]:
    """صفوف الدولة والسلع المطلوبة من سنة `since` فصاعداً (قراءة متدفقة)."""
    out: List[Dict[str, Any]] = []
    with zipfile.ZipFile(path) as zf:
        name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        with zf.open(name) as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline="")
            reader = csv.DictReader(text)
            cols = {c.lower(): c for c in reader.fieldnames or []}
            c_country, c_comm = cols.get("country_name"), cols.get("commodity_description")
            c_year, c_attr = cols.get("market_year"), cols.get("attribute_description")
            c_unit, c_val = cols.get("unit_description"), cols.get("value")
            if not all((c_country, c_comm, c_year, c_attr, c_val)):
                raise KeyError("أعمدة PSD غير المتوقعة")
            for row in reader:
                if (row.get(c_country) or "").strip() != country:
                    continue
                comm = (row.get(c_comm) or "").strip().lower()
                if not any(comm.startswith(p) for p in prefixes):
                    continue
                try:
                    year, val = int(row[c_year]), float(row[c_val])
                except (TypeError, ValueError):
                    continue
                if year < since:
                    continue
                out.append({"commodity": comm, "year": year, "attr": (row.get(c_attr) or "").strip().lower(),
                            "unit": (row.get(c_unit) or "").strip() if c_unit else "", "value": val})
    return out


def supply(iso3: Optional[str], keys: List[str]) -> Dict[str, Dict[str, Any]]:
    """لكل سلعة: {السمة: {السنة: القيمة}} والوحدة. مخزن 14 يوماً."""
    country = NAMES.get(iso3 or "")
    if not country or not keys or not enabled():
        return {}
    since = _dt.date.today().year - 4

    def fetch() -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        groups: Dict[str, List[str]] = {}
        for k in keys:
            if k in COMMODITIES:
                groups.setdefault(COMMODITIES[k][0], []).append(k)
        for group, ks in groups.items():
            path = _file(group) or _file("alldata")
            if not path:
                continue
            try:
                rows = scan(path, country, [COMMODITIES[k][1] for k in ks], since)
            except (OSError, zipfile.BadZipFile, KeyError, StopIteration, csv.Error) as exc:
                logger.warning("USDA PSD: تعذر قراءة %s: %s", group, exc)
                continue
            for k in ks:
                prefix = COMMODITIES[k][1]
                mine = [r for r in rows if r["commodity"].startswith(prefix)]
                if not mine:
                    continue
                series: Dict[str, Dict[str, float]] = {}
                for r in mine:
                    for needle, ar in ATTRS:
                        if r["attr"] == needle or r["attr"].startswith(needle):
                            series.setdefault(ar, {})[str(r["year"])] = r["value"]
                if series:
                    out[k] = {"unit": mine[0]["unit"], "series": series}
        return out

    return data_cache.cached("usda_psd", [iso3, sorted(keys), since], 14 * data_cache.DAY, fetch) or {}


def psd_findings(iso3: Optional[str], name_ar: str, keys: List[str]) -> List[Dict[str, Any]]:
    """مقتطف رسمي لكل سلعة: الإنتاج والاستهلاك والواردات والصادرات لآخر السنوات مع تقدير السنة الجارية/القادمة."""
    got = supply(iso3, keys)
    this_year = _dt.date.today().year
    out: List[Dict[str, Any]] = []
    for k in keys:
        d = got.get(k)
        if not d:
            continue
        unit = d["unit"] or "(1000 MT)"
        parts = []
        latest = 0
        seen = set()
        for _, ar in ATTRS:
            s = d["series"].get(ar)
            if not s or ar in seen:
                continue
            seen.add(ar)
            ys = sorted(s)
            latest = max(latest, int(ys[-1]))
            parts.append(f"{ar} " + "، ".join(
                f"{y}{' (تقدير USDA)' if int(y) >= this_year else ''}: {s[y]:,.0f}" for y in ys))
        if not parts:
            continue
        hist = [int(y) for s in d["series"].values() for y in s if int(y) < this_year]
        out.append({
            "url": PAGE, "official": True, "topic": "usda_psd", "year": max(hist) if hist else latest,
            "title": f"USDA FAS PSD — {COMMODITIES[k][2]} في {name_ar or iso3}",
            "content": (f"بيانات وزارة الزراعة الأمريكية (USDA FAS PSD) عن {COMMODITIES[k][2]} في {name_ar or iso3}، "
                        f"بوحدة {unit} حسب السنة التسويقية: " + "؛ ".join(parts) + "."),
        })
    return out
