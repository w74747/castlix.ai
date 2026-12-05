"""
tariff_data.py — الرسوم الجمركية على المنتج في أسواق التصدير والسوق المحلية من WITS/TRAINS (البنك الدولي، مجاني بلا مفتاح).

لكل سوق نأخذ متوسط معدل الرسوم البسيط على البند (HS من 6 أرقام) المبلغ عنه تجاه العالم (معدل الدولة الأولى بالرعاية MFN)،
لأحدث سنة متاحة. الاتفاقيات التفضيلية قد تخفض الرسوم فعلياً، ويُذكر ذلك في النص.
"""
from __future__ import annotations

import datetime as _dt
import logging
import os
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

import requests

from utils import data_cache

logger = logging.getLogger("CastlixTariffs")

API = ("https://wits.worldbank.org/API/V1/SDMX/V21/datasource/TRN/reporter/{rep}/partner/000/"
       "product/{hs}/year/{year}/datatype/reported")
PAGE = "https://wits.worldbank.org/tariff/trains/en/country/{iso3}/partner/WLD/product/{hs}"

# رموز Comtrade الخاصة ← الرمز الرقمي ISO الذي يستخدمه WITS
_COMTRADE_TO_ISO = {842: 840, 699: 356, 251: 250, 579: 578, 757: 756, 490: 158}
# أعضاء الاتحاد الأوروبي يبلغون جدولاً جمركياً موحداً تحت رمز الاتحاد (918)
_EU = {40, 56, 100, 191, 196, 203, 208, 233, 246, 250, 251, 276, 300, 348, 372, 380, 428, 440, 442, 470,
       528, 616, 620, 642, 703, 705, 724, 752}
EU_CODE = 918
_ISO3_BY_CODE = {918: "EUN", 840: "USA", 356: "IND", 156: "CHN", 392: "JPN", 410: "KOR", 682: "SAU",
                 784: "ARE", 512: "OMN", 792: "TUR", 818: "EGY", 148: "TCD", 566: "NGA", 158: "TWN",
                 826: "GBR", 643: "RUS", 360: "IDN", 458: "MYS", 764: "THA", 704: "VNM", 124: "CAN",
                 36: "AUS", 376: "ISR", 400: "JOR", 422: "LBN", 368: "IRQ", 414: "KWT", 634: "QAT"}


def wits_reporter(comtrade_code: int) -> int:
    code = _COMTRADE_TO_ISO.get(comtrade_code, comtrade_code)
    return EU_CODE if code in _EU else code


def _parse(xml_text: str) -> Optional[float]:
    """يستخرج متوسط المعدل من رد SDMX-ML (بصيغتيه: الخاصة بالبنية والعامة)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag == "Obs" and el.get("OBS_VALUE") not in (None, ""):
            return float(el.get("OBS_VALUE"))
        if tag == "ObsValue" and el.get("value") not in (None, ""):
            return float(el.get("value"))
    return None


def mfn_tariff(reporter: int, hs: str, years: int = 4) -> Optional[Tuple[float, int]]:
    """(المعدل %، السنة) لأحدث سنة متاحة، أو None."""
    if os.getenv("CASTLIX_OFFLINE") == "1" or not re.fullmatch(r"\d{6}", hs or ""):
        return None

    def fetch() -> Optional[List[float]]:
        this_year = _dt.date.today().year
        for y in range(this_year - 1, this_year - 1 - years, -1):
            try:
                r = requests.get(API.format(rep=f"{reporter:03d}", hs=hs, year=y), timeout=20)
                if r.status_code == 404:
                    continue
                r.raise_for_status()
                v = _parse(r.text)
                if v is not None:
                    return [v, y]
            except (requests.RequestException, ValueError) as exc:
                logger.warning("WITS: تعذر جلب %s/%s/%s: %s", reporter, hs, y, exc)
                return None
        return None

    got = data_cache.cached("wits", [reporter, hs, years], 30 * data_cache.DAY, fetch)
    return (float(got[0]), int(got[1])) if got else None


def tariff_findings(hs_codes: List[str], markets: List[Tuple[int, str]],
                    home: Optional[Tuple[int, str]] = None) -> List[Dict[str, Any]]:
    """مقتطف رسمي لكل بند: الرسوم في أكبر الأسواق المستوردة (رموز Comtrade) وفي السوق المحلية."""
    out: List[Dict[str, Any]] = []
    for hs in [h.strip().replace(".", "") for h in hs_codes if isinstance(h, str)][:2]:
        parts, seen, first_iso = [], set(), None
        targets = list(markets[:5]) + ([home] if home else [])
        for code, name in targets:
            rep = wits_reporter(code)
            if rep in seen:
                continue
            seen.add(rep)
            got = mfn_tariff(rep, hs)
            if not got:
                continue
            rate, year = got
            label = "الاتحاد الأوروبي" if rep == EU_CODE else name
            tag = " (السوق المحلية)" if home and code == home[0] else ""
            parts.append(f"{label}{tag}: {rate:.1f}% ({year})")
            first_iso = first_iso or _ISO3_BY_CODE.get(rep)
        if parts:
            out.append({
                "url": PAGE.format(iso3=first_iso or "USA", hs=hs), "official": True, "topic": "tariffs",
                "title": f"WITS/TRAINS — الرسوم الجمركية على HS {hs}",
                "content": (f"متوسط الرسوم الجمركية البسيط (معدل الدولة الأولى بالرعاية MFN) على البند HS {hs}: "
                            + "؛ ".join(parts) + ". قد تنخفض الرسوم فعلياً بموجب اتفاقيات تجارة تفضيلية."),
            })
    return out
