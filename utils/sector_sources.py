"""
sector_sources.py — خريطة «القطاع ← المصادر»: يحدد البوت المصادر التي يبحث فيها حسب نشاط المشروع.

لكل قطاع:
  * keywords: كلمات تدل عليه في وصف المشروع أو تصنيف المخطط (عربي وإنجليزي).
  * wb: مؤشرات البنك الدولي (واجهة مجانية بلا مفتاح) تُجلب للدولة مباشرة كمقتطفات رسمية.
    كثير منها منقول عن جهات متخصصة: ITU للاتصالات، مؤشر الأداء اللوجستي LPI، UNCTAD للموانئ.
  * pink: سلع «Pink Sheet» (أسعار البنك الدولي الشهرية) ذات الصلة بالقطاع.
  * psd: يُفعَّل USDA FAS PSD (إنتاج واستهلاك وتجارة السلع الزراعية لكل دولة مع توقع السنة القادمة).
  * domains/queries: بحث موجّه في مواقع الجهات المتخصصة التي لا تتيح واجهة مجانية مباشرة
    (OECD-FAO، EIA، JODI، OPEC، USGS، UNIDO، Harvard Atlas، Oxford Insights، Stanford AI Index...).
  * refs: قائمة المصادر المرجعية تُذكر في الملف ليعرف القارئ أين يتحقق.

قطاع «عام» (CROSS) يُضاف لكل مشروع: بيئة الأعمال والعمالة والطاقة.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# (الرمز، الوصف العربي، الوحدة) — الوحدة "%" تعني أن القيمة نسبة مئوية جاهزة
WB = Dict[str, tuple]

SECTORS: Dict[str, Dict[str, Any]] = {
    "agri_food": {
        "label": "الزراعة والصناعات الغذائية",
        "keywords": ["زراع", "محصول", "محاصيل", "مزرع", "غذائ", "أغذية", "اغذية", "حبوب", "قمح", "أرز", "ارز", "ذرة",
                     "سمسم", "زيت", "زيوت", "سكر", "تمور", "تمر", "خضار", "فواكه", "طحين", "مطحن", "دقيق", "أعلاف", "اعلاف",
                     "agri", "farm", "crop", "food", "grain", "wheat", "rice", "maize", "oil mill", "sugar", "flour", "feed"],
        "wb": [("NV.AGR.TOTL.ZS", "الزراعة والغابات والصيد (% من الناتج المحلي)", "%"),
               ("AG.LND.ARBL.ZS", "الأراضي الصالحة للزراعة (% من مساحة الأرض)", "%"),
               ("TM.VAL.FOOD.ZS.UN", "واردات الغذاء (% من واردات السلع)", "%"),
               ("TX.VAL.FOOD.ZS.UN", "صادرات الغذاء (% من صادرات السلع)", "%")],
        "pink": ["wheat", "maize", "rice", "soybean_oil", "palm_oil", "sugar", "groundnut_oil", "urea", "dap"],
        "psd": True,
        "domains": ["fao.org", "oecd.org", "agri-outlook.org", "usda.gov", "amis-outlook.org"],
        "queries": ["OECD-FAO Agricultural Outlook {product} projections prices demand",
                    "{product} {country} production consumption imports USDA"],
        "refs": [("OECD-FAO Agricultural Outlook", "https://www.agri-outlook.org/", "توقعات رسمية للأسعار والطلب لعشر سنوات"),
                 ("USDA FAS PSD", "https://apps.fas.usda.gov/psdonline/", "إنتاج واستهلاك وتجارة السلع لكل دولة"),
                 ("World Bank Pink Sheet", "https://www.worldbank.org/en/research/commodity-markets", "أسعار السلع الشهرية"),
                 ("FAOSTAT", "https://www.fao.org/faostat/", "إنتاج المحاصيل وأسعار المنتج")],
    },
    "livestock": {
        "label": "الثروة الحيوانية واللحوم والدواجن",
        "keywords": ["لحوم", "لحم", "مسلخ", "مجزر", "ماشية", "أغنام", "اغنام", "أبقار", "ابقار", "إبل", "ابل", "دواجن", "دجاج",
                     "بيض", "ألبان", "البان", "حليب", "أسماك", "اسماك", "استزراع",
                     "meat", "beef", "lamb", "mutton", "poultry", "chicken", "livestock", "slaughter", "dairy", "milk", "fish"],
        "wb": [("NV.AGR.TOTL.ZS", "الزراعة والغابات والصيد (% من الناتج المحلي)", "%"),
               ("TM.VAL.FOOD.ZS.UN", "واردات الغذاء (% من واردات السلع)", "%")],
        "pink": ["beef", "chicken", "lamb", "maize", "soybean_meal", "shrimp", "fish_meal"],
        "psd": True,
        "domains": ["fao.org", "oecd.org", "agri-outlook.org", "usda.gov", "woah.org"],
        "queries": ["OECD-FAO Agricultural Outlook meat {product} projections prices",
                    "{product} {country} meat production imports consumption USDA"],
        "refs": [("USDA FAS PSD — Livestock and Poultry", "https://apps.fas.usda.gov/psdonline/", "إنتاج واستهلاك واستيراد اللحوم لكل دولة مع توقع السنة القادمة"),
                 ("World Bank Pink Sheet", "https://www.worldbank.org/en/research/commodity-markets", "أسعار اللحوم والأعلاف الشهرية"),
                 ("OECD-FAO Agricultural Outlook", "https://www.agri-outlook.org/", "توقعات أسعار وطلب اللحوم لعشر سنوات")],
    },
    "tech_ai": {
        "label": "التقنية والذكاء الاصطناعي",
        "keywords": ["تقني", "تقنية", "برمج", "تطبيق", "منصة", "منصّة", "ذكاء اصطناعي", "رقمي", "سحاب", "بيانات", "مركز بيانات",
                     "اتصالات", "إنترنت", "انترنت", "متجر إلكتروني", "تجارة إلكترونية", "fintech", "saas",
                     "software", "app", "platform", "ai ", "artificial intelligence", "digital", "cloud", "data center",
                     "telecom", "internet", "e-commerce", "ecommerce", "startup"],
        "wb": [("IT.NET.USER.ZS", "مستخدمو الإنترنت (% من السكان) — ITU", "%"),
               ("IT.CEL.SETS.P2", "اشتراكات الهاتف المحمول (لكل 100 شخص) — ITU", "لكل 100"),
               ("IT.NET.BBND.P2", "اشتراكات النطاق العريض الثابت (لكل 100 شخص) — ITU", "لكل 100"),
               ("BX.GSR.CCIS.ZS", "صادرات خدمات الاتصالات والحاسب والمعلومات (% من صادرات الخدمات)", "%"),
               ("TX.VAL.TECH.MF.ZS", "صادرات التقنية المتقدمة (% من الصادرات المصنعة)", "%"),
               ("GB.XPD.RSDV.GD.ZS", "الإنفاق على البحث والتطوير (% من الناتج المحلي)", "%")],
        "pink": [],
        "psd": False,
        "domains": ["itu.int", "oxfordinsights.com", "hai.stanford.edu", "publicadministration.un.org", "oecd.ai", "gsma.com"],
        "queries": ["{country} AI readiness index government Oxford Insights",
                    "{country} e-government development index digital adoption {product}"],
        "refs": [("ITU DataHub", "https://datahub.itu.int/", "انتشار الإنترنت والاتصالات لكل دولة"),
                 ("Oxford Insights — Government AI Readiness Index", "https://oxfordinsights.com/ai-readiness/", "جاهزية الحكومات للذكاء الاصطناعي"),
                 ("Stanford AI Index", "https://hai.stanford.edu/ai-index", "الاستثمار والتبني والمواهب في الذكاء الاصطناعي"),
                 ("UN E-Government Survey", "https://publicadministration.un.org/egovkb/", "مؤشر تطور الحكومة الإلكترونية")],
    },
    "logistics": {
        "label": "النقل والخدمات اللوجستية",
        "keywords": ["لوجست", "شحن", "نقل", "توصيل", "مستودع", "مستودعات", "تخزين", "ميناء", "موانئ", "حاويات", "تخليص",
                     "سلسلة إمداد", "أسطول", "اسطول", "شاحن", "بريد",
                     "logistic", "shipping", "freight", "delivery", "warehouse", "port", "container", "courier", "trucking", "3pl"],
        "wb": [("LP.LPI.OVRL.XQ", "مؤشر الأداء اللوجستي — الإجمالي (1 ضعيف إلى 5 قوي)", "درجة"),
               ("LP.LPI.INFR.XQ", "مؤشر الأداء اللوجستي — جودة البنية التحتية (1–5)", "درجة"),
               ("LP.LPI.CUST.XQ", "مؤشر الأداء اللوجستي — كفاءة الجمارك (1–5)", "درجة"),
               ("IS.SHP.GOOD.TU", "حركة الحاويات في الموانئ (حاوية مكافئة 20 قدماً) — UNCTAD", "TEU"),
               ("IS.SHP.GCNW.XQ", "مؤشر الربط بخطوط الملاحة المنتظمة — UNCTAD", "نقطة"),
               ("IS.AIR.GOOD.MT.K1", "الشحن الجوي (مليون طن-كم)", "مليون طن-كم")],
        "pink": ["crude_oil"],
        "psd": False,
        "domains": ["lpi.worldbank.org", "unctad.org", "unctadstat.unctad.org", "freightos.com", "drewry.co.uk"],
        "queries": ["{country} container port throughput liner shipping connectivity UNCTAD",
                    "Freightos Baltic Index Drewry World Container Index {country} route rates"],
        "refs": [("World Bank Logistics Performance Index", "https://lpi.worldbank.org/", "الأداء اللوجستي لكل دولة"),
                 ("UNCTADstat", "https://unctadstat.unctad.org/", "حركة الحاويات وربط الموانئ بخطوط الشحن"),
                 ("Freightos Baltic Index / Drewry WCI", "https://fbx.freightos.com/", "تكلفة شحن الحاوية على كل مسار")],
    },
    "energy": {
        "label": "النفط والغاز والبتروكيماويات",
        "keywords": ["نفط", "بترول", "غاز", "بتروكيم", "تكرير", "مصفاة", "وقود", "ديزل", "بنزين", "بلاستيك", "بوليمر", "أسمدة", "اسمدة",
                     "يوريا", "ميثانول", "أمونيا", "امونيا", "إيثيلين", "ايثيلين", "طاقة شمسية", "طاقة متجددة", "هيدروجين",
                     "oil", "petroleum", "gas", "lng", "petrochem", "refin", "fuel", "plastic", "polymer", "fertilizer", "urea",
                     "methanol", "ammonia", "ethylene", "solar", "renewable", "hydrogen"],
        "wb": [("NY.GDP.PETR.RT.ZS", "ريع النفط (% من الناتج المحلي)", "%"),
               ("NY.GDP.NGAS.RT.ZS", "ريع الغاز الطبيعي (% من الناتج المحلي)", "%"),
               ("TX.VAL.FUEL.ZS.UN", "صادرات الوقود (% من صادرات السلع)", "%"),
               ("EG.USE.PCAP.KG.OE", "استهلاك الطاقة للفرد (كغ مكافئ نفط)", "كغ مكافئ نفط"),
               ("EG.ELC.RNEW.ZS", "الكهرباء من مصادر متجددة (% من الإنتاج)", "%")],
        "pink": ["crude_oil", "natural_gas_europe", "lng_japan", "natural_gas_us", "urea", "dap"],
        "psd": False,
        "domains": ["eia.gov", "jodidata.org", "opec.org", "energyinst.org", "iea.org", "irena.org"],
        "queries": ["{country} crude oil natural gas production reserves refining capacity EIA OPEC",
                    "{country} {product} petrochemical capacity feedstock gas price"],
        "refs": [("U.S. EIA — International Energy Data", "https://www.eia.gov/international/data/world", "إنتاج واحتياطي وأسعار لكل دولة"),
                 ("JODI Oil & Gas", "https://www.jodidata.org/", "بيانات رسمية شهرية للنفط والغاز"),
                 ("OPEC Annual Statistical Bulletin", "https://asb.opec.org/", "الاحتياطيات والطاقة التكريرية"),
                 ("Energy Institute Statistical Review", "https://www.energyinst.org/statistical-review", "الطاقة عالمياً حسب الدولة")],
    },
    "manufacturing": {
        "label": "الصناعات التحويلية والتعدين",
        "keywords": ["مصنع", "تصنيع", "صناع", "إنتاج", "انتاج", "معادن", "تعدين", "منجم", "حديد", "صلب", "ألمنيوم", "المنيوم",
                     "نحاس", "إسمنت", "اسمنت", "زجاج", "رخام", "جرانيت", "جبس", "سيليكا", "رمل", "فوسفات", "ذهب", "ورق", "نسيج",
                     "جلود", "مواد بناء", "تعبئة", "تغليف",
                     "factory", "manufactur", "plant", "mining", "mineral", "steel", "iron", "aluminum", "aluminium", "copper",
                     "cement", "glass", "marble", "gypsum", "silica", "phosphate", "gold", "paper", "textile", "leather", "packaging"],
        "wb": [("NV.IND.MANF.ZS", "الصناعات التحويلية (% من الناتج المحلي)", "%"),
               ("NY.GDP.MINR.RT.ZS", "ريع المعادن (% من الناتج المحلي)", "%"),
               ("TX.VAL.MMTL.ZS.UN", "صادرات الخامات والمعادن (% من صادرات السلع)", "%"),
               ("TX.VAL.MANF.ZS.UN", "صادرات المصنوعات (% من صادرات السلع)", "%"),
               ("TX.VAL.AGRI.ZS.UN", "صادرات المواد الخام الزراعية (% من صادرات السلع)", "%")],
        "pink": ["aluminum", "copper", "iron_ore", "zinc", "gold", "phosphate_rock", "natural_gas_europe", "cotton", "logs"],
        "psd": False,
        "domains": ["usgs.gov", "unido.org", "stat.unido.org", "atlas.hks.harvard.edu", "growthlab.hks.harvard.edu"],
        "queries": ["USGS Minerals Yearbook {country} mineral industry production",
                    "{country} economic complexity product space opportunities Harvard Atlas manufacturing"],
        "refs": [("USGS Minerals Yearbook", "https://www.usgs.gov/centers/national-minerals-information-center/international-minerals-statistics-and-information",
                  "المعادن المتوفرة وإنتاجها في كل دولة"),
                 ("UNIDO INDSTAT", "https://stat.unido.org/", "القيمة المضافة الصناعية حسب القطاع"),
                 ("Harvard Atlas of Economic Complexity", "https://atlas.hks.harvard.edu/", "الصناعات القريبة من قدرات البلد الحالية")],
    },
}

CROSS: Dict[str, Any] = {
    "label": "بيئة الأعمال والعمالة والطاقة (لكل القطاعات)",
    "wb": [("EG.ELC.ACCS.ZS", "الحصول على الكهرباء (% من السكان)", "%"),
           ("SL.UEM.TOTL.ZS", "البطالة (% من القوى العاملة، تقدير ILO)", "%"),
           ("SL.TLF.TOTL.IN", "حجم القوى العاملة (شخص)", "شخص"),
           ("IC.TAX.TOTL.CP.ZS", "إجمالي الضرائب والاشتراكات (% من الأرباح التجارية)", "%")],
    "domains": ["worldbank.org", "ilo.org", "ilostat.ilo.org", "globalpetrolprices.com", "irena.org"],
    "queries": ["{country} electricity tariff industrial commercial price per kWh diesel price",
                "{country} average monthly wage {product} sector ILOSTAT"],
    "refs": [("World Bank B-READY", "https://www.worldbank.org/en/businessready", "التراخيص والضرائب وسهولة الأعمال"),
             ("ILOSTAT", "https://ilostat.ilo.org/", "الأجور والعمالة حسب القطاع"),
             ("GlobalPetrolPrices", "https://www.globalpetrolprices.com/", "أسعار الكهرباء والوقود للتشغيل"),
             ("IRENA Statistics", "https://www.irena.org/Data", "تكلفة الطاقة المتجددة والكهرباء")],
}

# نطاقات جهات حكومية أو دولية: نتائجها توسم «رسمي». البقية (مؤشرات بحثية وتجارية) مصادر متخصصة غير رسمية.
OFFICIAL_DOMAINS = {"fao.org", "oecd.org", "agri-outlook.org", "usda.gov", "amis-outlook.org", "woah.org", "itu.int",
                    "un.org", "unctad.org", "worldbank.org", "eia.gov", "jodidata.org", "opec.org", "iea.org",
                    "irena.org", "usgs.gov", "unido.org", "ilo.org", "oecd.ai"}


def _all_official() -> set:
    """النطاقات الرسمية كلها: المنظمات الدولية، وجهات الإحصاء والبنوك المركزية لكل دولة، وجهات تنظيم المرافق،
    وبوابات البيانات الوطنية."""
    from utils.country_data import CENTRAL_BANKS, GLOBAL_DOMAINS, OFFICIAL_DOMAINS as COUNTRY_DOMAINS
    from utils.opex_sources import ODS_PORTALS, UTILITY_DOMAINS
    out = set(OFFICIAL_DOMAINS) | set(GLOBAL_DOMAINS) | set(CENTRAL_BANKS.values())
    for lst in list(COUNTRY_DOMAINS.values()) + list(UTILITY_DOMAINS.values()):
        out |= set(lst)
    for lst in ODS_PORTALS.values():
        out |= {u.split("//")[-1].removeprefix("www.") for u in lst}
    return out


def is_official(url: str) -> bool:
    host = url.split("/")[2].lower() if "://" in url else ""
    return (host.endswith(".gov") or ".gov." in host
            or any(host == d or host.endswith("." + d) for d in _all_official()))


# القطاعات التي يُضاف لها فصل «فرص التصنيع التحويلي من المواد الخام المحلية»
VALUE_CHAIN_SECTORS = {"agri_food", "livestock", "energy", "manufacturing"}

MAX_SECTORS = 3


def keys_help() -> str:
    """سطر لموجّه المخطط: الرموز المتاحة ومعناها."""
    return "، ".join(f"{k} ({v['label']})" for k, v in SECTORS.items())


def _hits(text: str, kw: str) -> bool:
    if kw.isascii():
        return re.search(rf"(?<![a-z]){re.escape(kw.strip())}", text) is not None
    return kw in text


def classify(project: str, plan: Optional[Dict[str, Any]] = None) -> List[str]:
    """قطاعات المشروع: ما اختاره المخطط (إن كان صالحاً) أولاً، ثم ما تدل عليه الكلمات في الوصف والتصنيف."""
    plan = plan or {}
    out: List[str] = []
    for k in plan.get("sector_keys") or []:
        k = str(k).strip().lower()
        if k in SECTORS and k not in out:
            out.append(k)
    text = " ".join(str(x) for x in (project, plan.get("sector"), plan.get("business_model"), plan.get("industry"))
                    if x).lower()
    scores = []
    for k, s in SECTORS.items():
        n = sum(1 for kw in s["keywords"] if _hits(text, kw.lower()))
        if n:
            scores.append((n, k))
    for _, k in sorted(scores, key=lambda t: -t[0]):
        if k not in out:
            out.append(k)
    return out[:MAX_SECTORS]


def source_plan(keys: List[str]) -> Dict[str, Any]:
    """المصادر المجمعة للقطاعات المختارة + العامة، بلا تكرار."""
    wb: List[tuple] = []
    pink: List[str] = []
    domains: List[str] = []
    queries: List[str] = []
    refs: List[tuple] = []
    psd = False
    for s in [SECTORS[k] for k in keys if k in SECTORS] + [CROSS]:
        for ind in s.get("wb", []):
            if ind[0] not in {w[0] for w in wb}:
                wb.append(ind)
        for p in s.get("pink", []):
            if p not in pink:
                pink.append(p)
        domains += [d for d in s.get("domains", []) if d not in domains]
        queries += [q for q in s.get("queries", []) if q not in queries]
        refs += [r for r in s.get("refs", []) if r not in refs]
        psd = psd or bool(s.get("psd"))
    return {"keys": list(keys), "labels": [SECTORS[k]["label"] for k in keys if k in SECTORS],
            "wb": wb, "pink": pink, "psd": psd, "domains": domains, "queries": queries, "refs": refs,
            "value_chain": any(k in VALUE_CHAIN_SECTORS for k in keys)}


def sector_queries(keys: List[str], product: str, country_en: str) -> List[Dict[str, Any]]:
    """استعلامات بحث موجهة لمواقع الجهات المتخصصة: لكل قطاع استعلام مقيد بنطاقاته."""
    out = []
    for s in [SECTORS[k] for k in keys if k in SECTORS] + [CROSS]:
        for q in s.get("queries", [])[:2]:
            out.append({"query": q.format(product=product, country=country_en).strip(), "domains": s["domains"],
                        "label": s["label"]})
    return out


def sources_note(keys: List[str]) -> str:
    """فقرة للكتّاب وللملف: المصادر المعتمدة لهذا القطاع."""
    plan = source_plan(keys)
    if not plan["refs"]:
        return ""
    lines = [f"- {n}: {w} ({u})" for n, u, w in plan["refs"]]
    head = "القطاعات: " + ("، ".join(plan["labels"]) or "عام")
    return head + "\nالمصادر المرجعية المعتمدة لهذا القطاع:\n" + "\n".join(lines)
