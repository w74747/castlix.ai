"""
finance.py — وكيل النمذجة المالية (نسخة مُصحّحة).

ما تغيّر عن النسخة السابقة:
  * لا E2B ولا `python -c '...'`: القالب ثابت ومُختبر ويُبنى محلياً بـ openpyxl (أرخص وأسرع وبلا أخطاء اقتباس).
  * الصيغ مُولَّدة بمراجع صريحة لكل عمود (لا استبدال نصي متسلسل) فلا مراجع دائرية.
  * نموذج حقيقي: إيراد ← EBITDA ← إهلاك ← دين وفوائد ← ضريبة ← رأس مال عامل ← تدفقات حرة،
    مع NPV وIRR وفترة الاسترداد وDSCR ونقطة التعادل وقيمة نهائية.
  * سجل الفرضيات صادق: كل فرضية لها مصدر ومستوى ثقة وتاريخ. ما لم يُوثَّق يُوسم "Low" بوضوح،
    ولا تُنسب أي قيمة إلى مصدر لم تُؤخذ منه.
  * ورقة Sensitivity (سيناريوهات + شبكة سعر×حجم + Tornado) تُحسب بنسخة بايثون مطابقة ومختبرة.
  * ورقة Checks تفحص سلامة النموذج، وSummary تعرض تحذيراً صريحاً ما دامت هناك فرضيات غير موثقة.
"""
from __future__ import annotations

import datetime as _dt
import io
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

import config
from utils.sourcing import MISSING, MISSING_SOURCE
from agents.finance_core import (BREAKEVEN_KEYS, HORIZON, Params, breakeven, failure_conditions, grid_price_volume, reverse_sensitivity, run_model,
                                 tornado)

logger = logging.getLogger("CastlixFinanceAgent")

# ---------------------------------------------------------------------------
# تحويل العملات إلى دولار (ربط رسمي تقريبي)
# ---------------------------------------------------------------------------

PLACEHOLDER_SOURCE = "افتراض افتراضي للنموذج الأولي — لم يُوثَّق بعد"
POLICY_SOURCE = "افتراض هيكلي: قرار تمويلي أو محاسبي يحدده المستثمر، وليس رقماً سوقياً — عدّله في ورقة INPUTS"
STRUCTURAL = ("util_max", "debt_share", "tenor", "dep_life", "terminal_g", "grace")

# ---------------------------------------------------------------------------
# الهوية البصرية (Castlix)
# ---------------------------------------------------------------------------
NAVY, GOLD, GREY, SOFT = "0B192C", "C5A880", "F5F6F8", "FFF8E1"
FONT = "Arial"
F_TITLE = Font(name=FONT, size=14, bold=True, color=NAVY)
F_HDR = Font(name=FONT, size=10, bold=True, color="FFFFFF")
F_BOLD = Font(name=FONT, size=10, bold=True, color="000000")
F_TXT = Font(name=FONT, size=10, color="000000")
F_IN = Font(name=FONT, size=10, color="0000FF")          # مدخلات
F_LINK = Font(name=FONT, size=10, color="008000")        # روابط بين الأوراق
F_NOTE = Font(name=FONT, size=9, italic=True, color="595959")
FILL_HDR = PatternFill("solid", start_color=NAVY)
FILL_GOLD = PatternFill("solid", start_color=GOLD)
FILL_GREY = PatternFill("solid", start_color=GREY)
FILL_KEY = PatternFill("solid", start_color="FFFF00")    # مدخل رئيسي
FILL_WARN = PatternFill("solid", start_color="FDE9E7")
_thin = Side(style="thin", color="D9D9D9")
BORDER = Border(left=_thin, right=_thin, top=_thin, bottom=_thin)

NF_USD = '#,##0;(#,##0);"-"'
NF_PCT = '0.0%;(0.0%);"-"'
NF_NUM = '#,##0.0;(#,##0.0);"-"'
NF_INT = "0"
NF_X = '0.00"x"'
NF_YR = '0.0" سنة"'


# ---------------------------------------------------------------------------
# نموذج الفرضيات
# ---------------------------------------------------------------------------
@dataclass
class Assumption:
    key: str
    id: str
    label: str
    unit: str
    base: float
    down: float
    up: float
    fmt: str                      # usd | pct | num | int
    source: str = PLACEHOLDER_SOURCE
    confidence: str = "Low"       # High | Medium | Low | Policy (افتراض هيكلي يحدده المستثمر)
    date: str = field(default_factory=lambda: _dt.date.today().isoformat())
    key_input: bool = False


ORDER = [
    "capex", "capacity", "util_y1", "util_step", "util_max", "price", "price_growth",
    "var_cost", "fixed_opex", "inflation", "wacc", "debt_share", "interest", "tenor",
    "tax", "dep_life", "nwc_pct", "terminal_g", "grace"
]
FIRST_ROW = 8
ROW = {k: FIRST_ROW + i for i, k in enumerate(ORDER)}
LAST_ROW = FIRST_ROW + len(ORDER) - 1


def A(key: str) -> str:
    """مرجع القيمة الفعّالة (عمود Active) لفرضية ما."""
    return f"Assumptions!$G${ROW[key]}"


def parse_capital(text: Optional[str]) -> Tuple[Optional[float], str]:
    """
    يستخرج رأس المال بالدولار من نص حر. يعيد (القيمة أو None، ملاحظة المصدر).
    يدعم: أرقام عربية/هندية، فواصل، مليون/ألف/M/K، دولار/ريال عماني/ريال سعودي/درهم.
    """
    if not text:
        return None, "لم يُحدَّد رأس المال"
    t = text.strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٬٫،", "0123456789,.,"))
    low = t.lower()
    if any(w in low for w in ("ابحث", "لا أعلم", "لا اعلم", "search", "تقدير", "غير محدد", "آلي", "estimate")):
        return None, "طُلب من النظام تقدير رأس المال"
    m = re.search(r"(\d[\d,]*\.?\d*)", t)
    if not m:
        return None, "لم يُفهم رقم رأس المال"
    num = float(m.group(1).replace(",", ""))
    if re.search(r"مليار|billion|\bb\b", low):
        num *= 1e9
    elif re.search(r"مليون|million|\bm\b|\dm\b", low):
        num *= 1e6
    elif re.search(r"ألف|الف|\bk\b|\dk\b|thousand", low):
        num *= 1e3
    from utils import fx
    ccy, ambiguous = fx.detect(low)
    note = ccy + (" (افتُرض من اسم عملة ملتبس — تأكد)" if ambiguous else "")
    if ccy == "USD":
        usd, note = num, "دولار"
    else:
        got = fx.to_usd(num, ccy)
        if not got:
            return None, f"لا يتوفر سعر صرف موثق لعملة {ccy}؛ أدخل رأس المال بالدولار"
        usd, src = got
        note = f"{note}، سعر الصرف: {src}"
    return usd, f"مدخل المستخدم: «{text.strip()}» ({note}) ← {usd:,.0f} دولار"


def default_assumptions(
    capex_usd: Optional[float], 
    capex_note: str,
    overrides: Optional[Dict[str, Dict[str, Any]]] = None
) -> List[Assumption]:
    """
    فرضيات أولية مُقاسة على رأس المال. كلها placeholders بثقة Low، عدا رأس المال إن أدخله المستخدم.
    """
    overrides = overrides or {}
    user_capex = capex_usd is not None and capex_usd > 0
    # الحجم المرجعي للافتراضات: رأس مال العميل، ثم تقدير وكيل الفرضيات، ثم 500 ألف دولار
    C = float(capex_usd) if user_capex else float((overrides.get("capex") or {}).get("base") or 500_000.0)
    price = float((overrides.get("price") or {}).get("base") or 100.0)
    capacity = round(1.2 * C / price, -1) or 10.0
    lib = [
        Assumption("capex", "CAP-01", "إجمالي النفقات الرأسمالية (CapEx) — تُصرف في السنة 0", "USD",
                   C, C * 1.20, C * 0.90, "usd",
                   source=capex_note if user_capex else f"{PLACEHOLDER_SOURCE} (500,000 دولار)",
                   confidence="Medium" if user_capex else "Low", key_input=True),
        Assumption("capacity", "REV-01", "الطاقة الإنتاجية السنوية عند 100% استغلال", "وحدة/سنة",
                   capacity, capacity, capacity, "usd"),
        Assumption("util_y1", "REV-02", "استغلال الطاقة في السنة 1", "%", 0.55, 0.45, 0.65, "pct", key_input=True),
        Assumption("util_step", "REV-03", "الزيادة السنوية في الاستغلال", "نقطة مئوية", 0.10, 0.07, 0.12, "pct"),
        Assumption("util_max", "REV-04", "سقف الاستغلال", "%", 0.90, 0.80, 0.95, "pct"),
        Assumption("price", "REV-05", "سعر بيع الوحدة (السنة 1)", "USD/وحدة", price, price * 0.90, price * 1.08, "num", key_input=True),
        Assumption("price_growth", "MAC-01", "نمو السعر السنوي", "%", 0.02, 0.01, 0.03, "pct"),
        Assumption("var_cost", "OPX-01", "التكلفة المتغيرة للوحدة (السنة 1)", "USD/وحدة", 55.0, 60.0, 52.0, "num", key_input=True),
        Assumption("fixed_opex", "OPX-02", "المصروفات التشغيلية الثابتة (السنة 1)", "USD/سنة",
                   0.12 * C, 0.132 * C, 0.11 * C, "usd"),
        Assumption("inflation", "MAC-02", "تضخم التكاليف السنوي", "%", 0.03, 0.045, 0.025, "pct"),
        Assumption("wacc", "FIN-01", "معدل الخصم (WACC)", "%", 0.10, 0.12, 0.09, "pct", key_input=True),
        Assumption("debt_share", "FIN-02", "نسبة التمويل بالدين من CapEx", "%", 0.50, 0.50, 0.50, "pct"),
        Assumption("interest", "FIN-03", "سعر الفائدة على الدين", "%", 0.07, 0.085, 0.065, "pct"),
        Assumption("tenor", "FIN-04", "مدة سداد الدين (أقساط أصل متساوية)", "سنة", 5, 5, 5, "int"),
        Assumption("tax", "FIN-05", "معدل ضريبة الدخل (تحقق من الشريحة المنطبقة)", "%", 0.15, 0.15, 0.15, "pct"),
        Assumption("dep_life", "FIN-06", "العمر الإنتاجي للإهلاك (قسط ثابت)", "سنة", 10, 10, 10, "int"),
        Assumption("nwc_pct", "FIN-07", "رأس المال العامل كنسبة من الإيراد", "%", 0.10, 0.12, 0.08, "pct"),
        Assumption("terminal_g", "FIN-08", "نمو القيمة النهائية (Gordon)", "%", 0.02, 0.01, 0.025, "pct"),
        Assumption("grace", "FIN-09", "فترة السماح قبل سداد أصل الدين (فوائد فقط)", "سنة", 1, 1, 1, "int"),
    ]
    by_key = {a.key: a for a in lib}
    # افتراضات هيكلية: قرارات تمويلية أو محاسبية يحددها المستثمر، لا أرقام سوقية تُوثَّق بمصدر،
    # فلا تُحسب «غير موثقة» ولا تدخل في نسبة التوثيق (ما لم يأتِ لها رقم من البحث أو العميل)
    for key in STRUCTURAL:
        if key not in overrides and key in by_key:
            by_key[key].confidence = "Policy"
            by_key[key].source = POLICY_SOURCE
    for key, ov in overrides.items():
        a = by_key.get(key)
        if not a:
            logger.warning("override لمفتاح غير معروف: %s", key)
            continue
        for fld in ("base", "down", "up", "source", "confidence", "date", "unit"):
            if fld in ov:
                setattr(a, fld, ov[fld])
        if "base" in ov and "down" not in ov:
            a.down = a.up = ov["base"]
    # وضع الصرامة: ما بقي بلا مصدر يوسم «غير متوفر» صراحة (القيمة مرجعية للحساب فقط، لا تقدير)
    if config.STRICT_SOURCING:
        for a in lib:
            if a.source.startswith(PLACEHOLDER_SOURCE):
                a.source = MISSING_SOURCE
    return lib


def missing_thresholds(items: List[Assumption]) -> List[Dict[str, Any]]:
    """حد الجدوى لكل رقم «غير متوفر» يحرّك النتيجة: القيمة التي يجب أن يبلغها ليكون صافي القيمة الحالية موجباً.
    يُلحق نصه بمصدر الفرضية فيظهر في الإكسيل وملف PDF والأسئلة."""
    p = params_for(items, "base")
    out: List[Dict[str, Any]] = []
    for a in items:
        if a.key not in BREAKEVEN_KEYS or not a.source.startswith(MISSING):
            continue
        r = breakeven(p, a.key)
        unit = a.unit.replace("USD", "دولار")
        if r["status"] == "threshold":
            v = r["value"]
            val = f"{v:.1%}" if a.fmt == "pct" else (f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.2f}")
            sign = "لا يقل عن" if r["better"] == "higher" else "لا يزيد على"
            r["text"] = f"حد الجدوى: يكون صافي القيمة الحالية موجباً إذا كان {a.label} {sign} {val} {'' if a.fmt == 'pct' else unit}".strip()
        elif r["status"] == "always":
            r["text"] = f"حد الجدوى: صافي القيمة الحالية موجب مهما كانت قيمة {a.label} في النطاق المعقول"
        else:
            r["text"] = f"حد الجدوى: لا يصبح صافي القيمة الحالية موجباً بتغيير {a.label} وحده"
        r["label"] = a.label
        a.source = f"{a.source} | {r['text']}"
        out.append(r)
    return out


def params_for(assumptions: List[Assumption], scenario: str = "base") -> Params:
    pick = {"base": "base", "down": "down", "up": "up"}[scenario]
    v = {a.key: getattr(a, pick) for a in assumptions}
    return Params(
        capex=v["capex"], capacity=v["capacity"], util_y1=v["util_y1"], util_step=v["util_step"],
        util_max=v["util_max"], price=v["price"], price_growth=v["price_growth"],
        var_cost=v["var_cost"], fixed_opex=v["fixed_opex"], inflation=v["inflation"],
        wacc=v["wacc"], debt_share=v["debt_share"], interest=v["interest"], tenor=int(v["tenor"]),
        tax=v["tax"], dep_life=int(v["dep_life"]), nwc_pct=v["nwc_pct"], terminal_g=v["terminal_g"],
        grace=int(v["grace"]),
    )


# ---------------------------------------------------------------------------
# مساعدات التنسيق
# ---------------------------------------------------------------------------
def _hdr(ws, row: int, values: List[str], start_col: int = 1) -> None:
    for i, v in enumerate(values):
        c = ws.cell(row=row, column=start_col + i, value=v)
        c.font, c.fill, c.border = F_HDR, FILL_HDR, BORDER
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _fmt_for(kind: str) -> str:
    return {"usd": NF_USD, "pct": NF_PCT, "num": NF_NUM, "int": NF_INT}[kind]


def _put(ws, ref: str, value, font=F_TXT, fmt: Optional[str] = None, fill=None, bold=False,
         align: Optional[str] = None, border=True):
    c = ws[ref]
    c.value = value
    c.font = Font(name=font.name, size=font.size, bold=bold or font.bold, italic=font.italic, color=font.color)
    if fmt:
        c.number_format = fmt
    if fill:
        c.fill = fill
    if border:
        c.border = BORDER
    if align:
        c.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True)
    return c


# ---------------------------------------------------------------------------
# بناء الأوراق
# ---------------------------------------------------------------------------
def _sheet_assumptions(wb: Workbook, items: List[Assumption], project: str) -> None:
    ws = wb.active
    ws.title = "Assumptions"
    ws.sheet_view.rightToLeft = True
    ws["A1"].value = "CASTLIX | سجل الفرضيات ومحرك السيناريوهات"
    ws["A1"].font = F_TITLE
    ws["A2"].value = f"المشروع: {project}"
    ws["A2"].font = F_NOTE

    _put(ws, "B3", "السيناريو النشط (Active Case):", F_BOLD)
    _put(ws, "C3", "=INPUTS!$C$4", F_LINK, fill=FILL_GOLD, bold=True, align="center")
    _put(ws, "B4", "مؤشر السيناريو (Case ID):", F_BOLD)
    _put(ws, "C4", '=IF(C3="Base",1,IF(C3="Downside",2,IF(C3="Upside",3,1)))', F_TXT, align="center")
    ws["D3"].value = "← يُختار السيناريو من ورقة INPUTS؛ يتحدث النموذج بالكامل."
    ws["D3"].font = F_NOTE
    ws["A5"].value = ("دليل الألوان: أزرق = مدخل يُعدَّل · أسود = صيغة · أخضر = ربط بين أوراق · "
                      "أصفر = مدخل رئيسي. الثقة Low = لم تُوثَّق بعد.")
    ws["A5"].font = F_NOTE

    _hdr(ws, 7, ["ID", "الفرضية", "الوحدة", "Base", "Downside", "Upside", "Active", "المصدر / سلسلة التدقيق",
                 "الثقة", "التاريخ"])
    for a in items:
        r = ROW[a.key]
        fmt = _fmt_for(a.fmt)
        _put(ws, f"A{r}", a.id, F_TXT)
        _put(ws, f"B{r}", a.label, F_TXT)
        _put(ws, f"C{r}", a.unit, F_TXT, align="center")
        # الأساس يُقرأ من ورقة INPUTS؛ المتشائم والمتفائل يتحركان معه بالفارق نفسه (نقاط للنسب، ونسبة لغيرها)
        _put(ws, f"D{r}", f"=INPUTS!D{r}", F_LINK, fmt)
        for col, val in (("E", a.down), ("F", a.up)):
            _put(ws, f"{col}{r}", _linked(r, a, val), F_TXT, fmt)
        _put(ws, f"G{r}", f"=CHOOSE($C$4,D{r},E{r},F{r})", F_BOLD, fmt, fill=FILL_GREY)
        _put(ws, f"H{r}", a.source, F_NOTE)
        _put(ws, f"I{r}", a.confidence, F_IN, align="center")
        _put(ws, f"J{r}", a.date, F_NOTE, align="center")
    dv2 = DataValidation(type="list", formula1='"High,Medium,Low,Policy"', allow_blank=False)
    ws.add_data_validation(dv2)
    dv2.add(f"I{FIRST_ROW}:I{LAST_ROW}")
    ws.conditional_formatting.add(f"I{FIRST_ROW}:I{LAST_ROW}",
                                  CellIsRule(operator="equal", formula=['"Low"'], fill=FILL_WARN))
    for col, w in zip("ABCDEFGHIJ", (10, 52, 14, 14, 14, 14, 14, 58, 10, 12)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "D8"


def _linked(r: int, a: Assumption, val: float) -> Any:
    """صيغة المتشائم/المتفائل بدلالة الأساس: تعطي القيمة الأصلية نفسها ما لم يعدّل العميل الأساس."""
    if val == a.base:
        return f"=D{r}"
    if a.fmt in ("pct", "int") or not a.base:
        diff = val - a.base
        return f"=D{r}{'+' if diff >= 0 else '-'}{abs(diff)!r}"
    return f"=D{r}*{val / a.base!r}"


def _sheet_inputs(wb: Workbook, items: List[Assumption], project: str,
                  failure: Optional[List[Dict[str, Any]]] = None) -> None:
    """ورقة INPUTS: كل الافتراضات في مكان واحد ليعدّلها العميل بنفسه، مع النتائج الحية وشروط الفشل."""
    ws = wb.create_sheet("INPUTS", 0)
    ws.sheet_view.rightToLeft = True
    ws["A1"].value = "CASTLIX | المدخلات — عدّل الخانات الزرقاء فقط"
    ws["A1"].font = F_TITLE
    ws["A2"].value = f"المشروع: {project}"
    ws["A2"].font = F_NOTE
    ws["A3"].value = ("كل افتراضات النموذج هنا. غيّر قيمة «الأساس» وتتحدث بقية الأوراق تلقائياً، ويتحرك المتشائم والمتفائل "
                      "معها بالفارق نفسه. ورقة Sensitivity وشروط الفشل أدناه محسوبة وقت إصدار الملف ولا تتحدث.")
    ws["A3"].font = F_NOTE
    _put(ws, "B4", "السيناريو النشط:", F_BOLD)
    _put(ws, "C4", "Base", F_IN, fill=FILL_GOLD, bold=True, align="center")
    dv = DataValidation(type="list", formula1='"Base,Downside,Upside"', allow_blank=False)
    dv.error, dv.errorTitle = "اختر Base أو Downside أو Upside", "قيمة غير صالحة"
    ws.add_data_validation(dv)
    dv.add("C4")
    ws["D4"].value = "← اختر Base أو Downside أو Upside"
    ws["D4"].font = F_NOTE

    _hdr(ws, 7, ["ID", "الافتراض", "الوحدة", "الأساس (عدّل هنا)", "الثقة", "المصدر"])
    for a in items:
        r = ROW[a.key]
        _put(ws, f"A{r}", a.id, F_TXT)
        _put(ws, f"B{r}", a.label, F_TXT)
        _put(ws, f"C{r}", a.unit, F_TXT, align="center")
        _put(ws, f"D{r}", a.base, F_IN, _fmt_for(a.fmt), fill=FILL_KEY if a.key_input else None)
        _put(ws, f"E{r}", f"=Assumptions!I{r}", F_LINK, align="center")
        _put(ws, f"F{r}", a.source, F_NOTE)
    ws.conditional_formatting.add(f"E{FIRST_ROW}:E{LAST_ROW}",
                                  CellIsRule(operator="equal", formula=['"Low"'], fill=FILL_WARN))

    # النتائج الحية بجوار المدخلات
    _hdr(ws, 7, ["النتيجة (تتحدث فوراً)", "القيمة"], start_col=8)
    live = [("صافي القيمة الحالية (شاملاً القيمة النهائية)", "=Summary!B6", NF_USD),
            ("صافي القيمة الحالية (5 سنوات فقط)", "=Summary!B5", NF_USD),
            ("معدل العائد الداخلي للمشروع", "=Summary!B8", NF_PCT),
            ("فترة الاسترداد (سنة)", "=Summary!B10", "0.0"),
            ("أدنى تغطية لخدمة الدين", "=Summary!B11", NF_X),
            ("استغلال التعادل التشغيلي", "=Summary!B15", NF_PCT),
            ("فحوصات السلامة", "=Summary!B18", None),
            ("الإشارة الأولية", "=Summary!B19", None)]
    for i, (label, f, fmt) in enumerate(live, start=FIRST_ROW):
        _put(ws, f"H{i}", label, F_TXT)
        _put(ws, f"I{i}", f, F_LINK, fmt, align="center")
    ws.conditional_formatting.add(f"I{FIRST_ROW}:I{FIRST_ROW + 1}",
                                  CellIsRule(operator="lessThan", formula=["0"], fill=FILL_WARN))

    if failure:
        r0 = LAST_ROW + 3
        ws[f"A{r0}"].value = "شروط فشل المشروع (متى تنقلب المؤشرات إلى سلبية) — محسوبة بفرضيات الأساس وقت الإصدار"
        ws[f"A{r0}"].font = F_BOLD
        sev = {"high": "مرتفع", "medium": "متوسط", "low": "منخفض"}
        _hdr(ws, r0 + 1, ["#", "الشرط", "", "", "القرب"])
        ws.merge_cells(f"B{r0 + 1}:D{r0 + 1}")
        for i, c in enumerate(failure, 1):
            rr = r0 + 1 + i
            _put(ws, f"A{rr}", i, F_TXT, NF_INT, align="center")
            ws.merge_cells(f"B{rr}:D{rr}")
            _put(ws, f"B{rr}", c["text"], F_TXT)
            ws[f"B{rr}"].alignment = Alignment(wrap_text=True, vertical="center", horizontal="right")
            ws.row_dimensions[rr].height = 30
            _put(ws, f"E{rr}", sev.get(c.get("severity"), ""), F_BOLD, align="center",
                 fill=FILL_WARN if c.get("severity") == "high" else None)
    for col, w in zip("ABCDEFGHI", (10, 46, 14, 18, 10, 52, 3, 40, 18)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "D8"


YEAR_COLS = ["C", "D", "E", "F", "G", "H"]  # السنة 0..5
R = dict(util=6, vol=7, price=8, rev=9, vcu=10, varc=11, fixed=12, ebitda=13, margin=14, dep=15, ebit=16,
         d_open=17, repay=18, d_close=19, interest=20, ebt=21, tax=22, ni=23, nwc=24, dnwc=25, capex=26,
         utax=27, fcf=28, tv=29, fcf_tv=30, df=31, pv=32, pv_tv=33, cum=34, pb=35, cfads=36, ds=37,
         dscr=38, eq=39)

LABELS = {
    "util": ("استغلال الطاقة", "%"), "vol": ("حجم المبيعات", "وحدة"), "price": ("سعر الوحدة", "USD"),
    "rev": ("الإيرادات", "USD"), "vcu": ("التكلفة المتغيرة للوحدة", "USD"), "varc": ("التكاليف المتغيرة", "USD"),
    "fixed": ("المصروفات الثابتة", "USD"), "ebitda": ("EBITDA", "USD"), "margin": ("هامش EBITDA", "%"),
    "dep": ("الإهلاك", "USD"), "ebit": ("EBIT", "USD"), "d_open": ("الدين — رصيد أول المدة", "USD"),
    "repay": ("سداد أصل الدين", "USD"), "d_close": ("الدين — رصيد آخر المدة", "USD"),
    "interest": ("الفوائد", "USD"), "ebt": ("الربح قبل الضريبة", "USD"), "tax": ("الضريبة (بعد الفوائد)", "USD"),
    "ni": ("صافي الربح", "USD"), "nwc": ("رأس المال العامل (رصيد)", "USD"),
    "dnwc": ("التغير في رأس المال العامل", "USD"), "capex": ("النفقات الرأسمالية", "USD"),
    "utax": ("الضريبة على EBIT (غير مرفّعة)", "USD"), "fcf": ("التدفق الحر للمشروع (Unlevered FCF)", "USD"),
    "tv": ("القيمة النهائية (Gordon)", "USD"), "fcf_tv": ("التدفق الحر شاملاً القيمة النهائية", "USD"),
    "df": ("معامل الخصم", "x"), "pv": ("القيمة الحالية للتدفق", "USD"), "pv_tv": ("القيمة الحالية للقيمة النهائية", "USD"),
    "cum": ("التدفق التراكمي", "USD"), "pb": ("مساعد: جزء سنة الاسترداد", "سنة"),
    "cfads": ("التدفق المتاح لخدمة الدين (CFADS)", "USD"), "ds": ("خدمة الدين (فوائد + أصل)", "USD"),
    "dscr": ("نسبة تغطية خدمة الدين (DSCR)", "x"), "eq": ("التدفق لحملة الأسهم", "USD"),
}
ROW_FMT = {"util": NF_PCT, "vol": NF_USD, "price": NF_NUM, "vcu": NF_NUM, "margin": NF_PCT, "df": "0.0000",
           "dscr": NF_X, "pb": "0.00"}
BOLD_ROWS = {"rev", "ebitda", "ebit", "ni", "fcf", "fcf_tv", "cfads", "eq", "dscr"}


def _sheet_model(wb: Workbook) -> None:
    ws = wb.create_sheet("Model")
    ws.sheet_view.rightToLeft = True
    ws["A1"].value = "النموذج المالي — خمس سنوات تشغيل (USD)"
    ws["A1"].font = F_TITLE
    ws["A2"].value = '=Assumptions!C3&" — السيناريو النشط"'
    ws["A2"].font = F_NOTE
    _hdr(ws, 4, ["البند", "الوحدة"] + ["السنة 0"] + [f"السنة {i}" for i in range(1, HORIZON + 1)])
    _put(ws, "A5", "فهرس السنة", F_NOTE)
    for i, col in enumerate(YEAR_COLS):
        _put(ws, f"{col}5", i, F_NOTE, NF_INT, align="center")

    for key, row in R.items():
        label, unit = LABELS[key]
        _put(ws, f"A{row}", label, F_BOLD if key in BOLD_ROWS else F_TXT)
        _put(ws, f"B{row}", unit, F_NOTE, align="center")

    for i, col in enumerate(YEAR_COLS):
        prev = YEAR_COLS[i - 1] if i > 0 else None
        t = f"{col}$5"
        g = {}
        if i == 0:
            g["capex"] = f"={A('capex')}"
            g["d_close"] = f"={A('capex')}*{A('debt_share')}"
            # رأس المال العامل للسنة 1 يُموَّل في السنة 0 (قبل البيع) ضمن الاستثمار الأولي
            g["nwc"] = f"={YEAR_COLS[1]}{R['rev']}*{A('nwc_pct')}"
            g["dnwc"] = f"={col}{R['nwc']}"
            g["fcf"] = f"=-{col}{R['capex']}-{col}{R['dnwc']}"
            g["tv"] = 0
            g["eq"] = f"=-{col}{R['capex']}-{col}{R['dnwc']}+{col}{R['d_close']}"
            g["cum"] = f"={col}{R['fcf']}"
        else:
            g["util"] = f"=MIN({A('util_max')},{A('util_y1')}+({t}-1)*{A('util_step')})"
            g["vol"] = f"={A('capacity')}*{col}{R['util']}"
            g["price"] = f"={A('price')}*(1+{A('price_growth')})^({t}-1)"
            g["rev"] = f"={col}{R['vol']}*{col}{R['price']}"
            g["vcu"] = f"={A('var_cost')}*(1+{A('inflation')})^({t}-1)"
            g["varc"] = f"={col}{R['vol']}*{col}{R['vcu']}"
            g["fixed"] = f"={A('fixed_opex')}*(1+{A('inflation')})^({t}-1)"
            g["ebitda"] = f"={col}{R['rev']}-{col}{R['varc']}-{col}{R['fixed']}"
            g["margin"] = f"=IF({col}{R['rev']}=0,0,{col}{R['ebitda']}/{col}{R['rev']})"
            g["dep"] = f"=IF({t}<={A('dep_life')},{A('capex')}/{A('dep_life')},0)"
            g["ebit"] = f"={col}{R['ebitda']}-{col}{R['dep']}"
            g["d_open"] = f"={prev}{R['d_close']}"
            g["repay"] = (f"=IF(AND({t}>{A('grace')},{t}<={A('grace')}+{A('tenor')}),"
                          f"MIN({col}{R['d_open']},$C${R['d_close']}/{A('tenor')}),0)")
            g["d_close"] = f"={col}{R['d_open']}-{col}{R['repay']}"
            g["interest"] = f"={col}{R['d_open']}*{A('interest')}"
            g["ebt"] = f"={col}{R['ebit']}-{col}{R['interest']}"
            g["tax"] = f"=MAX(0,{col}{R['ebt']})*{A('tax')}"
            g["ni"] = f"={col}{R['ebt']}-{col}{R['tax']}"
            g["nwc"] = f"={col}{R['rev']}*{A('nwc_pct')}"
            g["dnwc"] = f"={col}{R['nwc']}-{prev}{R['nwc']}"
            g["capex"] = 0
            g["utax"] = f"=MAX(0,{col}{R['ebit']})*{A('tax')}"
            g["fcf"] = f"={col}{R['ebitda']}-{col}{R['utax']}-{col}{R['dnwc']}-{col}{R['capex']}"
            g["tv"] = (f"=IF({A('wacc')}>{A('terminal_g')},MAX(0,{col}{R['fcf']}*(1+{A('terminal_g')})"
                       f"/({A('wacc')}-{A('terminal_g')})),0)") if i == HORIZON else 0
            g["cum"] = f"={prev}{R['cum']}+{col}{R['fcf']}"
            g["pb"] = (f"=IF(AND({prev}{R['cum']}<0,{col}{R['cum']}>=0),({t}-1)+(-{prev}{R['cum']})/{col}{R['fcf']},0)")
            g["cfads"] = f"={col}{R['ebitda']}-{col}{R['tax']}-{col}{R['dnwc']}"
            g["ds"] = f"={col}{R['interest']}+{col}{R['repay']}"
            g["dscr"] = f'=IF({col}{R["ds"]}=0,"-",{col}{R["cfads"]}/{col}{R["ds"]})'
            g["eq"] = f"={col}{R['cfads']}-{col}{R['interest']}-{col}{R['repay']}"
        g["fcf_tv"] = f"={col}{R['fcf']}+{col}{R['tv']}"
        g["df"] = f"=1/(1+{A('wacc')})^{t}"
        g["pv"] = f"={col}{R['fcf']}*{col}{R['df']}"
        g["pv_tv"] = f"={col}{R['tv']}*{col}{R['df']}"

        for key, val in g.items():
            ref = f"{col}{R[key]}"
            is_link = isinstance(val, str) and re.fullmatch(r"=Assumptions!\$G\$\d+", val) is not None
            _put(ws, ref, val, F_LINK if is_link else F_TXT, ROW_FMT.get(key, NF_USD),
                 bold=key in BOLD_ROWS, align="right")

    for key in ("ebitda", "fcf", "eq"):
        for col in ["A", "B"] + YEAR_COLS:
            ws[f"{col}{R[key]}"].fill = FILL_GREY
    ws.column_dimensions["A"].width = 44
    ws.column_dimensions["B"].width = 9
    for col in YEAR_COLS:
        ws.column_dimensions[col].width = 15
    ws.freeze_panes = "C6"


def _sheet_checks(wb: Workbook) -> None:
    ws = wb.create_sheet("Checks")
    ws.sheet_view.rightToLeft = True
    ws["A1"].value = "فحوصات سلامة النموذج"
    ws["A1"].font = F_TITLE
    _hdr(ws, 3, ["الفحص", "النتيجة"])
    last_col = YEAR_COLS[-1]
    checks = [
        ("النفقات الرأسمالية > 0", f'=IF({A("capex")}>0,"OK","CHECK")'),
        ("الاستغلال بين 0 و100% في كل السنوات",
         f'=IF(AND(MAX(Model!D{R["util"]}:{last_col}{R["util"]})<=1,MIN(Model!D{R["util"]}:{last_col}{R["util"]})>=0),"OK","CHECK")'),
        ("سعر الوحدة أعلى من التكلفة المتغيرة للوحدة في كل سنة",
         f'=IF(SUMPRODUCT(--(Model!D{R["price"]}:{last_col}{R["price"]}<=Model!D{R["vcu"]}:{last_col}{R["vcu"]}))=0,"OK","CHECK")'),
        ("معدل الخصم أكبر من نمو القيمة النهائية", f'=IF({A("wacc")}>{A("terminal_g")},"OK","CHECK")'),
        ("نسبة الدين بين 0 و100%", f'=IF(AND({A("debt_share")}>=0,{A("debt_share")}<=1),"OK","CHECK")'),
        ("مدة السداد والإهلاك ≥ 1 سنة", f'=IF(AND({A("tenor")}>=1,{A("dep_life")}>=1),"OK","CHECK")'),
        ("الدين لا يصبح سالباً", f'=IF(MIN(Model!C{R["d_close"]}:{last_col}{R["d_close"]})>=-0.5,"OK","CHECK")'),
        ("الدين مسدد بالكامل خلال الأفق إن كانت المدة ≤ 5",
         f'=IF({A("grace")}+{A("tenor")}<={HORIZON},IF(ABS(Model!{last_col}{R["d_close"]})<0.5,"OK","CHECK"),"OK")'),
        ("خلو الأوراق من أخطاء الصيغ", f'=IF(SUMPRODUCT(--ISERROR(Model!C6:{last_col}{R["eq"]}))=0,"OK","CHECK")'),
    ]
    for i, (label, f) in enumerate(checks, start=4):
        _put(ws, f"A{i}", label, F_TXT)
        _put(ws, f"B{i}", f, F_BOLD, align="center")
    end = 3 + len(checks)
    ws.conditional_formatting.add(f"B4:B{end}", CellIsRule(operator="equal", formula=['"CHECK"'], fill=FILL_WARN))
    _put(ws, f"A{end + 2}", "الحالة العامة", F_BOLD)
    _put(ws, f"B{end + 2}", f'=IF(COUNTIF(B4:B{end},"CHECK")=0,"ALL OK","CHECK ("&COUNTIF(B4:B{end},"CHECK")&")")',
         F_BOLD, fill=FILL_GOLD, align="center")
    ws.column_dimensions["A"].width = 62
    ws.column_dimensions["B"].width = 16
    wb._castlix_overall = f"Checks!$B${end + 2}"  # type: ignore[attr-defined]


def _sheet_summary(wb: Workbook, project: str, location: str, capital_note: str) -> None:
    ws = wb.create_sheet("Summary", 0)
    ws.sheet_view.rightToLeft = True
    last = YEAR_COLS[-1]
    ws["A1"].value = "CASTLIX | ملخص البيانات المالية المبدئية"
    ws["A1"].font = F_TITLE
    ws["A2"].value = f"المشروع: {project}  |  الموقع: {location}"
    ws["A2"].font = F_NOTE
    rng = f"Assumptions!$I${FIRST_ROW}:$I${LAST_ROW}"
    total = f'(COUNTA({rng})-COUNTIF({rng},"Policy"))'   # الافتراضات الهيكلية لا تُعد فرضيات سوقية
    ws.merge_cells("A3:C3")
    _put(ws, "A3",
         f'=IF(B20>0,"⚠ نموذج أولي: "&B20&" من "&{total}&" فرضية سوقية غير موثقة — لا يُستخدم للتمويل أو القرار قبل توثيقها",'
         f'"✔ جميع الفرضيات موثقة بمستوى ثقة Medium أو أعلى")',
         F_BOLD, fill=FILL_WARN, border=False)
    ws.row_dimensions[3].height = 32
    ws["A3"].alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")

    _hdr(ws, 4, ["المؤشر", "القيمة", "ملاحظة"])
    rows = [
        (5, "صافي القيمة الحالية NPV — 5 سنوات بدون قيمة نهائية", f"=SUM(Model!C{R['pv']}:{last}{R['pv']})", NF_USD, "مجموع التدفقات المخصومة"),
        (6, "صافي القيمة الحالية NPV — شاملاً القيمة النهائية", f"=B5+SUM(Model!C{R['pv_tv']}:{last}{R['pv_tv']})", NF_USD, "Gordon على تدفق السنة 5"),
        (7, "IRR المشروع — 5 سنوات بدون قيمة نهائية", f'=IFERROR(IRR(Model!C{R["fcf"]}:{last}{R["fcf"]}),"n/a")', NF_PCT, "n/a = لا يوجد تغيّر إشارة"),
        (8, "IRR المشروع — شاملاً القيمة النهائية", f'=IFERROR(IRR(Model!C{R["fcf_tv"]}:{last}{R["fcf_tv"]}),"n/a")', NF_PCT, "قارنه بمعدل الخصم"),
        (9, "IRR حملة الأسهم", f'=IFERROR(IRR(Model!C{R["eq"]}:{last}{R["eq"]}),"n/a")', NF_PCT, "بعد الدين والفوائد"),
        (10, "فترة الاسترداد (سنة)",
         f'=IF(SUM(Model!D{R["pb"]}:{last}{R["pb"]})>0,SUM(Model!D{R["pb"]}:{last}{R["pb"]}),'
         f'IF(AND(Model!{last}{R["fcf"]}>0,Model!{last}{R["cum"]}<0,{HORIZON}-Model!{last}{R["cum"]}/Model!{last}{R["fcf"]}<=30),'
         f'{HORIZON}-Model!{last}{R["cum"]}/Model!{last}{R["fcf"]},"> 30"))', "0.0",
         f"بدون قيمة نهائية؛ ما بعد السنة {HORIZON} تقدير بامتداد تدفق السنة {HORIZON} ثابتاً"),
        (11, "أدنى DSCR", f'=IF(COUNT(Model!D{R["dscr"]}:{last}{R["dscr"]})=0,"n/a",MIN(Model!D{R["dscr"]}:{last}{R["dscr"]}))', NF_X, "البنوك تطلب عادة ≥ 1.2–1.3x"),
        (12, "متوسط DSCR", f'=IF(COUNT(Model!D{R["dscr"]}:{last}{R["dscr"]})=0,"n/a",AVERAGE(Model!D{R["dscr"]}:{last}{R["dscr"]}))', NF_X, ""),
        (13, "هامش EBITDA — السنة 3", f"=Model!F{R['margin']}", NF_PCT, ""),
        (14, "إجمالي النفقات الرأسمالية", f"={A('capex')}", NF_USD, capital_note),
        (15, "الاستغلال اللازم لتعادل EBITDA (أسعار السنة 1)",
         f'=IF({A("price")}>{A("var_cost")},{A("fixed_opex")}/(({A("price")}-{A("var_cost")})*{A("capacity")}),"n/a")', NF_PCT, "نقطة تعادل تشغيلية"),
        (16, "معدل الخصم المستخدم", f"={A('wacc')}", NF_PCT, ""),
        (17, "السيناريو النشط", "=Assumptions!C3", None, "غيّره من ورقة INPUTS"),
        (18, "حالة فحوصات السلامة", f"={wb._castlix_overall}", None, "راجع ورقة Checks"),  # type: ignore[attr-defined]
        (19, "الإشارة الأولية",
         '=IF(B20>0,"غير قابلة للحكم — توثيق ناقص",IF(NOT(ISNUMBER(B8)),"تحتاج مراجعة",'
         'IF(AND(B6>0,B8>B16,IF(ISNUMBER(B11),B11>=1.25,TRUE)),"إيجابية مبدئياً","تحتاج مراجعة")))', None, "لا تُعتمد دون مراجعة بشرية"),
        (20, "عدد الفرضيات غير الموثقة (Low)", f'=COUNTIF({rng},"Low")', NF_INT, ""),
        (21, "إجمالي الاحتياج التمويلي (CapEx + رأس المال العامل الأولي)",
         f"={A('capex')}+Model!C{R['nwc']}", NF_USD, "رأس المال العامل للسنة 1 يُموَّل قبل بدء البيع"),
    ]
    for r, label, formula, fmt, note in rows:
        is_link = isinstance(formula, str) and re.fullmatch(r"=(Assumptions|Checks)![\$A-Z0-9]+", formula) is not None
        _put(ws, f"A{r}", label, F_TXT)
        _put(ws, f"B{r}", formula, F_LINK if is_link else F_BOLD, fmt, align="center")
        _put(ws, f"C{r}", note, F_NOTE)
    ws["B6"].fill = FILL_GOLD
    ws["B8"].fill = FILL_GOLD
    ws["B19"].fill = FILL_GOLD

    notes = [
        "حدود النموذج (للقارئ المتخصص):",
        "• تدفقات سنوية؛ الإنفاق الرأسمالي ورأس المال العامل للسنة 1 في السنة 0؛ سداد الدين يبدأ بعد فترة السماح (FIN-09)؛ لا ترحيل خسائر ضريبية.",
        "• القيمة النهائية بطريقة Gordon ولا تقل عن صفر (خيار إيقاف المشروع)، وتشكّل غالباً نسبة كبيرة من NPV — اقرأ NPV بدونها أيضاً.",
        "• ورقة Sensitivity قيم ثابتة محسوبة بنسخة بايثون مطابقة؛ لا تتحدث عند تعديل الفرضيات يدوياً.",
        "• هذا النموذج أداة تحليل أولية ولا يُعدّ دراسة جدوى ولا استشارة مالية أو قانونية أو ضريبية.",
    ]
    for i, n in enumerate(notes, start=23):
        ws[f"A{i}"].value = n
        ws[f"A{i}"].font = F_BOLD if i == 23 else F_NOTE
    ws.column_dimensions["A"].width = 58
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["C"].width = 46


def _sheet_sensitivity(wb: Workbook, items: List[Assumption]) -> Dict[str, Any]:
    ws = wb.create_sheet("Sensitivity")
    ws.sheet_view.rightToLeft = True
    ws["A1"].value = "السيناريوهات والحساسية"
    ws["A1"].font = F_TITLE
    ws["A2"].value = ("قيم ثابتة محسوبة بنسخة بايثون مطابقة لمنطق الصيغ (مختبَرة) وقت إصدار الملف — "
                      "لا تتحدث عند تعديل الفرضيات. أعد توليد الملف بعد أي تعديل جوهري.")
    ws["A2"].font = F_NOTE

    scen = {}
    for name, key in (("Base", "base"), ("Downside", "down"), ("Upside", "up")):
        scen[name] = run_model(params_for(items, key))["metrics"]

    _hdr(ws, 4, ["المؤشر", "Base", "Downside", "Upside"])
    lines = [
        ("NPV شاملاً القيمة النهائية (USD)", "npv_tv", NF_USD),
        ("NPV بدون قيمة نهائية (USD)", "npv_explicit", NF_USD),
        ("IRR المشروع شاملاً القيمة النهائية", "irr_tv", NF_PCT),
        ("IRR حملة الأسهم", "irr_equity", NF_PCT),
        ("فترة الاسترداد (سنة؛ بعد 5 تقديرية)", "payback_est", "0.0"),
        ("أدنى DSCR", "min_dscr", NF_X),
        ("إيراد السنة 5 (USD)", "revenue_y5", NF_USD),
        ("EBITDA السنة 5 (USD)", "ebitda_y5", NF_USD),
    ]
    for i, (label, key, fmt) in enumerate(lines, start=5):
        _put(ws, f"A{i}", label, F_TXT)
        for col, name in zip("BCD", ("Base", "Downside", "Upside")):
            v = scen[name][key]
            _put(ws, f"{col}{i}", v if v is not None else ("> 30" if key == "payback_est" else "n/a"),
                 F_TXT, fmt, align="right")

    base_p = params_for(items, "base")
    g = grid_price_volume(base_p)
    r0 = 5 + len(lines) + 2
    ws[f"A{r0}"].value = "شبكة NPV (شاملاً القيمة النهائية) — سعر البيع (صفوف) × حجم المبيعات (أعمدة)، سيناريو Base"
    ws[f"A{r0}"].font = F_BOLD
    _hdr(ws, r0 + 1, ["سعر \\ حجم"] + [f"{s:+.0%}" for s in g["steps"]])
    for i, (ps, row) in enumerate(zip(g["steps"], g["values"])):
        rr = r0 + 2 + i
        _put(ws, f"A{rr}", f"{ps:+.0%}", F_BOLD, align="center")
        for j, v in enumerate(row):
            _put(ws, f"{get_column_letter(2 + j)}{rr}", v, F_TXT, NF_USD)
    ws.conditional_formatting.add(
        f"B{r0 + 2}:{get_column_letter(1 + len(g['steps']))}{r0 + 1 + len(g['steps'])}",
        CellIsRule(operator="lessThan", formula=["0"], fill=FILL_WARN))

    t0 = r0 + 2 + len(g["steps"]) + 2
    tor = tornado(base_p)
    ws[f"A{t0}"].value = "Tornado — أثر ±10% (ومعدل الخصم ±1 نقطة) على NPV، مرتبة بالأثر"
    ws[f"A{t0}"].font = F_BOLD
    _hdr(ws, t0 + 1, ["المتغير", "NPV (حالة سيئة)", "NPV (حالة جيدة)", "نطاق التأرجح"])
    for i, row in enumerate(tor):
        rr = t0 + 2 + i
        _put(ws, f"A{rr}", row["label"], F_TXT)
        _put(ws, f"B{rr}", row["low"], F_TXT, NF_USD)
        _put(ws, f"C{rr}", row["high"], F_TXT, NF_USD)
        _put(ws, f"D{rr}", row["swing"], F_BOLD, NF_USD)

    rev = reverse_sensitivity(base_p)
    v0 = t0 + 2 + len(tor) + 2
    ws[f"A{v0}"].value = "الحساسية العكسية — التغير اللازم في أهم 3 افتراضات حتى ينخفض المؤشر 30% أو يبلغ NPV الصفر"
    ws[f"A{v0}"].font = F_BOLD
    _hdr(ws, v0 + 1, ["الافتراض", "القيمة الأساسية", "انخفاض NPV 30%", "انخفاض IRR 30%", "NPV = صفر"])
    for i, r in enumerate(rev):
        rr = v0 + 2 + i
        _put(ws, f"A{rr}", r["label"], F_TXT)
        pts = r["kind"] == "pts"
        _put(ws, f"B{rr}", r["base_value"], F_TXT, NF_PCT if pts else "#,##0.00")
        for col, k in zip("CDE", ("npv_drop", "irr_drop", "npv_zero")):
            c = r[k]
            if c is None:
                _put(ws, f"{col}{rr}", "لا يبلغه", F_TXT, align="right")
            else:
                _put(ws, f"{col}{rr}", (f"{c * 100:+.1f} نقطة" if pts else f"{c:+.0%}"), F_TXT, align="right")
    ws[f"A{v0 + 2 + len(rev)}"].value = ("كل خلية = التغير في الافتراض (نسبة، أو نقاط مئوية لمعدل الخصم) الذي يكفي لبلوغ الحد، "
                                         "مع ثبات بقية الافتراضات. \"لا يبلغه\" = لا يبلغ الحد ضمن نطاق معقول.")
    ws[f"A{v0 + 2 + len(rev)}"].font = F_NOTE
    ws.column_dimensions["A"].width = 46
    for col in "BCDEF":
        ws.column_dimensions[col].width = 18
    return {"scenarios": scen, "tornado": tor, "reverse": rev}


def _sheet_capex(wb: Workbook, bd: Dict[str, Any], drives: bool, client_capex: Optional[float]) -> Optional[int]:
    """ورقة تفصيل رأس المال بصيغ حية. يعيد رقم صف الإجمالي (لربط فرضية رأس المال به)."""
    ws = wb.create_sheet("CapEx")
    ws.sheet_view.rightToLeft = True
    ws["A1"].value = "تفصيل النفقات الرأسمالية من أسعار السوق"
    ws["A1"].font = F_TITLE
    ws["A2"].value = f"الحجم المفترض: {bd.get('scale') or '—'}"
    ws["A2"].font = F_NOTE
    ws["A3"].value = ("إجمالي البند = الكمية × سعر الوحدة. المتفائل بأدنى الأسعار والمتشائم بأعلاها. "
                      + ("فرضية رأس المال (CAP-01) مرتبطة بإجمالي هذه الورقة." if drives else
                         f"رأس المال المعتمد في النموذج هو ما أدخله العميل ({client_capex or 0:,.0f} دولار)؛ "
                         "هذه الورقة للمقارنة وتوزيع البنود."))
    ws["A3"].font = F_NOTE
    _hdr(ws, 5, ["#", "الفئة", "البند", "الكمية", "الوحدة", "سعر الوحدة (أساس)", "سعر أدنى", "سعر أعلى",
                 "الإجمالي (أساس)", "الإجمالي (متفائل)", "الإجمالي (متشائم)", "المصدر", "الثقة"])
    r = 6
    item_rows: List[int] = []
    imported_rows: List[int] = []
    for n, it in enumerate(bd.get("items") or [], 1):
        kind = it.get("kind", "item")
        pct = kind in ("landed", "contingency")
        _put(ws, f"A{r}", n, F_TXT, NF_INT, align="center")
        _put(ws, f"B{r}", it.get("category_ar", ""), F_TXT)
        _put(ws, f"C{r}", it["name"] + (f" — {it['spec']}" if it.get("spec") else ""), F_TXT)
        _put(ws, f"D{r}", it["qty"], F_IN, NF_PCT if pct else "#,##0.##", align="center")
        _put(ws, f"E{r}", it["unit"], F_NOTE, align="center")
        if kind == "landed":
            for col, src in (("F", "I"), ("G", "J"), ("H", "K")):
                _put(ws, f"{col}{r}", "=" + "+".join(f"{src}{x}" for x in imported_rows), F_BOLD, NF_USD)
        elif kind == "contingency":
            for col, src in (("F", "I"), ("G", "J"), ("H", "K")):
                _put(ws, f"{col}{r}", f"=SUM({src}6:{src}{r - 1})", F_BOLD, NF_USD)
        else:
            _put(ws, f"F{r}", it["unit_price"], F_IN, NF_USD)
            _put(ws, f"G{r}", it["low"], F_IN, NF_USD)
            _put(ws, f"H{r}", it["high"], F_IN, NF_USD)
            item_rows.append(r)
            if it.get("imported"):
                imported_rows.append(r)
        _put(ws, f"I{r}", f"=D{r}*F{r}", F_BOLD, NF_USD)
        _put(ws, f"J{r}", f"=D{r}*G{r}", F_TXT, NF_USD)
        _put(ws, f"K{r}", f"=D{r}*H{r}", F_TXT, NF_USD)
        _put(ws, f"L{r}", it.get("source", ""), F_NOTE)
        _put(ws, f"M{r}", it.get("confidence", "Low"), F_IN, align="center")
        r += 1
    tot = r
    _put(ws, f"C{tot}", "إجمالي النفقات الرأسمالية", F_BOLD, fill=FILL_GOLD)
    for col in "IJK":
        _put(ws, f"{col}{tot}", f"=SUM({col}6:{col}{tot - 1})", F_BOLD, NF_USD, fill=FILL_GOLD)
    ws.conditional_formatting.add(f"M6:M{tot - 1}", CellIsRule(operator="equal", formula=['"Low"'], fill=FILL_WARN))
    rent_m = float(bd.get("rent_monthly") or 0)
    if rent_m > 0:
        ws[f"C{tot + 2}"].value = (f"الإيجار الشهري المسعّر {rent_m:,.0f} دولار ({rent_m * 12:,.0f} سنوياً) "
                                   "يدخل المصروفات الثابتة، وتأمينه ومقدّمه فقط ضمن رأس المال.")
        ws[f"C{tot + 2}"].font = F_NOTE
    if not drives and client_capex:
        _put(ws, f"C{tot + 1}", "رأس المال المدخل من العميل", F_TXT)
        _put(ws, f"I{tot + 1}", client_capex, F_IN, NF_USD)
    rfq = bd.get("rfq") or []
    if rfq:
        q0 = tot + 4
        ws[f"A{q0}"].value = ("قائمة طلب عروض الأسعار (RFQ): أرسلها لثلاثة موردين على الأقل، "
                              "وارفع العروض للبوت لتحل محل الأسعار المنشورة في الإصدار التالي")
        ws[f"A{q0}"].font = F_BOLD
        _hdr(ws, q0 + 1, ["#", "رمز HS", "البند والمواصفة", "الكمية", "الوحدة", "سبب الطلب"])
        for n, it in enumerate(rfq, 1):
            rr = q0 + 1 + n
            _put(ws, f"A{rr}", n, F_TXT, NF_INT, align="center")
            _put(ws, f"B{rr}", it.get("hs") or "", F_TXT, align="center")
            _put(ws, f"C{rr}", it["name"] + (f" — {it['spec']}" if it.get("spec") else ""), F_TXT)
            _put(ws, f"D{rr}", it["qty"], F_TXT, "#,##0.##", align="center")
            _put(ws, f"E{rr}", it.get("unit", ""), F_NOTE, align="center")
            _put(ws, f"F{rr}", it.get("reason", ""), F_NOTE)
    for col, w in zip("ABCDEFGHIJKLM", (5, 18, 46, 10, 14, 15, 14, 14, 16, 16, 16, 60, 9)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "D6"
    return tot


def _sheet_mix(wb: Workbook, mix: List[Dict[str, Any]]) -> int:
    """ورقة مزيج المنتجات: السعر والتكلفة المرجحان بصيغ حية (يرتبط بهما INPUTS). يعيد صف المرجح."""
    ws = wb.create_sheet("ProductMix")
    ws.sheet_view.rightToLeft = True
    ws["A1"].value = "مزيج المنتجات — السعر والتكلفة المرجحان بحصص المبيعات"
    ws["A1"].font = F_TITLE
    ws["A2"].value = "عدّل الحصص أو الأسعار هنا؛ يتحدث سعر البيع والتكلفة المتغيرة في INPUTS (سيناريو الأساس)."
    ws["A2"].font = F_NOTE
    _hdr(ws, 4, ["المنتج", "حصة المبيعات", "", "", "سعر الوحدة", "التكلفة المتغيرة", "الهامش للوحدة", "المصدر"])
    r = 5
    for m in mix:
        _put(ws, f"A{r}", m["product"], F_TXT)
        _put(ws, f"B{r}", m["share"], F_IN, NF_PCT, align="center")
        _put(ws, f"E{r}", m["price"], F_IN, NF_NUM)
        _put(ws, f"F{r}", m["var_cost"], F_IN, NF_NUM)
        _put(ws, f"G{r}", f"=E{r}-F{r}", F_TXT, NF_NUM)
        _put(ws, f"H{r}", (f"[{m['ref']}] " if m.get("ref") else "تقدير: ") + (m.get("rationale") or ""), F_NOTE)
        r += 1
    tot = r
    _put(ws, f"A{tot}", "المرجح (يدخل النموذج)", F_BOLD, fill=FILL_GOLD)
    _put(ws, f"B{tot}", f"=SUM(B5:B{tot - 1})", F_BOLD, NF_PCT, fill=FILL_GOLD, align="center")
    for col in "EFG":
        _put(ws, f"{col}{tot}", f"=SUMPRODUCT($B$5:$B${tot - 1},{col}5:{col}{tot - 1})/SUM($B$5:$B${tot - 1})",
             F_BOLD, NF_NUM, fill=FILL_GOLD)
    for col, w in zip("ABCDEFGH", (40, 14, 2, 2, 16, 16, 16, 70)):
        ws.column_dimensions[col].width = w
    return tot


def _as_dict(bd: Any) -> Optional[Dict[str, Any]]:
    if bd is None:
        return None
    return bd.to_dict() if hasattr(bd, "to_dict") else dict(bd)


# ---------------------------------------------------------------------------
# الوكيل
# ---------------------------------------------------------------------------
@dataclass
class FinanceResult:
    file_bytes: bytes
    metrics: Dict[str, Any]           # مؤشرات سيناريو Base
    scenarios: Dict[str, Dict[str, Any]]
    undocumented: int
    total_assumptions: int
    warnings: List[str]
    capital_usd: float
    tornado: List[Dict[str, Any]] = field(default_factory=list)
    reverse: List[Dict[str, Any]] = field(default_factory=list)       # الحساسية العكسية لأهم 3 افتراضات
    assumptions: List[Dict[str, Any]] = field(default_factory=list)  # سجل الفرضيات للتقرير
    capex_breakdown: Optional[Dict[str, Any]] = None                  # تفصيل رأس المال بنداً بنداً (agents/capex_agent)
    failure: List[Dict[str, Any]] = field(default_factory=list)       # شروط فشل المشروع (finance_core.failure_conditions)
    thresholds: List[Dict[str, Any]] = field(default_factory=list)    # حد الجدوى لكل رقم «غير متوفر»


class FinancialModelingAgent:
    """متزامن عمداً (CPU خفيف). استدعِه عبر asyncio.to_thread من البوت."""

    def build_workbook(
        self, 
        project_idea: str, 
        location: str, 
        capital_text: str,
        overrides: Optional[Dict[str, Dict[str, Any]]] = None,
        capex_breakdown: Any = None,
    ) -> Tuple[Workbook, List[Assumption], List[str], str]:
        capex_usd, capex_note = parse_capital(capital_text)
        warnings: List[str] = []
        bd = _as_dict(capex_breakdown)
        drives = bool(bd) and capex_usd is None
        if drives:
            t = bd["totals"]
            share = float(bd.get("sourced_share") or 0)
            overrides = dict(overrides or {})
            overrides["capex"] = {
                "base": t["base"], "down": max(t["high"], t["base"]), "up": min(t["low"], t["base"]),
                "confidence": "Medium" if share >= 0.6 and not bd.get("missing") else "Low",
                "source": (f"مجموع {sum(1 for i in bd['items'] if i.get('kind') == 'item')} بنداً مسعّراً من أسعار السوق "
                           f"({share:.0%} من القيمة بأسعار منشورة)، شاملاً الشحن والرسوم الجمركية والطوارئ — التفصيل في ورقة CapEx"
                           + (f". لا يشمل بنوداً سعرها {MISSING}: " + "، ".join(bd["missing"]) if bd.get("missing") else "")),
            }
        if capex_usd is None:
            est = (overrides or {}).get("capex")
            if drives:
                warnings.append(f"رأس المال غير محدد ({capex_note}) — حُسب بنداً بنداً من أسعار السوق: "
                                f"{est['base']:,.0f} دولار (ثقة {est['confidence']}).")
            elif est:
                warnings.append(f"رأس المال غير محدد ({capex_note}) — قُدِّر من البحث بـ {est['base']:,.0f} دولار (ثقة {est.get('confidence', 'Low')}).")
            else:
                warnings.append(f"رأس المال غير محدد ({capex_note}) — استُخدم افتراض 500,000 دولار بثقة Low.")
        items = default_assumptions(capex_usd, capex_note, overrides)
        thresholds = missing_thresholds(items)
        for t in thresholds:
            warnings.append(f"{t['label']}: {MISSING} — {t['text']}.")
        wb = Workbook()
        wb._castlix_thresholds = thresholds  # type: ignore[attr-defined]
        _sheet_assumptions(wb, items, project_idea)
        _sheet_model(wb)
        _sheet_checks(wb)
        _sheet_summary(wb, project_idea, location, capex_note if not drives else "مجموع بنود ورقة CapEx")
        sens = _sheet_sensitivity(wb, items)
        units = {a.key: a.unit for a in items}
        sens["failure"] = failure_conditions(params_for(items, "base"), sens["scenarios"], units)
        wb._castlix_sens = sens  # type: ignore[attr-defined]
        _sheet_inputs(wb, items, project_idea, sens["failure"])
        order = ["INPUTS", "Summary", "Assumptions", "Sensitivity", "Model", "Checks"]
        if bd:
            tot = _sheet_capex(wb, bd, drives, capex_usd)
            order.insert(4, "CapEx")  # بعد Sensitivity
            if drives and tot:
                r = ROW["capex"]
                wi = wb["INPUTS"]
                wi[f"D{r}"].value = f"=CapEx!$I${tot}"
                wi[f"D{r}"].font = F_LINK
                wi[f"F{r}"].value = "مرتبط بإجمالي ورقة CapEx: عدّل البنود هناك. " + (wi[f"F{r}"].value or "")
                ws = wb["Assumptions"]
                for col, src in (("E", "K"), ("F", "J")):
                    ws[f"{col}{r}"].value = f"=CapEx!${src}${tot}"
                    ws[f"{col}{r}"].font = F_LINK
        mix = ((overrides or {}).get("price") or {}).get("mix")
        if mix:
            mrow = _sheet_mix(wb, mix)
            order.insert(order.index("Sensitivity") + 1, "ProductMix")
            wi = wb["INPUTS"]
            for key, col in (("price", "E"), ("var_cost", "F")):
                r = ROW[key]
                wi[f"D{r}"].value = f"=ProductMix!${col}${mrow}"
                wi[f"D{r}"].font = F_LINK
        wb._sheets.sort(key=lambda sh: order.index(sh.title) if sh.title in order else len(order))
        wb.active = 0
        return wb, items, warnings, capex_note

    def generate_financial_model(
        self, 
        project_idea: str, 
        location: str, 
        capital_text: str,
        market_data: Optional[Dict[str, Any]] = None,
        overrides: Optional[Dict[str, Dict[str, Any]]] = None,
        tracker=None,
        capex_breakdown: Any = None,
    ) -> FinanceResult:
        logger.info("بناء النموذج المالي لـ: %s", project_idea)
        wb, items, warnings, _ = self.build_workbook(project_idea, location, capital_text, overrides, capex_breakdown)
        buf = io.BytesIO()
        wb.save(buf)
        full = run_model(params_for(items, "base"))
        s = full["series"]
        base = dict(full["metrics"])
        # الجدول السنوي لسيناريو الأساس: يُعطى للكتّاب كي لا يستنتجوا الكميات من الإيراد
        base["annual"] = [
            {"year": t, "util": s["util"][t], "volume": s["vol"][t], "price": s["price"][t], "revenue": s["rev"][t],
             "var_cost": s["varc"][t], "fixed": s["fixed"][t], "ebitda": s["ebitda"][t], "ni": s["ni"][t],
             "fcf": s["fcf"][t],
             "dscr": s["dscr"][t]}
            for t in range(1, HORIZON + 1)
        ]
        units = {a.key: a.unit for a in items}
        base["units"] = {"volume": units.get("capacity", ""), "price": units.get("price", "")}
        mix = ((overrides or {}).get("price") or {}).get("mix")
        if mix:
            base["product_mix"] = [{k: m[k] for k in ("product", "share", "price", "var_cost", "ref")} for m in mix]
        bd = _as_dict(capex_breakdown)
        if bd:
            bd["drives"] = parse_capital(capital_text)[0] is None
            base["capex_breakdown"] = bd
        undocumented = sum(1 for a in items if a.confidence == "Low")
        n_missing = sum(1 for a in items if a.source.startswith(MISSING))
        market_items = sum(1 for a in items if a.confidence != "Policy")
        if undocumented:
            warnings.append(f"{undocumented} من {market_items} فرضية سوقية غير موثقة (Low)"
                            + (f"، منها {n_missing} غير متوفر بلا أي مصدر (قيمها مرجعية للحساب فقط، ولكل منها حد جدوى)"
                               if n_missing else "") + " — النتائج أولية فقط.")
        sens = wb._castlix_sens  # type: ignore[attr-defined]
        return FinanceResult(
            file_bytes=buf.getvalue(), 
            metrics=base, 
            scenarios=sens["scenarios"],
            undocumented=undocumented, 
            total_assumptions=market_items,
            warnings=warnings,
            capital_usd=base["capex"],
            capex_breakdown=bd,
            tornado=sens.get("tornado", []),
            reverse=sens.get("reverse", []),
            failure=sens.get("failure", []),
            thresholds=getattr(wb, "_castlix_thresholds", []),
            assumptions=[
                {"id": a.id, "key": a.key, "label": a.label, "unit": a.unit, "base": a.base, "down": a.down,
                 "up": a.up, "fmt": a.fmt, "source": a.source, "confidence": a.confidence}
                for a in items
            ],
        )
