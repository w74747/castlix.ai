"""
opex_sources.py — مصادر المصروفات الثابتة وهيئات الإحصاء الوطنية.

  1. الأجور: ILOSTAT (منظمة العمل الدولية، مجاني بلا مفتاح): متوسط الأجر الشهري للعاملين حسب المهنة (ISCO-08)
     بالدولار لأحدث سنة متاحة للدولة. المؤشر EAR_4MTH_SEX_OCU_CUR_NB_A.
  2. الكهرباء والمياه والإيجار: بحث موجّه في مواقع جهات تنظيم الكهرباء والمياه لكل دولة (تعرفة القطاع الصناعي
     والتجاري)، ومنصات العقار لإيجار المستودعات والمحال.
  3. بيانات صناعية مرجعية: UNIDO INDSTAT (القيمة المضافة والأجور حسب القطاع الصناعي).
  4. هيئات الإحصاء الوطنية ذات الواجهات المفتوحة (OpenDataSoft): قطر والبحرين والسعودية (KAPSARC)،
     بحث في مجموعات البيانات بكلمات المشروع وجلب أحدث سجلاتها.

كل نتيجة مقتطف بحث رسمي (official=True) مع رابطه وسنته، يستشهد به وكيل الفرضيات برقمه.
"""
from __future__ import annotations

import csv
import io
import logging
import os
from typing import Any, Dict, List, Optional

import requests

from utils import data_cache

logger = logging.getLogger("CastlixOpexSources")

ILO_URL = "https://rplumber.ilo.org/data/indicator/?id={ind}&ref_area={iso3}&format=.csv&type=code"
ILO_PAGE = "https://ilostat.ilo.org/data/"
WAGE_IND = "EAR_4MTH_SEX_OCU_CUR_NB_A"
ISCO_AR = {
    "OCU_ISCO08_TOTAL": "كل المهن", "OCU_ISCO08_1": "المديرون", "OCU_ISCO08_2": "الاختصاصيون",
    "OCU_ISCO08_3": "الفنيون ومساعدو الاختصاصيين", "OCU_ISCO08_4": "الكتبة والإداريون",
    "OCU_ISCO08_5": "عمال الخدمات والمبيعات", "OCU_ISCO08_6": "العمال المهرة في الزراعة",
    "OCU_ISCO08_7": "الحرفيون", "OCU_ISCO08_8": "مشغلو الآلات والتجميع", "OCU_ISCO08_9": "المهن الأولية (عمال)",
}

# جهات تنظيم الكهرباء والمياه ومزوّدوها الرسميون (لتعرفة القطاع الصناعي والتجاري)
UTILITY_DOMAINS: Dict[str, List[str]] = {
    "OMN": ["apsr.om", "nama.om"], "SAU": ["sera.gov.sa", "se.com.sa", "nwc.com.sa"],
    "ARE": ["dewa.gov.ae", "addc.ae", "sewa.gov.ae", "etihadwe.ae"], "QAT": ["km.qa"], "KWT": ["mew.gov.kw"],
    "BHR": ["ewa.bh"], "EGY": ["egyptera.org"], "JOR": ["emrc.gov.jo"], "MAR": ["one.org.ma"],
    "TUN": ["steg.com.tn"], "DZA": ["creg.dz"], "TUR": ["epdk.gov.tr"], "PAK": ["nepra.org.pk"],
    "IND": ["cercind.gov.in"], "NGA": ["nerc.gov.ng"], "KEN": ["epra.go.ke"], "TCD": ["snetchad.td"],
}
# منصات العقار لإيجار المستودعات والمحال
REALESTATE_DOMAINS: Dict[str, List[str]] = {
    "OMN": ["opensooq.com", "dubizzle.com.om", "propertyfinder.om"], "SAU": ["aqar.fm", "bayut.sa", "propertyfinder.sa"],
    "ARE": ["bayut.com", "propertyfinder.ae", "dubizzle.com"], "QAT": ["propertyfinder.qa", "qatarliving.com"],
    "KWT": ["opensooq.com", "propertyfinder.com.kw"], "BHR": ["propertyfinder.bh", "opensooq.com"],
    "EGY": ["propertyfinder.eg", "aqarmap.com.eg"], "JOR": ["opensooq.com"],
}
# بوابات البيانات المفتوحة الوطنية بواجهة OpenDataSoft (Explore API v2.1)
ODS_PORTALS: Dict[str, List[str]] = {
    "QAT": ["https://www.data.gov.qa"],
    "BHR": ["https://www.data.gov.bh"],
    "SAU": ["https://datasource.kapsarc.org"],
}


def _offline() -> bool:
    return os.getenv("CASTLIX_OFFLINE") == "1"


# ---------------------------------------------------------------------------
# الأجور (ILOSTAT)
# ---------------------------------------------------------------------------
def parse_wages(csv_text: str) -> Optional[Dict[str, Any]]:
    """أحدث سنة فيها أجور بالدولار لكل الجنسين: {year, wages: {رمز المهنة: أجر شهري}}. دالة نقية."""
    rows = list(csv.DictReader(io.StringIO(csv_text or "")))
    by_year: Dict[int, Dict[str, float]] = {}
    for r in rows:
        if r.get("sex") != "SEX_T" or r.get("classif2") != "CUR_TYPE_USD":
            continue
        occ = r.get("classif1") or ""
        if occ not in ISCO_AR:
            continue
        try:
            y, v = int(str(r.get("time"))[:4]), float(r.get("obs_value") or "")
        except ValueError:
            continue
        by_year.setdefault(y, {})[occ] = v
    if not by_year:
        return None
    y = max(by_year)
    return {"year": y, "wages": by_year[y]}


def wage_findings(iso3: Optional[str], name_ar: str = "") -> List[Dict[str, Any]]:
    """مقتطف رسمي: متوسط الأجر الشهري حسب المهنة بالدولار من ILOSTAT."""
    if not iso3 or _offline():
        return []

    def fetch() -> Optional[Dict[str, Any]]:
        try:
            r = requests.get(ILO_URL.format(ind=WAGE_IND, iso3=iso3), timeout=40)
            r.raise_for_status()
            return parse_wages(r.text)
        except requests.RequestException as exc:
            logger.warning("ILOSTAT: تعذر جلب الأجور لـ %s: %s", iso3, exc)
            return None

    got = data_cache.cached("ilostat_wages", [iso3], 30 * data_cache.DAY, fetch)
    if not got:
        return []
    parts = [f"{ISCO_AR[k]}: {v:,.0f} دولار شهرياً" for k, v in sorted(got["wages"].items()) if k in ISCO_AR]
    return [{
        "url": ILO_URL.format(ind=WAGE_IND, iso3=iso3).replace("&format=.csv&type=code", ""),
        "title": f"ILOSTAT — متوسط الأجر الشهري حسب المهنة، {name_ar or iso3} {got['year']}",
        "content": (f"منظمة العمل الدولية (ILOSTAT)، متوسط الأجر الشهري للعاملين بالدولار الأمريكي في {name_ar or iso3} "
                    f"لسنة {got['year']}: " + "؛ ".join(parts) + "."),
        "official": True, "topic": "wages", "year": got["year"],
    }]


# ---------------------------------------------------------------------------
# الكهرباء والإيجار وUNIDO: استعلامات موجهة (تُنفذ عبر MarketResearchAgent.sector_search)
# ---------------------------------------------------------------------------
def opex_queries(iso3: Optional[str], country_en: str, product: str, year: int) -> List[Dict[str, Any]]:
    """استعلامات المصروفات الثابتة: تعرفة الكهرباء والمياه الصناعية، وإيجار المستودعات، ومرجع UNIDO للقطاع."""
    out: List[Dict[str, Any]] = []
    util = UTILITY_DOMAINS.get(iso3 or "")
    out.append({"query": f"{country_en} industrial commercial electricity tariff per kWh {year}",
                "domains": (util or []) + ["globalpetrolprices.com"], "label": "تعرفة الكهرباء", "fresh": True})
    if util:
        out.append({"query": f"{country_en} industrial water tariff per cubic meter {year}", "domains": util,
                    "label": "تعرفة المياه", "fresh": True})
    re_dom = REALESTATE_DOMAINS.get(iso3 or "")
    out.append({"query": f"warehouse industrial unit rent per square meter {country_en} {year}",
                "domains": re_dom, "label": "إيجار المستودعات", "fresh": True})
    out.append({"query": f"UNIDO INDSTAT {country_en} {product} manufacturing value added wages per employee",
                "domains": ["unido.org"], "label": "UNIDO INDSTAT"})
    return out


# ---------------------------------------------------------------------------
# هيئات الإحصاء الوطنية (OpenDataSoft)
# ---------------------------------------------------------------------------
def _ods_get(url: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        r = requests.get(url, params=params, timeout=30)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("بوابة البيانات %s: %s", url[:60], exc)
        return None


def render_records(records: List[Dict[str, Any]], limit_chars: int = 1800) -> str:
    """سجلات مجموعة بيانات كنص مختصر قابل للاستشهاد. دالة نقية."""
    lines = []
    for rec in records:
        fields = rec.get("record", {}).get("fields") if "record" in rec else rec
        if not isinstance(fields, dict):
            continue
        lines.append("، ".join(f"{k}: {v}" for k, v in fields.items() if v not in (None, "") and not isinstance(v, (dict, list))))
    return "؛ ".join(lines)[:limit_chars]


def national_stats_findings(iso3: Optional[str], keywords: List[str], name_ar: str = "",
                            max_datasets: int = 2) -> List[Dict[str, Any]]:
    """مجموعات بيانات رسمية من بوابة البيانات الوطنية تطابق كلمات المشروع، مع أحدث سجلاتها."""
    portals = ODS_PORTALS.get(iso3 or "")
    kws = [k.strip() for k in keywords if k and k.strip()][:2]
    if not portals or not kws or _offline():
        return []
    out: List[Dict[str, Any]] = []
    for base in portals:
        def fetch(base=base) -> List[Dict[str, Any]]:
            found: List[Dict[str, Any]] = []
            for kw in kws:
                data = _ods_get(f"{base}/api/explore/v2.1/catalog/datasets",
                                {"where": f'"{kw}"', "limit": max_datasets})
                for ds in (data or {}).get("results") or []:
                    did = ds.get("dataset_id")
                    if not did or any(f["id"] == did for f in found):
                        continue
                    meta = ((ds.get("metas") or {}).get("default") or {})
                    recs = _ods_get(f"{base}/api/explore/v2.1/catalog/datasets/{did}/records", {"limit": 20}) or {}
                    text = render_records(recs.get("results") or [])
                    if text:
                        found.append({"id": did, "title": str(meta.get("title") or did)[:150],
                                      "modified": str(meta.get("modified") or "")[:10],
                                      "publisher": str(meta.get("publisher") or ""), "text": text})
                if len(found) >= max_datasets:
                    break
            return found

        for ds in data_cache.cached("ods", [base, kws, max_datasets], 7 * data_cache.DAY, fetch) or []:
            out.append({
                "url": f"{base}/explore/dataset/{ds['id']}/",
                "title": f"بوابة البيانات الوطنية ({name_ar or iso3}) — {ds['title']}",
                "content": (f"{ds['publisher'] or 'جهة رسمية'}، مجموعة بيانات «{ds['title']}»"
                            + (f" (آخر تحديث {ds['modified']})" if ds["modified"] else "") + f": {ds['text']}"),
                "official": True, "topic": "national_stats",
                **({"published_date": ds["modified"]} if ds["modified"] else {}),
            })
    return out
