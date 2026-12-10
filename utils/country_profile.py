"""
country_profile.py — ملف الدولة الرسمي لتقرير «استكشاف الفرص»: الثروات والموارد والاقتصاد والتجارة.

المصادر (كلها رسمية ومجانية بلا مفتاح، ومخزنة مؤقتاً):
  * البنك الدولي (World Development Indicators): حجم الاقتصاد وهيكله، ريع الموارد الطبيعية
    (نفط، غاز، فحم، معادن، غابات) كنسبة من الناتج، الأراضي الصالحة للزراعة والمياه، هيكل الصادرات
    والواردات، الكهرباء والإنترنت والأداء اللوجستي، قوة العمل.
  * UN Comtrade: صادرات وواردات الدولة مفصلة بفصول النظام المنسق (HS، رقمان) لأحدث سنة متاحة.
  * FAOSTAT: أكبر المنتجات الزراعية والحيوانية بالكمية (من utils/fao_data).

ثم تحليل آلي بقواعد ثابتة (لا يقرره النموذج اللغوي):
  * فجوات القيمة المضافة: مادة خام تُصدَّر بقيمة كبيرة بينما تُستورد منتجاتها المصنعة
    (مثل تصدير القطن واستيراد الملابس)، وهي أقوى دليل رقمي على فرصة تصنيع محلي.
  * إحلال الواردات: أكبر فصول الواردات.
  * نقاط القوة التصديرية وتركّز الصادرات.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from utils.country_data import WB_PAGE, _wb_value
from utils.data_age import is_stale, stale_tag

logger = logging.getLogger("CastlixCountryProfile")

# المجموعة إلى (العنوان، [(الرمز، الوصف، الوحدة)])
# الوحدات: % نسبة، usd دولار (يُختصر بمليون/مليار)، n عدد، أو نص الوحدة كما هو
INDICATOR_GROUPS: Dict[str, Tuple[str, List[Tuple[str, str, str]]]] = {
    "economy": ("حجم الاقتصاد والسكان", [
        ("NY.GDP.MKTP.CD", "الناتج المحلي الإجمالي", "usd"),
        ("NY.GDP.PCAP.CD", "نصيب الفرد من الناتج", "usd"),
        ("NY.GDP.MKTP.KD.ZG", "نمو الناتج الحقيقي", "%"),
        ("SP.POP.TOTL", "عدد السكان", "n"),
        ("SP.POP.GROW", "نمو السكان", "%"),
        ("SP.URB.TOTL.IN.ZS", "سكان المدن من الإجمالي", "%"),
        ("FP.CPI.TOTL.ZG", "التضخم", "%"),
        ("BX.KLT.DINV.CD.WD", "صافي تدفقات الاستثمار الأجنبي المباشر", "usd"),
    ]),
    "structure": ("هيكل الاقتصاد", [
        ("NV.AGR.TOTL.ZS", "الزراعة والغابات والصيد من الناتج", "%"),
        ("NV.IND.TOTL.ZS", "الصناعة (شاملة التعدين والبناء) من الناتج", "%"),
        ("NV.IND.MANF.ZS", "الصناعات التحويلية من الناتج", "%"),
        ("NV.SRV.TOTL.ZS", "الخدمات من الناتج", "%"),
    ]),
    "resources": ("ريع الموارد الطبيعية", [
        ("NY.GDP.TOTL.RT.ZS", "إجمالي ريع الموارد الطبيعية من الناتج", "%"),
        ("NY.GDP.PETR.RT.ZS", "ريع النفط من الناتج", "%"),
        ("NY.GDP.NGAS.RT.ZS", "ريع الغاز الطبيعي من الناتج", "%"),
        ("NY.GDP.COAL.RT.ZS", "ريع الفحم من الناتج", "%"),
        ("NY.GDP.MINR.RT.ZS", "ريع المعادن من الناتج", "%"),
        ("NY.GDP.FRST.RT.ZS", "ريع الغابات من الناتج", "%"),
    ]),
    "land": ("الأرض والمياه", [
        ("AG.LND.ARBL.HA", "الأراضي الصالحة للزراعة", "هكتار"),
        ("AG.LND.ARBL.ZS", "الأراضي الصالحة للزراعة من المساحة", "%"),
        ("AG.LND.AGRI.ZS", "الأراضي الزراعية (شاملة المراعي) من المساحة", "%"),
        ("AG.LND.IRIG.AG.ZS", "الأراضي المروية من الأراضي الزراعية", "%"),
        ("AG.LND.FRST.ZS", "الغابات من المساحة", "%"),
        ("ER.H2O.INTR.PC", "المياه العذبة المتجددة الداخلية للفرد", "م³"),
    ]),
    "trade": ("هيكل التجارة السلعية", [
        ("NE.EXP.GNFS.ZS", "صادرات السلع والخدمات من الناتج", "%"),
        ("TX.VAL.FUEL.ZS.UN", "الوقود من الصادرات السلعية", "%"),
        ("TX.VAL.MMTL.ZS.UN", "الخامات والمعادن من الصادرات السلعية", "%"),
        ("TX.VAL.FOOD.ZS.UN", "الغذاء من الصادرات السلعية", "%"),
        ("TX.VAL.AGRI.ZS.UN", "المواد الخام الزراعية من الصادرات السلعية", "%"),
        ("TX.VAL.MANF.ZS.UN", "المصنوعات من الصادرات السلعية", "%"),
        ("TM.VAL.FOOD.ZS.UN", "الغذاء من الواردات السلعية", "%"),
        ("TM.VAL.MANF.ZS.UN", "المصنوعات من الواردات السلعية", "%"),
        ("TM.VAL.FUEL.ZS.UN", "الوقود من الواردات السلعية", "%"),
    ]),
    "enablers": ("البنية التحتية وقوة العمل", [
        ("EG.ELC.ACCS.ZS", "السكان الحاصلون على الكهرباء", "%"),
        ("EG.FEC.RNEW.ZS", "الطاقة المتجددة من الاستهلاك النهائي للطاقة", "%"),
        ("IT.NET.USER.ZS", "مستخدمو الإنترنت من السكان", "%"),
        ("LP.LPI.OVRL.XQ", "مؤشر الأداء اللوجستي (1 إلى 5)", ""),
        ("SL.TLF.TOTL.IN", "قوة العمل", "n"),
        ("SL.UEM.TOTL.ZS", "البطالة من قوة العمل", "%"),
    ]),
}


def fmt_value(v: float, unit: str) -> str:
    if unit == "%":
        return f"{v:.1f}%"
    if unit in ("usd", "n"):
        suffix = " دولار" if unit == "usd" else ""
        a = abs(v)
        if a >= 1e9:
            return f"{v / 1e9:,.1f} مليار{suffix}"
        if a >= 1e6:
            return f"{v / 1e6:,.1f} مليون{suffix}"
        return f"{v:,.0f}{suffix}"
    txt = f"{v:,.2f}" if abs(v) < 100 else f"{v:,.0f}"
    return f"{txt} {unit}".strip()


def _fetch_one(iso3: str, code: str) -> Optional[Tuple[float, Optional[int]]]:
    got = _wb_value(iso3, code, 1)
    if not got:
        return None
    val, year = got
    try:
        y = int(str(year)[:4])
    except ValueError:
        y = None
    return float(val), y


def wb_profile(iso3: Optional[str]) -> Dict[str, List[Dict[str, Any]]]:
    """أحدث قيمة لكل مؤشر في كل مجموعة (يُجلب بالتوازي)، مع سنته."""
    if not iso3:
        return {}
    jobs = [(g, code, lab, unit) for g, (_t, inds) in INDICATOR_GROUPS.items() for code, lab, unit in inds]
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(lambda j: _fetch_one(iso3, j[1]), jobs))
    out: Dict[str, List[Dict[str, Any]]] = {}
    for (g, code, lab, unit), got in zip(jobs, results):
        if got:
            out.setdefault(g, []).append({"code": code, "label": lab, "unit": unit, "value": got[0], "year": got[1]})
    return out


def wb_findings(iso3: Optional[str], iso2: Optional[str], name_ar: str,
                profile: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """مقتطف رسمي لكل مجموعة مؤشرات، ليستشهد به الكتّاب برقمه."""
    out = []
    for g, rows in profile.items():
        if not rows:
            continue
        title = INDICATOR_GROUPS[g][0]
        parts = []
        for r in rows:
            tag = f" {stale_tag(r['year'])}" if is_stale(r["year"]) else ""
            parts.append(f"{r['label']}: {fmt_value(r['value'], r['unit'])} ({r['year'] or '—'}){tag}")
        years = [r["year"] for r in rows if r["year"]]
        out.append({
            "url": WB_PAGE.format(ind=rows[0]["code"], iso2=(iso2 or iso3 or "").lower()),
            "official": True, "topic": f"wb_{g}", "year": max(years) if years else None,
            "title": f"البنك الدولي — {title} في {name_ar or iso3}",
            "content": f"مؤشرات التنمية العالمية من البنك الدولي لـ {name_ar or iso3} (أحدث سنة متاحة): "
                       + "؛ ".join(parts) + ".",
        })
    return out


def indicator(profile: Dict[str, List[Dict[str, Any]]], code: str) -> Optional[float]:
    for rows in profile.values():
        for r in rows:
            if r["code"] == code:
                return r["value"]
    return None


# ---------------------------------------------------------------------------
# التجارة بفصول النظام المنسق (Comtrade)
# ---------------------------------------------------------------------------
HS_CHAPTERS: Dict[str, str] = {
    "01": "حيوانات حية", "02": "لحوم", "03": "أسماك وقشريات", "04": "ألبان وبيض وعسل", "05": "منتجات حيوانية أخرى",
    "06": "نباتات وزهور", "07": "خضروات", "08": "فواكه ومكسرات", "09": "بن وشاي وتوابل", "10": "حبوب",
    "11": "منتجات المطاحن (دقيق ونشا)", "12": "بذور زيتية ونباتات صناعية", "13": "صموغ وراتنجات", "14": "مواد نباتية للضفر",
    "15": "زيوت ودهون", "16": "مستحضرات لحوم وأسماك", "17": "سكر ومصنوعاته", "18": "كاكاو ومحضراته",
    "19": "محضرات حبوب ومخابز", "20": "محضرات خضر وفواكه", "21": "محضرات غذائية متنوعة", "22": "مشروبات",
    "23": "أعلاف وبقايا صناعة الأغذية", "24": "تبغ", "25": "ملح وكبريت وأتربة وأحجار وإسمنت", "26": "خامات معدنية",
    "27": "وقود معدني ونفط ومنتجاته", "28": "كيماويات غير عضوية", "29": "كيماويات عضوية", "30": "منتجات صيدلانية",
    "31": "أسمدة", "32": "دباغة وأصباغ ودهانات", "33": "زيوت عطرية ومستحضرات تجميل", "34": "صابون ومنظفات وشموع",
    "35": "مواد زلالية وغراء", "36": "متفجرات", "37": "منتجات تصوير", "38": "منتجات كيماوية متنوعة",
    "39": "لدائن (بلاستيك) ومصنوعاتها", "40": "مطاط ومصنوعاته", "41": "جلود خام", "42": "مصنوعات جلدية",
    "43": "فراء", "44": "خشب ومصنوعاته", "45": "فلين", "46": "مصنوعات من القش", "47": "عجائن الورق",
    "48": "ورق وكرتون", "49": "مطبوعات", "50": "حرير", "51": "صوف", "52": "قطن", "53": "ألياف نباتية أخرى",
    "54": "شعيرات تركيبية", "55": "ألياف تركيبية", "56": "حشو ولباد وحبال", "57": "سجاد", "58": "أقمشة خاصة",
    "59": "أقمشة مشربة", "60": "أقمشة تريكو", "61": "ملابس تريكو", "62": "ملابس غير تريكو", "63": "مصنوعات نسجية أخرى",
    "64": "أحذية", "65": "أغطية رأس", "66": "مظلات", "67": "ريش وزهور صناعية", "68": "مصنوعات حجر وإسمنت",
    "69": "منتجات خزفية", "70": "زجاج ومصنوعاته", "71": "ذهب وأحجار كريمة", "72": "حديد وصلب",
    "73": "مصنوعات حديد وصلب", "74": "نحاس ومصنوعاته", "75": "نيكل", "76": "ألومنيوم ومصنوعاته", "78": "رصاص",
    "79": "زنك", "80": "قصدير", "81": "معادن خسيسة أخرى", "82": "عدد وأدوات", "83": "مصنوعات معدنية متنوعة",
    "84": "آلات ومعدات ميكانيكية", "85": "آلات وأجهزة كهربائية", "86": "قاطرات وعربات سكك", "87": "سيارات ومركبات",
    "88": "طائرات", "89": "سفن وقوارب", "90": "أجهزة بصرية وطبية ودقيقة", "91": "ساعات", "92": "آلات موسيقية",
    "93": "أسلحة وذخائر", "94": "أثاث ومفروشات", "95": "ألعاب ومعدات رياضة", "96": "مصنوعات متنوعة", "97": "تحف فنية",
    "99": "سلع غير مصنفة",
}

# المادة الخام (فصل) إلى فصول منتجاتها المصنعة: فجوة القيمة المضافة حين تُصدَّر الخام وتُستورد المصنعات
VALUE_CHAINS: List[Tuple[str, List[str], str]] = [
    ("26", ["72", "73", "74", "75", "76", "78", "79", "81"], "تعدين إلى صهر وتصنيع المعادن"),
    ("27", ["39", "29", "31"], "نفط وغاز إلى بتروكيماويات وبلاستيك وأسمدة"),
    ("25", ["31", "68", "69", "70"], "أحجار وفوسفات وأتربة إلى أسمدة ومواد بناء وزجاج وخزف"),
    ("52", ["60", "61", "62", "63"], "قطن إلى غزل ونسيج وملابس"),
    ("51", ["60", "61", "62", "57"], "صوف إلى نسيج وملابس وسجاد"),
    ("41", ["42", "64"], "جلود خام إلى مصنوعات جلدية وأحذية"),
    ("44", ["94", "48", "47"], "أخشاب إلى أثاث وورق"),
    ("12", ["15", "23"], "بذور زيتية إلى زيوت نباتية وأعلاف"),
    ("10", ["11", "19", "23"], "حبوب إلى مطاحن ومخابز وأعلاف"),
    ("01", ["02", "16", "04"], "مواشٍ حية إلى لحوم مصنعة وألبان"),
    ("03", ["16"], "أسماك إلى معلبات ومستحضرات بحرية"),
    ("07", ["20"], "خضروات إلى تصنيع غذائي"),
    ("08", ["20"], "فواكه إلى عصائر ومحضرات"),
    ("17", ["19", "21", "22"], "سكر إلى حلويات ومحضرات ومشروبات"),
    ("40", ["40"], "مطاط إلى (داخل الفصل نفسه)"),
]
# فجوة القيمة المضافة تُعتبر إشارة حين تتجاوز صادرات الخام وواردات المصنعات هذا الحد كلاهما
GAP_MIN_USD = 10e6


def _rows_by_chapter(rows: List[Dict[str, Any]]) -> Dict[str, float]:
    from utils.trade_data import _val
    out: Dict[str, float] = {}
    for r in rows:
        if int(_val(r, "partnerCode")) != 0:
            continue
        code = str(r.get("cmdCode") or "").zfill(2)
        if len(code) == 2 and code.isdigit():
            out[code] = out.get(code, 0.0) + _val(r, "primaryValue")
    return out


def trade_structure(iso3: Optional[str]) -> Dict[str, Any]:
    """صادرات الدولة ووارداتها بفصول HS لأحدث سنة متاحة كما تعلنها الدولة. {} إن لم تتوفر."""
    from utils.trade_data import _latest, comtrade_code
    code = comtrade_code(iso3)
    if not code:
        return {}
    out: Dict[str, Any] = {}
    for flow, key in (("X", "exports"), ("M", "imports")):
        rows, year = _latest({"reporterCode": code, "cmdCode": "AG2", "flowCode": flow, "partnerCode": 0}, years=4)
        chapters = _rows_by_chapter(rows)
        if chapters:
            out[key] = chapters
            out[f"{key}_year"] = year
    if out:
        out["reporter"] = code
    return out


def _usd(v: float) -> str:
    return fmt_value(v, "usd")


def analyze_trade(ts: Dict[str, Any]) -> Dict[str, Any]:
    """قراءة آلية لهيكل التجارة: أكبر الصادرات والواردات، تركّز الصادرات، وفجوات القيمة المضافة."""
    ex, im = ts.get("exports") or {}, ts.get("imports") or {}
    tx, tm = sum(ex.values()), sum(im.values())

    def top(d: Dict[str, float], total: float, n: int = 10) -> List[Dict[str, Any]]:
        return [{"hs": c, "name": HS_CHAPTERS.get(c, c), "value": v, "share": v / total if total else 0.0}
                for c, v in sorted(d.items(), key=lambda kv: -kv[1])[:n] if v > 0]

    gaps = []
    for raw, processed, label in VALUE_CHAINS:
        x_raw = ex.get(raw, 0.0)
        m_proc = sum(im.get(p, 0.0) for p in processed if p != raw)
        if x_raw >= GAP_MIN_USD and m_proc >= GAP_MIN_USD:
            gaps.append({"raw": raw, "raw_name": HS_CHAPTERS.get(raw, raw), "processed": [p for p in processed if p != raw],
                         "chain": label, "raw_exports": x_raw, "processed_imports": m_proc})
    gaps.sort(key=lambda g: -min(g["raw_exports"], g["processed_imports"]))
    top_ex = top(ex, tx)
    top3 = sum(t["share"] for t in top_ex[:3])
    return {
        "exports_total": tx, "imports_total": tm, "exports_year": ts.get("exports_year"),
        "imports_year": ts.get("imports_year"), "top_exports": top_ex, "top_imports": top(im, tm),
        "top3_export_share": top3 if top_ex else None, "value_add_gaps": gaps,
    }


def trade_findings(iso3: str, name_ar: str, ts: Dict[str, Any], an: Dict[str, Any]) -> List[Dict[str, Any]]:
    """مقتطفات رسمية بهيكل الصادرات والواردات وفجوات القيمة المضافة."""
    from utils.trade_data import PAGE
    out = []
    rep = ts.get("reporter")
    for key, flow, word in (("top_exports", "X", "صادرات"), ("top_imports", "M", "واردات")):
        rows = an.get(key) or []
        if not rows:
            continue
        year = an.get(f"{'exports' if flow == 'X' else 'imports'}_year")
        total = an.get("exports_total" if flow == "X" else "imports_total") or 0
        out.append({
            "url": PAGE.format(flow=flow, hs="AG2", partner=0, reporter=rep, year=year),
            "official": True, "topic": f"comtrade_{flow}", "year": year,
            "title": f"UN Comtrade — {word} {name_ar} حسب فصول النظام المنسق ({year})",
            "content": (f"إجمالي {word} {name_ar} السلعية في {year} كما تعلنها الدولة: {_usd(total)}. أكبر الفصول: "
                        + "؛ ".join(f"{r['name']} (HS {r['hs']}): {_usd(r['value'])} ({r['share']:.0%})" for r in rows)
                        + "."),
        })
    gaps = an.get("value_add_gaps") or []
    if gaps:
        year = an.get("exports_year")
        out.append({
            "url": PAGE.format(flow="X", hs="AG2", partner=0, reporter=rep, year=year),
            "official": True, "topic": "comtrade_gaps", "year": year,
            "title": f"UN Comtrade — مواد خام تُصدَّر ومنتجاتها المصنعة تُستورد في {name_ar}",
            "content": ("مقارنة صادرات المواد الخام بواردات منتجاتها المصنعة في السنة نفسها (حساب آلي من بيانات Comtrade): "
                        + "؛ ".join(f"{g['chain']}: صادرات {g['raw_name']} {_usd(g['raw_exports'])} مقابل واردات "
                                    f"المنتجات المصنعة {_usd(g['processed_imports'])}" for g in gaps) + "."),
        })
    return out
