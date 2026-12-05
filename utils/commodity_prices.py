"""
commodity_prices.py — أسعار السلع الدولية الشهرية من البنك الدولي (Pink Sheet)، مفتوحة بلا مفتاح.

الملف الرسمي «CMO-Historical-Data-Monthly.xlsx» يُنشر أول كل شهر. رابطه يتغير مع كل سنة، فنبحث عنه بالترتيب:
  1. المتغير PINKSHEET_URL إن ضُبط.
  2. رابط الملف في صفحة أسواق السلع بالبنك الدولي.
  3. آخر رابط معروف (KNOWN_URLS).
يُحفظ الملف بجوار ملف التخزين المؤقت ويُحدَّث كل 7 أيام، ثم تُقرأ منه أعمدة السلع المطلوبة فقط.
لتعطيله: PINKSHEET=0.

المخرج: مقتطف رسمي بآخر سعر ومتوسط 12 شهراً والتغير خلال 5 سنوات لكل سلعة، ليُبنى سعر البيع على سعر عالمي موثّق.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from utils import data_cache

logger = logging.getLogger("CastlixPinkSheet")

PAGE = "https://www.worldbank.org/en/research/commodity-markets"
KNOWN_URLS = [
    "https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/CMO-Historical-Data-Monthly.xlsx",
    "https://thedocs.worldbank.org/en/doc/18675f1d1639c7a34d463f59263ba0a2-0050012025/related/CMO-Historical-Data-Monthly.xlsx",
]
MAX_AGE = 7 * 86400
_HREF = re.compile(r'https?://[^"\'\s>]+CMO-Historical-Data-Monthly\.xlsx', re.I)
_MONTH = re.compile(r"^(\d{4})M(\d{2})$")

# الرمز ← (بداية اسم العمود في الملف بأحرف صغيرة، الاسم العربي)
COMMODITIES: Dict[str, tuple] = {
    "crude_oil": ("crude oil, brent", "النفط الخام برنت"),
    "natural_gas_europe": ("natural gas, europe", "الغاز الطبيعي (أوروبا)"),
    "natural_gas_us": ("natural gas, us", "الغاز الطبيعي (الولايات المتحدة)"),
    "lng_japan": ("liquefied natural gas, japan", "الغاز المسال (اليابان)"),
    "wheat": ("wheat, us hrw", "القمح (HRW الأمريكي)"),
    "maize": ("maize", "الذرة الشامية"),
    "rice": ("rice, thai 5%", "الأرز (تايلندي 5%)"),
    "sorghum": ("sorghum", "الذرة الرفيعة"),
    "barley": ("barley", "الشعير"),
    "soybeans": ("soybeans", "فول الصويا"),
    "soybean_oil": ("soybean oil", "زيت الصويا"),
    "soybean_meal": ("soybean meal", "كسب الصويا"),
    "palm_oil": ("palm oil", "زيت النخيل"),
    "sunflower_oil": ("sunflower oil", "زيت عباد الشمس"),
    "groundnut_oil": ("groundnut oil", "زيت الفول السوداني"),
    "groundnuts": ("groundnuts", "الفول السوداني"),
    "sugar": ("sugar, world", "السكر (السعر العالمي)"),
    "coffee": ("coffee, arabica", "البن العربي"),
    "tea": ("tea, avg", "الشاي"),
    "cocoa": ("cocoa", "الكاكاو"),
    "beef": ("beef", "لحم البقر"),
    "chicken": ("chicken", "الدجاج"),
    "lamb": ("lamb", "لحم الضأن"),
    "shrimp": ("shrimps", "الروبيان"),
    "fish_meal": ("fish meal", "مسحوق السمك"),
    "orange": ("orange", "البرتقال"),
    "banana": ("banana, us", "الموز"),
    "cotton": ("cotton", "القطن"),
    "logs": ("logs, west africa", "الأخشاب (غرب أفريقيا)"),
    "urea": ("urea", "اليوريا"),
    "dap": ("dap", "سماد DAP"),
    "phosphate_rock": ("phosphate rock", "صخر الفوسفات"),
    "potash": ("potassium chloride", "البوتاس"),
    "aluminum": ("aluminum", "الألمنيوم"),
    "iron_ore": ("iron ore", "خام الحديد"),
    "copper": ("copper", "النحاس"),
    "zinc": ("zinc", "الزنك"),
    "lead": ("lead", "الرصاص"),
    "nickel": ("nickel", "النيكل"),
    "tin": ("tin", "القصدير"),
    "gold": ("gold", "الذهب"),
    "silver": ("silver", "الفضة"),
}

# كلمات في وصف المشروع ← السلعة (تُقدَّم على قائمة القطاع)
KEYWORDS: Dict[str, str] = {
    "لحم بقر": "beef", "أبقار": "beef", "ابقار": "beef", "عجول": "beef", "beef": "beef", "cattle": "beef",
    "ضأن": "lamb", "أغنام": "lamb", "اغنام": "lamb", "خراف": "lamb", "lamb": "lamb", "mutton": "lamb", "sheep": "lamb",
    "دجاج": "chicken", "دواجن": "chicken", "poultry": "chicken", "chicken": "chicken",
    "روبيان": "shrimp", "جمبري": "shrimp", "shrimp": "shrimp", "أسماك": "fish_meal", "اسماك": "fish_meal",
    "قمح": "wheat", "طحين": "wheat", "دقيق": "wheat", "مخبز": "wheat", "wheat": "wheat", "flour": "wheat",
    "ذرة": "maize", "أعلاف": "maize", "اعلاف": "maize", "maize": "maize", "corn": "maize", "feed": "maize",
    "أرز": "rice", "ارز": "rice", "rice": "rice", "شعير": "barley", "barley": "barley",
    "صويا": "soybean_oil", "soy": "soybean_oil", "زيت النخيل": "palm_oil", "palm": "palm_oil",
    "عباد الشمس": "sunflower_oil", "sunflower": "sunflower_oil", "فول سوداني": "groundnut_oil", "groundnut": "groundnut_oil",
    "سمسم": "groundnut_oil", "sesame": "groundnut_oil", "زيوت": "palm_oil", "زيت": "soybean_oil",
    "سكر": "sugar", "sugar": "sugar", "قهوة": "coffee", "coffee": "coffee", "شاي": "tea", "tea": "tea",
    "كاكاو": "cocoa", "شوكولا": "cocoa", "cocoa": "cocoa", "قطن": "cotton", "نسيج": "cotton", "cotton": "cotton",
    "textile": "cotton", "أخشاب": "logs", "خشب": "logs", "أثاث": "logs", "wood": "logs", "furniture": "logs",
    "يوريا": "urea", "urea": "urea", "أسمدة": "urea", "اسمدة": "urea", "fertilizer": "urea",
    "فوسفات": "phosphate_rock", "phosphate": "phosphate_rock", "بوتاس": "potash", "potash": "potash",
    "ألمنيوم": "aluminum", "المنيوم": "aluminum", "aluminum": "aluminum", "aluminium": "aluminum",
    "حديد": "iron_ore", "صلب": "iron_ore", "steel": "iron_ore", "iron": "iron_ore",
    "نحاس": "copper", "copper": "copper", "كابلات": "copper", "cable": "copper", "زنك": "zinc", "zinc": "zinc",
    "ذهب": "gold", "gold": "gold", "فضة": "silver", "silver": "silver",
    "نفط": "crude_oil", "بترول": "crude_oil", "وقود": "crude_oil", "ديزل": "crude_oil", "oil refin": "crude_oil",
    "crude": "crude_oil", "غاز": "natural_gas_europe", "lng": "lng_japan", "natural gas": "natural_gas_europe",
    "ميثانول": "natural_gas_europe", "أمونيا": "natural_gas_europe", "امونيا": "natural_gas_europe",
}

MAX_ITEMS = 6
_lock = threading.Lock()


def enabled() -> bool:
    return os.getenv("PINKSHEET", "1") != "0" and os.getenv("CASTLIX_OFFLINE") != "1"


def select(text: str, sector_defaults: Optional[List[str]] = None, limit: int = MAX_ITEMS) -> List[str]:
    """السلع المناسبة للمشروع: ما يذكره الوصف أولاً، ثم سلع القطاع الافتراضية."""
    low = (text or "").lower()
    out: List[str] = []
    for kw, key in sorted(KEYWORDS.items(), key=lambda kv: -len(kv[0])):
        hit = re.search(rf"(?<![a-z]){re.escape(kw)}", low) if kw.isascii() else kw in low
        if hit and key not in out:
            out.append(key)
    for key in sector_defaults or []:
        if key in COMMODITIES and key not in out:
            out.append(key)
    return out[:limit]


def _discover() -> List[str]:
    urls = [u for u in [os.getenv("PINKSHEET_URL")] if u]
    try:
        r = requests.get(PAGE, timeout=20, headers={"User-Agent": "Mozilla/5.0 (compatible; data-fetch)"})
        if r.ok:
            urls += [u for u in _HREF.findall(r.text) if u not in urls]
    except requests.RequestException as exc:
        logger.info("Pink Sheet: تعذر قراءة صفحة أسواق السلع: %s", exc)
    return urls + [u for u in KNOWN_URLS if u not in urls]


def _file() -> Optional[str]:
    from utils.data_cache import _path as cache_path
    folder = os.path.join(os.path.dirname(cache_path()) or ".", "pinksheet")
    path = os.path.join(folder, "CMO-Historical-Data-Monthly.xlsx")
    with _lock:
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < MAX_AGE:
            return path
        os.makedirs(folder, exist_ok=True)
        tmp = path + ".part"
        for url in _discover():
            try:
                with requests.get(url, stream=True, timeout=(20, 120)) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as fh:
                        for chunk in r.iter_content(1 << 20):
                            fh.write(chunk)
                with open(tmp, "rb") as fh:
                    if fh.read(2) != b"PK":   # xlsx ملف مضغوط؛ غير ذلك صفحة خطأ
                        raise ValueError("ليس ملف xlsx")
                os.replace(tmp, path)
                logger.info("Pink Sheet: نُزّل الملف من %s", url)
                return path
            except (requests.RequestException, OSError, ValueError) as exc:
                logger.info("Pink Sheet: تعذر التنزيل من %s: %s", url, exc)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return path if os.path.exists(path) else None


def _norm(s: Any) -> str:
    return re.sub(r"[\s*]+", " ", str(s or "")).strip().lower()


def parse(path: str, keys: List[str]) -> Dict[str, Dict[str, Any]]:
    """يقرأ ورقة الأسعار الشهرية: لكل سلعة مطلوبة سلسلة {الشهر: السعر} ووحدتها."""
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = next((wb[n] for n in wb.sheetnames if "monthly" in n.lower() and "price" in n.lower()), wb.worksheets[0])
    head: List[List[Any]] = []
    series: Dict[str, Dict[str, Any]] = {}
    cols: Dict[str, int] = {}
    for row in ws.iter_rows(values_only=True):
        first = str(row[0]).strip() if row and row[0] is not None else ""
        m = _MONTH.match(first)
        if not m:
            if not cols:
                head.append(list(row))
            continue
        if not cols:
            names = max(head, key=lambda r: sum(1 for c in r if isinstance(c, str) and not str(c).startswith("(")))
            units = max(head, key=lambda r: sum(1 for c in r if isinstance(c, str) and str(c).startswith("(")))
            norm = [_norm(c) for c in names]
            for k in keys:
                prefix = COMMODITIES[k][0]
                idx = next((i for i, n in enumerate(norm) if n.startswith(prefix)), None)
                if idx is not None:
                    cols[k] = idx
                    series[k] = {"unit": str(units[idx] or "").strip("() ") if idx < len(units) else "", "values": {}}
            if not cols:
                break
        for k, i in cols.items():
            v = row[i] if i < len(row) else None
            if isinstance(v, (int, float)):
                series[k]["values"][first] = float(v)
    wb.close()
    return {k: v for k, v in series.items() if v["values"]}


def _summary(values: Dict[str, float]) -> Dict[str, Any]:
    months = sorted(values)
    last = months[-1]
    last12 = [values[m] for m in months[-12:]]
    y, mo = int(last[:4]), last[5:]
    ago = f"{y - 5}M{mo}"
    out = {"last_month": last, "last": values[last], "avg12": sum(last12) / len(last12), "year": y}
    if ago in values and values[ago]:
        out["chg5"] = values[last] / values[ago] - 1
    return out


def prices(keys: List[str]) -> Dict[str, Dict[str, Any]]:
    """ملخص كل سلعة (مخزن يوماً): آخر سعر، متوسط 12 شهراً، التغير خلال 5 سنوات، الوحدة."""
    if not keys or not enabled():
        return {}

    def fetch() -> Dict[str, Dict[str, Any]]:
        path = _file()
        if not path:
            return {}
        try:
            parsed = parse(path, keys)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Pink Sheet: تعذر قراءة الملف: %s", exc)
            return {}
        return {k: {**_summary(v["values"]), "unit": v["unit"]} for k, v in parsed.items()}

    return data_cache.cached("pinksheet", sorted(keys), data_cache.DAY, fetch) or {}


def _fmt(v: float) -> str:
    return f"{v:,.2f}" if abs(v) < 100 else f"{v:,.0f}"


def price_findings(keys: List[str]) -> List[Dict[str, Any]]:
    """مقتطف رسمي واحد بأسعار السلع المختارة."""
    got = prices(keys)
    if not got:
        return []
    parts = []
    for k in keys:
        p = got.get(k)
        if not p:
            continue
        unit = p.get("unit") or ""
        txt = (f"{COMMODITIES[k][1]}: آخر سعر {_fmt(p['last'])} {unit} ({p['last_month']})، "
               f"متوسط آخر 12 شهراً {_fmt(p['avg12'])} {unit}")
        if p.get("chg5") is not None:
            txt += f"، والتغير خلال 5 سنوات {p['chg5']:+.0%}"
        parts.append(txt)
    if not parts:
        return []
    year = max(int(p.get("year") or 0) for p in got.values())
    return [{
        "url": PAGE, "official": True, "topic": "pinksheet", "year": year or None,
        "title": "البنك الدولي — أسعار السلع الدولية الشهرية (Pink Sheet)",
        "content": "أسعار السلع الدولية الرسمية من البنك الدولي (Pink Sheet، بالدولار الاسمي): " + "؛ ".join(parts) + ".",
    }]
