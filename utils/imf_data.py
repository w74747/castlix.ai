"""
imf_data.py — توقعات صندوق النقد الدولي (World Economic Outlook) عبر واجهة IMF DataMapper المجانية بلا مفتاح.

نأخذ متوسط السنوات الخمس القادمة بدل رقم سنة واحدة، لأن النموذج المالي يمتد لسنوات قادمة:
  * PCPIPCH: التضخم (متوسط أسعار المستهلك، % تغير سنوي).
  * NGDP_RPCH: نمو الناتج المحلي الحقيقي (%).
"""
from __future__ import annotations

import datetime as _dt
import logging
import os
from typing import Any, Dict, List, Optional

import requests

from utils import data_cache

logger = logging.getLogger("CastlixIMF")

API = "https://www.imf.org/external/datamapper/api/v1/{ind}/{iso3}"
PAGE = "https://www.imf.org/external/datamapper/{ind}@WEO/{iso3}"
LABELS = {"PCPIPCH": "التضخم (أسعار المستهلك، %)", "NGDP_RPCH": "نمو الناتج المحلي الحقيقي (%)"}


def _series(ind: str, iso3: str) -> Dict[str, float]:
    if os.getenv("CASTLIX_OFFLINE") == "1":
        return {}

    def fetch() -> Dict[str, float]:
        try:
            r = requests.get(API.format(ind=ind, iso3=iso3), timeout=15)
            r.raise_for_status()
            vals = ((r.json().get("values") or {}).get(ind) or {}).get(iso3) or {}
            return {str(y): float(v) for y, v in vals.items() if v is not None}
        except (requests.RequestException, ValueError, AttributeError) as exc:
            logger.warning("IMF: تعذر جلب %s لـ %s: %s", ind, iso3, exc)
            return {}

    # توقعات WEO تتحدث مرتين سنوياً (أبريل وأكتوبر): أسبوع كافٍ
    return data_cache.cached("imf", [ind, iso3], 7 * data_cache.DAY, fetch) or {}


def forecast(ind: str, iso3: str, years: int = 5, this_year: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """متوسط توقعات السنوات القادمة (من السنة الحالية) مع مصدرها. None إن لم تتوفر."""
    vals = _series(ind, iso3)
    start = this_year or _dt.date.today().year
    window = [(y, vals[str(y)]) for y in range(start, start + years) if str(y) in vals]
    if not window:
        return None
    avg = sum(v for _, v in window) / len(window)
    span = f"{window[0][0]}–{window[-1][0]}" if len(window) > 1 else str(window[0][0])
    return {
        "value": avg / 100.0,
        "years": span,
        "series": window,
        "label": LABELS.get(ind, ind),
        "url": PAGE.format(ind=ind, iso3=iso3),
    }


def imf_findings(iso3: Optional[str], name_ar: str = "") -> List[Dict[str, Any]]:
    """مقتطف رسمي بتوقعات التضخم والنمو للسنوات الخمس القادمة، ليستشهد به الوكلاء."""
    if not iso3:
        return []
    parts, url = [], None
    for ind in ("PCPIPCH", "NGDP_RPCH"):
        f = forecast(ind, iso3)
        if not f:
            continue
        url = url or f["url"]
        yearly = "، ".join(f"{y}: {v:.1f}%" for y, v in f["series"])
        parts.append(f"{f['label']}: متوسط {f['value']:.1%} للفترة {f['years']} ({yearly}).")
    if not parts:
        return []
    return [{
        "url": url, "official": True, "topic": "imf",
        "title": f"صندوق النقد الدولي — توقعات آفاق الاقتصاد العالمي لـ {name_ar or iso3}",
        "content": "توقعات صندوق النقد الدولي (WEO) للسنوات القادمة. " + " ".join(parts),
    }]
