"""
country_data.py — بيانات الدولة من مصادر رسمية لتغذية فرضيات الاقتصاد الكلي في النموذج المالي.

المصادر:
  * البنك الدولي (World Bank Open Data API، مجاني وبلا مفتاح): التضخم، سعر فائدة الإقراض، نمو الناتج.
  * جدول ضريبة دخل الشركات: معدلات قانونية عامة موثقة برابط مرجعي، وتبقى بثقة Medium
    لأن الشريحة الفعلية تعتمد على حجم المنشأة وملكيتها ويجب التحقق منها لكل مشروع.

كل قيمة تعود مع مصدرها وسنتها، ولا تُستخدم قيمة بلا مصدر.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import requests

from utils import data_cache
from utils.damodaran import SIZE_PREMIUM, SOURCE as DAMODARAN_SOURCE, match_industry, sector_cost_of_equity
from utils.imf_data import forecast as imf_forecast

logger = logging.getLogger("CastlixCountryData")

WB_URL = "https://api.worldbank.org/v2/country/{iso3}/indicator/{ind}?format=json&mrnev={n}"
WB_PAGE = "https://data.worldbank.org/indicator/{ind}?locations={iso2}"

# اسم الدولة (عربي/إنجليزي/مدن رئيسية) ← (ISO3, ISO2, الاسم العربي)
_COUNTRIES: List[Tuple[Tuple[str, ...], str, str, str]] = [
    (("عمان", "عُمان", "سلطنة", "oman", "مسقط", "muscat", "صحار", "صلالة", "نزوى", "الدقم"), "OMN", "OM", "سلطنة عُمان"),
    (("السعودية", "المملكة العربية", "saudi", "ksa", "الرياض", "riyadh", "جدة", "jeddah", "الدمام", "مكة"), "SAU", "SA", "السعودية"),
    (("الإمارات", "الامارات", "uae", "emirates", "دبي", "dubai", "أبوظبي", "ابوظبي", "abu dhabi", "الشارقة"), "ARE", "AE", "الإمارات"),
    (("قطر", "qatar", "الدوحة", "doha"), "QAT", "QA", "قطر"),
    (("الكويت", "kuwait"), "KWT", "KW", "الكويت"),
    (("البحرين", "bahrain", "المنامة", "manama"), "BHR", "BH", "البحرين"),
    (("مصر", "egypt", "القاهرة", "cairo", "الإسكندرية"), "EGY", "EG", "مصر"),
    (("الأردن", "الاردن", "jordan", "عمّان"), "JOR", "JO", "الأردن"),
    (("المغرب", "morocco", "الدار البيضاء", "الرباط"), "MAR", "MA", "المغرب"),
    (("تونس", "tunisia"), "TUN", "TN", "تونس"),
    (("الجزائر", "algeria"), "DZA", "DZ", "الجزائر"),
    (("العراق", "iraq", "بغداد", "أربيل"), "IRQ", "IQ", "العراق"),
    (("اليمن", "yemen"), "YEM", "YE", "اليمن"),
    (("السودان", "sudan", "الخرطوم"), "SDN", "SD", "السودان"),
    (("تشاد", "chad", "انجامينا"), "TCD", "TD", "تشاد"),
    (("ليبيا", "libya"), "LBY", "LY", "ليبيا"),
    (("لبنان", "lebanon", "بيروت"), "LBN", "LB", "لبنان"),
    (("تركيا", "turkey", "türkiye", "اسطنبول"), "TUR", "TR", "تركيا"),
    (("باكستان", "pakistan"), "PAK", "PK", "باكستان"),
    (("الهند", "india"), "IND", "IN", "الهند"),
    (("نيجيريا", "nigeria", "لاغوس"), "NGA", "NG", "نيجيريا"),
    (("إثيوبيا", "اثيوبيا", "ethiopia"), "ETH", "ET", "إثيوبيا"),
    (("كينيا", "kenya", "نيروبي"), "KEN", "KE", "كينيا"),
    (("تنزانيا", "tanzania"), "TZA", "TZ", "تنزانيا"),
    (("النيجر", "niger"), "NER", "NE", "النيجر"),
    (("بوركينا", "burkina"), "BFA", "BF", "بوركينا فاسو"),
    (("الكاميرون", "cameroon"), "CMR", "CM", "الكاميرون"),
    (("السنغال", "senegal", "داكار"), "SEN", "SN", "السنغال"),
    (("الصومال", "somalia", "مقديشو"), "SOM", "SO", "الصومال"),
    (("موريتانيا", "mauritania", "نواكشوط"), "MRT", "MR", "موريتانيا"),
    (("جيبوتي", "djibouti"), "DJI", "DJ", "جيبوتي"),
    (("الصين", "china"), "CHN", "CN", "الصين"),
    (("الولايات المتحدة", "أمريكا", "امريكا", "usa", "united states"), "USA", "US", "الولايات المتحدة"),
    (("بريطانيا", "المملكة المتحدة", "united kingdom", "لندن"), "GBR", "GB", "المملكة المتحدة"),
    (("ألمانيا", "المانيا", "germany"), "DEU", "DE", "ألمانيا"),
    # أخيراً لأن «مالي» جزء من كلمات أخرى (الصومالي، شمالي)
    (("جمهورية مالي", "باماكو"), "MLI", "ML", "مالي"),
]

# ISO3 ← الاسم الإنجليزي (لاستعلامات البحث الموجّه وملفات USDA)
COUNTRY_EN: Dict[str, str] = {
    "OMN": "Oman", "SAU": "Saudi Arabia", "ARE": "United Arab Emirates", "QAT": "Qatar", "KWT": "Kuwait",
    "BHR": "Bahrain", "EGY": "Egypt", "JOR": "Jordan", "MAR": "Morocco", "TUN": "Tunisia", "DZA": "Algeria",
    "IRQ": "Iraq", "YEM": "Yemen", "SDN": "Sudan", "TCD": "Chad", "LBY": "Libya", "LBN": "Lebanon",
    "TUR": "Turkey", "PAK": "Pakistan", "IND": "India", "NGA": "Nigeria", "ETH": "Ethiopia", "KEN": "Kenya",
    "TZA": "Tanzania", "NER": "Niger", "MLI": "Mali", "BFA": "Burkina Faso", "CMR": "Cameroon", "SEN": "Senegal",
    "SOM": "Somalia", "MRT": "Mauritania", "DJI": "Djibouti", "CHN": "China", "USA": "United States",
    "GBR": "United Kingdom", "DEU": "Germany",
}


# علاوة مخاطر الدولة (Country Risk Premium) — Damodaran، تحديث 5 يناير 2026
CRP_SOURCE = "Damodaran, Country Default Spreads and Risk Premiums (يناير 2026): https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/ctryprem.html"
CRP: Dict[str, float] = {
    "OMN": 0.0285, "SAU": 0.0078, "ARE": 0.0064, "QAT": 0.0064, "KWT": 0.0091, "BHR": 0.0712,
    "EGY": 0.0971, "JOR": 0.0466, "SDN": 0.2666, "MAR": 0.0324, "DZA": 0.0583, "TUN": 0.0971,
    "IRQ": 0.0971, "YEM": 0.1554, "LBN": 0.2666, "LBY": 0.0390, "TUR": 0.0466, "NGA": 0.0841,
    "ETH": 0.1166, "KEN": 0.0971, "TZA": 0.0583, "NER": 0.1295, "MLI": 0.1166, "BFA": 0.0971,
    "CMR": 0.0971, "SEN": 0.0971, "SOM": 0.1295, "IND": 0.0285, "PAK": 0.0971, "USA": 0.0023,
    "GBR": 0.0078, "DEU": 0.0, "CHN": 0.0091,
}
# دول غير مصنفة في الجدول: تُقاس على دول الجوار (ثقة Medium)
CRP_PROXY: Dict[str, Tuple[Tuple[str, ...], str]] = {
    "TCD": (("CMR", "NER"), "الكاميرون والنيجر"),
    "MRT": (("SEN", "MLI"), "السنغال ومالي"),
    "DJI": (("ETH", "SOM"), "إثيوبيا والصومال"),
    "SYR": (("LBN", "IRQ"), "لبنان والعراق"),
}
# معدل أساس لمشروع صغير في سوق ناضج (عائد خالٍ من المخاطر + علاوة سوق + علاوة حجم وسيولة)
BASE_DISCOUNT = 0.10


def country_risk_premium(iso3: str) -> Optional[Tuple[float, str, str]]:
    """يعيد (العلاوة، وصف المصدر، الثقة) أو None."""
    if iso3 in CRP:
        return CRP[iso3], f"علاوة مخاطر الدولة {CRP[iso3]:.2%}. {CRP_SOURCE}", "High"
    if iso3 in CRP_PROXY:
        peers, names = CRP_PROXY[iso3]
        val = sum(CRP[p] for p in peers) / len(peers)
        return val, (f"الدولة غير مصنفة؛ علاوة مخاطر مقدّرة {val:.2%} بمتوسط دول الجوار ({names}). "
                     f"{CRP_SOURCE}"), "Medium"
    return None

# ضريبة دخل الشركات (المعدل العام) — للتحقق: PwC Worldwide Tax Summaries
TAX_SOURCE = "https://taxsummaries.pwc.com/{slug}/corporate/taxes-on-corporate-income"
CORPORATE_TAX: Dict[str, Tuple[float, str, str]] = {
    "OMN": (0.15, "oman", "15% (3% لبعض المنشآت الصغيرة المؤهلة)"),
    "SAU": (0.20, "saudi-arabia", "20% على حصة الأجانب، والزكاة 2.5% على حصة السعوديين"),
    "ARE": (0.09, "united-arab-emirates", "9% على الأرباح فوق 375,000 درهم"),
    "QAT": (0.10, "qatar", "10% (الشركات المملوكة لقطريين معفاة غالباً)"),
    "KWT": (0.15, "kuwait", "15% على الشركات الأجنبية"),
    "BHR": (0.0, "bahrain", "0% عموماً، مع استثناءات قطاع النفط والشركات متعددة الجنسيات الكبيرة"),
    "EGY": (0.225, "egypt", "22.5%"),
    "JOR": (0.20, "jordan", "20% للقطاعات العامة"),
    "TCD": (0.35, "chad", "35% (الحد الأدنى للضريبة 1.5% من رقم الأعمال)"),
    "NGA": (0.30, "nigeria", "30% للشركات الكبيرة"),
    "KEN": (0.30, "kenya", "30% للشركات المقيمة"),
    "MAR": (0.20, "morocco", "20% للأرباح حتى 100 مليون درهم"),
}

# نطاقات رسمية موثوقة لكل دولة تُستخدم في جولة البحث الرسمية
OFFICIAL_DOMAINS: Dict[str, List[str]] = {
    "OMN": ["ncsi.gov.om", "cbo.gov.om", "moci.gov.om", "invest.om", "data.gov.om"],
    "SAU": ["stats.gov.sa", "sama.gov.sa", "misa.gov.sa", "mc.gov.sa", "monshaat.gov.sa"],
    "ARE": ["fcsc.gov.ae", "centralbank.ae", "economy.gov.ae", "dsc.gov.ae", "scad.gov.ae"],
    "QAT": ["npc.qa", "psa.gov.qa", "qcb.gov.qa", "moci.gov.qa"],
    "KWT": ["csb.gov.kw", "cbk.gov.kw", "kdipa.gov.kw"],
    "BHR": ["data.gov.bh", "cbb.gov.bh", "moic.gov.bh"],
    "EGY": ["capmas.gov.eg", "cbe.org.eg", "gafi.gov.eg"],
    "JOR": ["dos.gov.jo", "cbj.gov.jo"],
    # بوابات الإحصاء الوطنية والبنوك المركزية لبقية الدول المدعومة
    "MAR": ["hcp.ma", "bkam.ma"],
    "TUN": ["ins.tn", "bct.gov.tn"],
    "DZA": ["ons.dz", "bank-of-algeria.dz"],
    "IRQ": ["cosit.gov.iq", "cbi.iq"],
    "SDN": ["cbs.gov.sd", "cbos.gov.sd"],
    "LBN": ["cas.gov.lb", "bdl.gov.lb"],
    "TUR": ["tuik.gov.tr", "tcmb.gov.tr"],
    "PAK": ["pbs.gov.pk", "sbp.org.pk"],
    "IND": ["mospi.gov.in", "rbi.org.in"],
    "NGA": ["nigerianstat.gov.ng", "cbn.gov.ng"],
    "ETH": ["statsethiopia.gov.et", "nbe.gov.et"],
    "KEN": ["knbs.or.ke", "centralbank.go.ke"],
    "TZA": ["nbs.go.tz", "bot.go.tz"],
    "SEN": ["ansd.sn"],
    "CMR": ["ins-cameroun.cm"],
    "TCD": ["inseed.td"],
    "NER": ["stat-niger.org"],
    "MLI": ["instat-mali.org"],
    "BFA": ["insd.bf"],
    "MRT": ["ansade.mr"],
    "CHN": ["stats.gov.cn"],
    "USA": ["census.gov", "bls.gov", "usda.gov"],
    "GBR": ["ons.gov.uk"],
    "DEU": ["destatis.de"],
    # المنظمات الإقليمية في غرب ووسط أفريقيا
    "_AFR": ["beac.int", "bceao.int", "afdb.org"],
}
GLOBAL_DOMAINS = ["worldbank.org", "imf.org", "comtrade.un.org", "fao.org", "unido.org", "oecd.org",
                  "wto.org", "intracen.org", "unctad.org"]

_AFRICA = {"TCD", "CMR", "NER", "MLI", "BFA", "SEN", "MRT", "NGA", "ETH", "KEN", "TZA", "SOM", "DJI", "SDN"}


# البنك المركزي لكل دولة (للفائدة حين لا ينشر البنك الدولي سعر الإقراض). دول CEMAC وUEMOA لها بنك إقليمي.
CENTRAL_BANKS: Dict[str, str] = {
    "OMN": "cbo.gov.om", "SAU": "sama.gov.sa", "ARE": "centralbank.ae", "QAT": "qcb.gov.qa", "KWT": "cbk.gov.kw",
    "BHR": "cbb.gov.bh", "EGY": "cbe.org.eg", "JOR": "cbj.gov.jo", "MAR": "bkam.ma", "TUN": "bct.gov.tn",
    "DZA": "bank-of-algeria.dz", "IRQ": "cbi.iq", "SDN": "cbos.gov.sd", "LBN": "bdl.gov.lb", "TUR": "tcmb.gov.tr",
    "PAK": "sbp.org.pk", "IND": "rbi.org.in", "NGA": "cbn.gov.ng", "ETH": "nbe.gov.et", "KEN": "centralbank.go.ke",
    "TZA": "bot.go.tz", "TCD": "beac.int", "CMR": "beac.int", "NER": "bceao.int", "MLI": "bceao.int",
    "BFA": "bceao.int", "SEN": "bceao.int", "MRT": "bcm.mr", "LBY": "cbl.gov.ly", "YEM": "centralbank.gov.ye",
    "DJI": "banque-centrale.dj", "SOM": "centralbank.gov.so", "CHN": "pbc.gov.cn", "USA": "federalreserve.gov",
    "GBR": "bankofengland.co.uk", "DEU": "bundesbank.de",
}


def central_bank_query(iso3: str) -> Tuple[str, List[str]]:
    """(استعلام، النطاقات) للبحث عن سعر الإقراض أو السعر الرسمي في موقع البنك المركزي وصندوق النقد."""
    import datetime as _dt
    cb = CENTRAL_BANKS.get(iso3)
    name = COUNTRY_EN.get(iso3, iso3)
    q = f"{name} commercial bank lending interest rate {_dt.date.today().year} central bank policy rate"
    return q, ([cb] if cb else []) + ["imf.org"]


def official_domains(iso3: Optional[str]) -> List[str]:
    """نطاقات الجهات الرسمية للدولة (الإحصاء الوطني والبنك المركزي) + الإقليمية + المنظمات الدولية."""
    out = list(OFFICIAL_DOMAINS.get(iso3 or "", []))
    if iso3 in _AFRICA:
        out += OFFICIAL_DOMAINS["_AFR"]
    return out + GLOBAL_DOMAINS


# المؤشر ← (الرمز، الوصف، عدد السنوات للمتوسط). التضخم يُؤخذ متوسط 5 سنوات لأن سنة واحدة مضللة
INDICATORS = {
    "inflation": ("FP.CPI.TOTL.ZG", "التضخم (أسعار المستهلك، %)", 5),
    "lending_rate": ("FR.INR.LEND", "سعر فائدة الإقراض (%)", 1),
    "gdp_growth": ("NY.GDP.MKTP.KD.ZG", "نمو الناتج المحلي الحقيقي (%)", 5),
}


def resolve_country(location: str) -> Optional[Dict[str, str]]:
    """يحدد الدولة من نص الموقع الحر. يعيد None إن لم يتعرف عليها."""
    low = (location or "").lower()
    for names, iso3, iso2, name_ar in _COUNTRIES:
        if any(n in low for n in names):
            return {"iso3": iso3, "iso2": iso2, "name_ar": name_ar}
    # «مالي» كلمة مستقلة فقط
    if re.search(r"(?<!\w)(مالي|mali)(?!\w)", low):
        return {"iso3": "MLI", "iso2": "ML", "name_ar": "مالي"}
    return _resolve_any(low)


# بقية دول العالم: معيار ISO 3166 عبر pycountry (الأسماء الإنجليزية والعربية)، بحدود كلمة كاملة.
# الأسماء العربية في pycountry رسمية مطوّلة أحياناً، فنضيف الأسماء الشائعة وأسماء العرض يدوياً.
ALIASES: Dict[str, str] = {
    "روسيا": "RUS", "russia": "RUS", "كوريا الجنوبية": "KOR", "south korea": "KOR", "كوريا الشمالية": "PRK",
    "إيران": "IRN", "سوريا": "SYR", "syria": "SYR", "فيتنام": "VNM", "vietnam": "VNM", "كوت ديفوار": "CIV",
    "ساحل العاج": "CIV", "ivory coast": "CIV", "côte d'ivoire": "CIV", "cote d'ivoire": "CIV",
    "الكونغو الديمقراطية": "COD", "drc": "COD", "congo kinshasa": "COD", "democratic republic of the congo": "COD",
    "الكونغو برازافيل": "COG", "تنزانيا": "TZA", "بوليفيا": "BOL", "فنزويلا": "VEN", "venezuela": "VEN",
    "لاوس": "LAO", "laos": "LAO", "مولدوفا": "MDA", "فلسطين": "PSE", "palestine": "PSE", "تايوان": "TWN",
    "غينيا الاستوائية": "GNQ", "غينيا بيساو": "GNB", "بابوا غينيا الجديدة": "PNG", "جنوب السودان": "SSD",
    "جنوب أفريقيا": "ZAF", "جنوب افريقيا": "ZAF", "إندونيسيا": "IDN", "اندونيسيا": "IDN", "ماليزيا": "MYS",
    "البرازيل": "BRA", "الأرجنتين": "ARG", "الارجنتين": "ARG", "المكسيك": "MEX", "كندا": "CAN", "أستراليا": "AUS",
    "استراليا": "AUS", "اليابان": "JPN", "فرنسا": "FRA", "إيطاليا": "ITA", "ايطاليا": "ITA", "إسبانيا": "ESP",
    "اسبانيا": "ESP", "هولندا": "NLD", "بلجيكا": "BEL", "سويسرا": "CHE", "السويد": "SWE", "النرويج": "NOR",
    "بولندا": "POL", "أوكرانيا": "UKR", "اوكرانيا": "UKR", "كازاخستان": "KAZ", "أوزبكستان": "UZB",
    "اوزبكستان": "UZB", "أذربيجان": "AZE", "اذربيجان": "AZE", "أفغانستان": "AFG", "افغانستان": "AFG",
    "بنغلاديش": "BGD", "سريلانكا": "LKA", "تايلاند": "THA", "الفلبين": "PHL", "ميانمار": "MMR", "كمبوديا": "KHM",
    "غانا": "GHA", "أوغندا": "UGA", "اوغندا": "UGA", "رواندا": "RWA", "زامبيا": "ZMB", "زيمبابوي": "ZWE",
    "موزمبيق": "MOZ", "أنغولا": "AGO", "انغولا": "AGO", "ناميبيا": "NAM", "بوتسوانا": "BWA", "مدغشقر": "MDG",
    "إريتريا": "ERI", "اريتريا": "ERI", "غينيا": "GIN", "سيراليون": "SLE", "ليبيريا": "LBR", "توغو": "TGO",
    "بنين": "BEN", "الغابون": "GAB", "جزر القمر": "COM", "تشيلي": "CHL", "بيرو": "PER", "كولومبيا": "COL",
    "الإكوادور": "ECU", "اليونان": "GRC", "البرتغال": "PRT", "رومانيا": "ROU", "صربيا": "SRB", "ألبانيا": "ALB",
    "البوسنة": "BIH", "جورجيا": "GEO", "أرمينيا": "ARM", "قيرغيزستان": "KGZ", "طاجيكستان": "TJK",
    "تركمانستان": "TKM", "منغوليا": "MNG", "نيبال": "NPL", "نيوزيلندا": "NZL", "إيرلندا": "IRL", "ايرلندا": "IRL",
}
AR_NAME: Dict[str, str] = {
    "KOR": "كوريا الجنوبية", "PRK": "كوريا الشمالية", "IRN": "إيران", "SYR": "سوريا", "VNM": "فيتنام",
    "RUS": "روسيا", "COD": "الكونغو الديمقراطية", "COG": "الكونغو", "TZA": "تنزانيا", "BOL": "بوليفيا",
    "VEN": "فنزويلا", "LAO": "لاوس", "MDA": "مولدوفا", "PSE": "فلسطين", "TWN": "تايوان", "GNQ": "غينيا الاستوائية",
    "CIV": "كوت ديفوار", "MKD": "مقدونيا الشمالية", "CZE": "التشيك", "GBR": "المملكة المتحدة", "USA": "الولايات المتحدة",
}
_ALL: List[Tuple[str, str, str, str, str]] = []   # (الاسم المطبّع، ISO3، ISO2، العربي، الإنجليزي)
_TASHKEEL = re.compile("[\u064B-\u0652\u0640]")


def _norm_name(s: str) -> str:
    s = _TASHKEEL.sub("", (s or "").lower()).replace("’", "'")
    return s.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"}))


def _world() -> List[Tuple[str, str, str, str, str]]:
    if _ALL:
        return _ALL
    try:
        import gettext
        import pycountry
        try:
            ar = gettext.translation("iso3166-1", pycountry.LOCALES_DIR, languages=["ar"]).gettext
        except OSError:
            ar = lambda x: x  # noqa: E731
        rows = []
        by3 = {}
        for c in pycountry.countries:
            en = getattr(c, "common_name", None) or c.name
            name_ar = AR_NAME.get(c.alpha_3) or _TASHKEEL.sub("", ar(c.name).split("،")[0]).strip()
            by3[c.alpha_3] = (c.alpha_2, name_ar, en)
            names = {c.name, en, ar(c.name).split("،")[0], name_ar}
            if getattr(c, "official_name", None):
                names.add(c.official_name)
            for n in names:
                n = _norm_name(n).strip()
                if len(n) >= 4:
                    rows.append((n, c.alpha_3, c.alpha_2, name_ar, en))
        for alias, iso3 in ALIASES.items():
            if iso3 in by3:
                i2, name_ar, en = by3[iso3]
                rows.append((_norm_name(alias), iso3, i2, name_ar, en))
        rows.sort(key=lambda x: -len(x[0]))   # الأطول أولاً: «غينيا الاستوائية» قبل «غينيا»
        _ALL.extend(rows)
    except ImportError:
        logger.info("pycountry غير مثبتة: التعرف على الدول يقتصر على القائمة الأساسية")
    return _ALL


def _resolve_any(low: str) -> Optional[Dict[str, str]]:
    text = _norm_name(low)
    for n, iso3, iso2, name_ar, en in _world():
        # العربية تقبل «ال» التعريف أو حرف جر ملتصقاً قبل الاسم (بالبرازيل، والهند)
        pre = r"(?<!\w)(?:ال|بال|وال|لل|في|ب|و|ل)?" if not n.isascii() else r"(?<!\w)"
        if re.search(pre + re.escape(n) + r"(?!\w)", text):
            COUNTRY_EN.setdefault(iso3, en)
            return {"iso3": iso3, "iso2": iso2, "name_ar": name_ar}
    return None


def country_name_en(iso3: str) -> str:
    """الاسم الإنجليزي لأي دولة (لاستعلامات البحث)."""
    if iso3 in COUNTRY_EN:
        return COUNTRY_EN[iso3]
    for _n, i3, _i2, _ar, en in _world():
        if i3 == iso3:
            return en
    return iso3


def _wb_value(iso3: str, indicator: str, years: int = 1) -> Optional[Tuple[float, str]]:
    """أحدث قيمة، أو متوسط آخر `years` قيم متاحة (يعيد القيمة ونطاق السنوات). مخزنة مؤقتاً 7 أيام."""
    if os.getenv("CASTLIX_OFFLINE") == "1":
        return None
    got = data_cache.cached("worldbank", [iso3, indicator, years], 7 * data_cache.DAY,
                            lambda: _wb_fetch(iso3, indicator, years))
    return tuple(got) if got else None


def _wb_fetch(iso3: str, indicator: str, years: int) -> Optional[Tuple[float, str]]:
    try:
        r = requests.get(WB_URL.format(iso3=iso3, ind=indicator, n=years), timeout=10)
        r.raise_for_status()
        data = r.json()
        rows = data[1] if isinstance(data, list) and len(data) > 1 and data[1] else []
        vals = [(float(row["value"]), str(row.get("date", ""))) for row in rows if row.get("value") is not None]
        if vals:
            if len(vals) == 1:
                return vals[0]
            avg = sum(v for v, _ in vals) / len(vals)
            return avg, f"متوسط {vals[-1][1]}–{vals[0][1]}"
    except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
        logger.warning("تعذر جلب %s لـ %s من البنك الدولي: %s", indicator, iso3, exc)
    return None


def macro_indicators(location: str) -> Dict[str, Any]:
    """مؤشرات الاقتصاد الكلي الرسمية للدولة مع مصدر وسنة كل قيمة."""
    c = resolve_country(location)
    if not c:
        return {"country": None, "values": {}}
    values: Dict[str, Dict[str, Any]] = {}
    for key, (ind, label, years) in INDICATORS.items():
        got = _wb_value(c["iso3"], ind, years)
        if got:
            val, year = got
            values[key] = {
                "value": val / 100.0,
                "year": year,
                "label": label,
                "source": f"البنك الدولي، {label}، {c['name_ar']} {year}: "
                          + WB_PAGE.format(ind=ind, iso2=c["iso2"]),
            }
    return {"country": c, "values": values}


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def macro_overrides(location: str, project: str = "", industry: Optional[str] = None
                    ) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """
    يحوّل بيانات الدولة الرسمية إلى overrides لسجل الفرضيات في finance.py.
    يعيد (overrides, ملاحظات).
    """
    notes: List[str] = []
    data = macro_indicators(location)
    c = data["country"]
    if not c:
        notes.append(f"لم يُتعرَّف على الدولة من «{location}»؛ بقيت فرضيات الاقتصاد الكلي افتراضية.")
        return {}, notes

    ov: Dict[str, Dict[str, Any]] = {}
    v = data["values"]
    # التضخم: توقعات صندوق النقد للسنوات الخمس القادمة أولاً (النموذج ينظر للمستقبل)، ثم متوسط البنك الدولي التاريخي
    imf = imf_forecast("PCPIPCH", c["iso3"])
    if imf:
        infl = _clamp(imf["value"], 0.0, 0.5)
        ov["inflation"] = {"base": infl, "down": infl + 0.015, "up": max(0.0, infl - 0.005),
                           "source": f"صندوق النقد الدولي (WEO)، توقعات {imf['label']}، {c['name_ar']} "
                                     f"متوسط {imf['years']}: {imf['url']}",
                           "confidence": "High"}
    elif "inflation" in v:
        infl = _clamp(v["inflation"]["value"], 0.0, 0.5)
        ov["inflation"] = {"base": infl, "down": infl + 0.015, "up": max(0.0, infl - 0.005),
                           "source": v["inflation"]["source"], "confidence": "High"}
    if "lending_rate" in v:
        rate = _clamp(v["lending_rate"]["value"], 0.0, 0.6)
        ov["interest"] = {"base": rate, "down": rate + 0.015, "up": max(0.0, rate - 0.005),
                          "source": v["lending_rate"]["source"], "confidence": "High"}
    if c["iso3"] in CORPORATE_TAX:
        rate, slug, note = CORPORATE_TAX[c["iso3"]]
        ov["tax"] = {"base": rate, "down": rate, "up": rate,
                     "source": f"ضريبة دخل الشركات في {c['name_ar']}: {note}. "
                               + TAX_SOURCE.format(slug=slug),
                     "confidence": "Medium"}
    crp = country_risk_premium(c["iso3"])
    if crp:
        val, src, conf = crp
        ind = match_industry(project, industry)
        beta, coe = sector_cost_of_equity(ind)
        w = coe + val + SIZE_PREMIUM
        ov["wacc"] = {"base": w, "down": w + 0.02, "up": max(0.06, w - 0.015),
                      "source": (f"معدل خصم = تكلفة حقوق الملكية لقطاع «{ind}» {coe:.2%} (بيتا {beta:.2f}؛ "
                                 f"{DAMODARAN_SOURCE}) + {src} + علاوة حجم وسيولة لمشروع صغير {SIZE_PREMIUM:.0%}"),
                      "confidence": conf}
    missing = [k for k in ("inflation", "interest", "tax", "wacc") if k not in ov]
    if missing:
        notes.append(f"بيانات رسمية غير متاحة لـ {c['name_ar']}: {', '.join(missing)} (بقيت افتراضية).")
    return ov, notes
