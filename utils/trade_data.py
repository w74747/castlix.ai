"""
trade_data.py — بيانات التجارة الرسمية من UN Comtrade (نقطة المعاينة العامة، بلا مفتاح).

لكل رمز HS (6 أرقام) نجمع:
  1. صادرات دولة المشروع: كما تعلنها الدولة، وإلا «بيانات المرآة» أي واردات العالم منها
     (مهم لدول لا تنشر إحصاءاتها بانتظام مثل تشاد).
  2. أكبر المستوردين عالمياً مع متوسط سعر الاستيراد للطن (القيمة ÷ الوزن الصافي).

تعود النتائج كمقتطفات بحث رسمية (official=True) يستشهد بها الكتّاب ووكيل الفرضيات برقمها.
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

logger = logging.getLogger("CastlixTradeData")

API = "https://comtradeapi.un.org/public/v1/preview/C/A/HS"
PAGE = "https://comtradeplus.un.org/TradeFlow?Frequency=A&Flows={flow}&CommodityCodes={hs}&Partners={partner}&Reporters={reporter}&period={year}"

# ISO3 ← رمز الدولة الرقمي في Comtrade (M49، مع استثناءات Comtrade مثل الهند 699 والولايات المتحدة 842)
M49: Dict[str, int] = {
    "TCD": 148, "OMN": 512, "SAU": 682, "ARE": 784, "QAT": 634, "KWT": 414, "BHR": 48, "EGY": 818,
    "JOR": 400, "MAR": 504, "TUN": 788, "DZA": 12, "IRQ": 368, "YEM": 887, "SDN": 729, "LBY": 434,
    "LBN": 422, "TUR": 792, "PAK": 586, "IND": 699, "NGA": 566, "ETH": 231, "KEN": 404, "TZA": 834,
    "NER": 562, "MLI": 466, "BFA": 854, "CMR": 120, "SEN": 686, "SOM": 706, "MRT": 478, "DJI": 262,
    "CHN": 156, "USA": 842, "GBR": 826, "DEU": 276,
}

# رموز Comtrade التي تخالف الرقم الدولي ISO 3166 (بقية الدول رمزها هو الرقم الدولي نفسه)
_COMTRADE_EXCEPTIONS = {"IND": 699, "USA": 842, "FRA": 251, "CHE": 757, "NOR": 579, "TWN": 490}


def comtrade_code(iso3: Optional[str]) -> Optional[int]:
    """رمز الدولة في Comtrade لأي دولة: الجدول أعلاه، وإلا الرقم الدولي من pycountry."""
    if not iso3:
        return None
    if iso3 in M49 or iso3 in _COMTRADE_EXCEPTIONS:
        return M49.get(iso3) or _COMTRADE_EXCEPTIONS[iso3]
    try:
        import pycountry
        c = pycountry.countries.get(alpha_3=iso3)
        return int(c.numeric) if c else None
    except (ImportError, ValueError):
        return None


_HS = re.compile(r"^(\d{4}|\d{6})$")


def normalize_hs(codes: Any) -> List[str]:
    """ينقّي رموز HS من مخرجات النموذج اللغوي: يقبل الأرقام والنصوص مثل «0201.30» أو «020130 لحم بقر»،
    ويعيد الصفر البادئ الذي يضيع حين يُكتب الرمز رقماً (20130 ← 020130)."""
    out: List[str] = []
    for h in codes or []:
        m = re.search(r"\d[\d.\s]{2,8}\d", str(h))
        if not m:
            continue
        d = re.sub(r"\D", "", m.group(0))
        if len(d) in (3, 5):
            d = "0" + d
        if len(d) > 6:
            d = d[:6]
        if _HS.match(d) and d not in out:
            out.append(d)
    return out


# نقطة المعاينة العامة تحدّ الطلبات المتتالية (429 Too Many Requests): نباعد الطلبات ونعيد المحاولة بتأخير متزايد
MIN_INTERVAL = float(os.getenv("COMTRADE_MIN_INTERVAL", "1.5"))
RETRY_WAITS = (3.0, 8.0, 15.0)
_lock = threading.Lock()
_last_call = [0.0]


def _throttle() -> None:
    with _lock:
        wait = _last_call[0] + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.monotonic()


def _get(params: Dict[str, Any]) -> List[Dict[str, Any]]:
    if os.getenv("CASTLIX_OFFLINE") == "1":
        return []

    def fetch() -> List[Dict[str, Any]]:
        for attempt in range(len(RETRY_WAITS) + 1):
            _throttle()
            try:
                r = requests.get(API, params={**params, "includeDesc": "true"}, timeout=20)
                if r.status_code == 429 and attempt < len(RETRY_WAITS):
                    wait = RETRY_WAITS[attempt]
                    try:
                        wait = max(wait, float(r.headers.get("Retry-After") or 0))
                    except ValueError:
                        pass
                    logger.info("Comtrade: 429، إعادة المحاولة بعد %.0f ثانية", wait)
                    time.sleep(wait)
                    continue
                r.raise_for_status()
                data = r.json()
                return (data.get("data") or []) if isinstance(data, dict) else []
            except (requests.RequestException, ValueError) as exc:
                logger.warning("Comtrade: تعذر الجلب %s: %s", params, exc)
                return []
        return []

    # بيانات التجارة السنوية لا تتغير يومياً: تُخزن 14 يوماً
    return data_cache.cached("comtrade", params, 14 * data_cache.DAY, fetch) or []


def _latest(params: Dict[str, Any], years: int = 3) -> tuple[List[Dict[str, Any]], Optional[int]]:
    """يجرب أحدث السنوات تنازلياً ويعيد أول سنة فيها بيانات."""
    this_year = _dt.date.today().year
    for y in range(this_year - 1, this_year - 1 - years, -1):
        rows = _get({**params, "period": y})
        if rows:
            return rows, y
    return [], None


def _val(row: Dict[str, Any], key: str) -> float:
    try:
        return float(row.get(key) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _per_ton(value: float, kg: float) -> Optional[float]:
    return value / kg * 1000.0 if kg > 0 else None


def _fmt_usd(v: float) -> str:
    return f"{v / 1e6:,.1f} مليون دولار" if v >= 1e6 else f"{v:,.0f} دولار"


def exports_of(iso3: str, hs: str, name_ar: str) -> Optional[Dict[str, Any]]:
    """صادرات الدولة من رمز HS: المُعلنة، وإلا بيانات المرآة."""
    code = M49.get(iso3)
    if not code:
        return None
    rows, year = _latest({"reporterCode": code, "cmdCode": hs, "flowCode": "X"})
    world = [r for r in rows if int(_val(r, "partnerCode")) == 0]
    if world:
        v, kg = _val(world[0], "primaryValue"), _val(world[0], "netWgt")
        partners = sorted((r for r in rows if int(_val(r, "partnerCode")) != 0),
                          key=lambda r: _val(r, "primaryValue"), reverse=True)[:5]
        dest = "، ".join(f"{p.get('partnerDesc') or p.get('partnerCode')} ({_val(p, 'primaryValue') / v:.0%})"
                         for p in partners if v) or "غير متاح"
        content = (f"صادرات {name_ar} من البند HS {hs} في {year} كما تعلنها الدولة: {_fmt_usd(v)}"
                   + (f"، بوزن {kg / 1000:,.0f} طن، أي {_per_ton(v, kg):,.0f} دولار للطن" if kg else "")
                   + f". أهم الوجهات: {dest}.")
        return {"url": PAGE.format(flow="X", hs=hs, partner=0, reporter=code, year=year),
                "title": f"UN Comtrade — صادرات {name_ar} HS {hs} ({year})", "content": content, "official": True,
                "year": year}

    # بيانات المرآة: واردات كل الدول من دولة المشروع
    rows, year = _latest({"partnerCode": code, "cmdCode": hs, "flowCode": "M"})
    rows = [r for r in rows if int(_val(r, "reporterCode")) != 0]
    if not rows:
        return None
    v = sum(_val(r, "primaryValue") for r in rows)
    kg = sum(_val(r, "netWgt") for r in rows)
    top = sorted(rows, key=lambda r: _val(r, "primaryValue"), reverse=True)[:5]
    dest = "، ".join(f"{t.get('reporterDesc') or t.get('reporterCode')} ({_val(t, 'primaryValue') / v:.0%})"
                     for t in top if v)
    content = (f"{name_ar} لا تنشر بيانات صادراتها من البند HS {hs} بانتظام، فحُسبت من بيانات المرآة "
               f"(واردات الدول منها) لعام {year}: {_fmt_usd(v)}"
               + (f"، بوزن {kg / 1000:,.0f} طن، أي {_per_ton(v, kg):,.0f} دولار للطن تقريباً (سعر CIF عند الوصول)" if kg else "")
               + f". أهم المشترين: {dest}.")
    return {"url": PAGE.format(flow="M", hs=hs, partner=code, reporter="all", year=year),
            "title": f"UN Comtrade — واردات العالم من {name_ar} HS {hs} ({year}، بيانات مرآة)",
            "content": content, "official": True, "year": year}


def top_importers(hs: str, n: int = 8) -> Optional[Dict[str, Any]]:
    """أكبر المستوردين عالمياً مع متوسط سعر الاستيراد للطن."""
    rows, year = _latest({"partnerCode": 0, "cmdCode": hs, "flowCode": "M"})
    rows = [r for r in rows if int(_val(r, "reporterCode")) != 0 and _val(r, "primaryValue") > 0]
    if not rows:
        return None
    total = sum(_val(r, "primaryValue") for r in rows)
    top = sorted(rows, key=lambda r: _val(r, "primaryValue"), reverse=True)[:n]
    parts = []
    for r in top:
        v, kg = _val(r, "primaryValue"), _val(r, "netWgt")
        pt = _per_ton(v, kg)
        parts.append(f"{r.get('reporterDesc') or r.get('reporterCode')}: {_fmt_usd(v)} ({v / total:.0%})"
                     + (f"، {pt:,.0f} دولار/طن" if pt else ""))
    tot_kg = sum(_val(r, "netWgt") for r in rows)
    avg = _per_ton(total, tot_kg)
    content = (f"إجمالي واردات الدول المُبلِّغة من البند HS {hs} في {year}: {_fmt_usd(total)}"
               + (f"، بمتوسط {avg:,.0f} دولار للطن" if avg else "")
               + ". أكبر المستوردين: " + "؛ ".join(parts) + ".")
    return {"url": PAGE.format(flow="M", hs=hs, partner=0, reporter="all", year=year),
            "title": f"UN Comtrade — أكبر مستوردي HS {hs} ({year})", "content": content, "official": True, "year": year,
            # لرسوم WITS الجمركية: (رمز Comtrade، الاسم) لأكبر 5 مستوردين
            "importers": [(int(_val(r, "reporterCode")), r.get("reporterDesc") or str(r.get("reporterCode")))
                          for r in top[:5]]}


def trade_findings(hs_codes: List[str], iso3: Optional[str], name_ar: str = "") -> List[Dict[str, Any]]:
    """مقتطفات رسمية لكل رمز HS صالح (حتى 3 رموز)."""
    out: List[Dict[str, Any]] = []
    for hs in normalize_hs(hs_codes)[:3]:
        if iso3:
            ex = exports_of(iso3, hs, name_ar or iso3)
            if ex:
                out.append(ex)
        imp = top_importers(hs)
        if imp:
            out.append(imp)
    return out
