"""
report_builder.py — يبني ملف بيانات المشروع كملف Word (DOCX) من اليمين لليسار بالهوية البصرية.

اخترنا DOCX لأن Word وGoogle Docs يعرضان العربية وتشكيلها واتجاهها بشكل صحيح دون تضمين خطوط،
ويستطيع العميل التعديل عليه وتصديره PDF مباشرة.
"""
from __future__ import annotations

import datetime as _dt
import io
import re
from typing import Any, Dict, List, Optional

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

import config_branding as brand
from agents.study_team import SECTIONS

NAVY = RGBColor.from_string(brand.COLOR_PRIMARY)
GOLD = RGBColor.from_string(brand.COLOR_SECONDARY)
MUTED = RGBColor.from_string(brand.COLOR_TEXT_MUTED)
FONT = "Arial"  # متوفر في Word وGoogle Docs ويدعم العربية

CONF_AR = {"High": "مرتفعة", "Medium": "متوسطة", "Low": "منخفضة"}


# ---------------------------------------------------------------------------
# أدوات الاتجاه من اليمين لليسار
# ---------------------------------------------------------------------------
def _rtl_paragraph(p) -> None:
    pPr = p._p.get_or_add_pPr()
    bidi = OxmlElement("w:bidi")
    bidi.set(qn("w:val"), "1")
    pPr.append(bidi)
    # بلا محاذاة صريحة: في الفقرة ثنائية الاتجاه تكون البداية الافتراضية هي اليمين


def _rtl_run(run, size: float = 11, bold: bool = False, color: Optional[RGBColor] = None) -> None:
    rPr = run._r.get_or_add_rPr()
    rtl = OxmlElement("w:rtl")
    rtl.set(qn("w:val"), "1")
    rPr.append(rtl)
    fonts = rPr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rPr.append(fonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs"):
        fonts.set(qn(attr), FONT)
    run.font.size = Pt(size)
    szcs = OxmlElement("w:szCs")
    szcs.set(qn("w:val"), str(int(size * 2)))
    rPr.append(szcs)
    if bold:
        run.bold = True
        bcs = OxmlElement("w:bCs")
        rPr.append(bcs)
    if color is not None:
        run.font.color.rgb = color


_BOLD = re.compile(r"\*\*(.+?)\*\*")


def _para(doc_or_cell, text: str, size: float = 11, bold: bool = False, color: Optional[RGBColor] = None,
          style: Optional[str] = None, center: bool = False):
    p = doc_or_cell.add_paragraph(style=style) if style else doc_or_cell.add_paragraph()
    _rtl_paragraph(p)
    if center:
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    # دعم **غامق** داخل السطر
    pos = 0
    for m in _BOLD.finditer(text):
        if m.start() > pos:
            _rtl_run(p.add_run(text[pos:m.start()]), size, bold, color)
        _rtl_run(p.add_run(m.group(1)), size, True, color)
        pos = m.end()
    if pos < len(text):
        _rtl_run(p.add_run(text[pos:]), size, bold, color)
    return p


def _heading(doc, text: str, level: int = 1) -> None:
    sizes = {1: 18, 2: 14, 3: 12}
    p = _para(doc, text, sizes.get(level, 12), True, NAVY if level < 3 else GOLD)
    p.paragraph_format.space_before = Pt(14 if level == 1 else 8)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.keep_with_next = True


def _page_break(doc) -> None:
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def _shade(cell, hex_color: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)
    tcPr.append(shd)


def _table(doc, header: List[str], rows: List[List[str]], size: float = 9.5) -> None:
    t = doc.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    tblPr = t._tbl.tblPr
    bidi = OxmlElement("w:bidiVisual")
    bidi.set(qn("w:val"), "1")
    tblPr.append(bidi)
    for i, h in enumerate(header):
        cell = t.rows[0].cells[i]
        cell.text = ""
        _shade(cell, brand.COLOR_PRIMARY)
        p = cell.paragraphs[0]
        _rtl_paragraph(p)
        _rtl_run(p.add_run(h), size, True, RGBColor(0xFF, 0xFF, 0xFF))
    for r_i, row in enumerate(rows):
        cells = t.add_row().cells
        for i, val in enumerate(row):
            cells[i].text = ""
            if r_i % 2:
                _shade(cells[i], brand.COLOR_BG_LIGHT)
            p = cells[i].paragraphs[0]
            _rtl_paragraph(p)
            _rtl_run(p.add_run(str(val)), size)
    doc.add_paragraph()


def _render_text(doc, text: str) -> None:
    """يحوّل مخرجات الوكلاء (فقرات، ### عناوين، - نقاط) إلى فقرات Word."""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            _heading(doc, line.lstrip("#").strip(), 3)
        elif line.startswith(("- ", "• ", "* ")):
            _para(doc, "• " + line[2:].strip(), 11)
        else:
            _para(doc, line, 11)


# ---------------------------------------------------------------------------
# تنسيق القيم
# ---------------------------------------------------------------------------
def _money(v: Optional[float]) -> str:
    return "—" if v is None else f"{v:,.0f}"


def _pct(v: Optional[float]) -> str:
    return "—" if v is None else f"{v:.1%}"


def _val(a: Dict[str, Any], key: str) -> str:
    v = a.get(key)
    if v is None:
        return "—"
    return {"pct": _pct, "usd": _money}.get(a.get("fmt"), lambda x: f"{x:,.2f}" if isinstance(x, float) else str(x))(v)


# ---------------------------------------------------------------------------
# بناء التقرير
# ---------------------------------------------------------------------------
def build_feasibility_docx(
    project: str,
    location: str,
    capital: str,
    draft,                                   # StudyDraft
    metrics: Dict[str, Any],
    scenarios: Dict[str, Dict[str, Any]],
    tornado: List[Dict[str, Any]],
    assumptions: List[Dict[str, Any]],
    findings: List[Dict[str, Any]],
    market_summary: str = "",
) -> bytes:
    doc = Document()
    sectPr = doc.sections[0]._sectPr
    bidi = OxmlElement("w:bidi")
    sectPr.append(bidi)
    normal = doc.styles["Normal"]
    normal.font.name = FONT
    normal.font.size = Pt(11)

    today = _dt.date.today().isoformat()

    # ---- الغلاف ----
    for _ in range(5):
        doc.add_paragraph()
    _para(doc, brand.COMPANY_NAME_AR, 13, True, GOLD, center=True)
    _para(doc, "بيانات مشروع مبدئية", 26, True, NAVY, center=True)
    _para(doc, project, 18, True, NAVY, center=True)
    _para(doc, f"الموقع: {location}  |  رأس المال: {capital or 'تقدير آلي'}", 12, color=MUTED, center=True)
    _para(doc, f"تاريخ الإصدار: {today}", 11, color=MUTED, center=True)
    doc.add_paragraph()
    _para(doc, f"قراءة المؤشرات: {draft.recommendation['verdict']}", 16, True, GOLD, center=True)
    for _ in range(6):
        doc.add_paragraph()
    _para(doc, brand.DISCLAIMER_TEXT, 8.5, color=MUTED, center=True)
    _page_break(doc)

    # ---- المحتويات ----
    _heading(doc, "المحتويات", 1)
    toc = ["1. ملخص البيانات", "2. نظرة عامة على المشروع"] + [
        f"{i}. {SECTIONS[k]['title']}" for i, k in enumerate(["market", "technical", "legal", "hr", "financial"], 3)
    ] + ["8. المخاطر وخطط التخفيف", "9. قراءة المؤشرات والخطوات التالية",
         "ملحق أ: سجل الفرضيات ومصادرها", "ملحق ب: المصادر", "ملحق ج: تقرير التدقيق والجودة"]
    for line in toc:
        _para(doc, line, 12)
    _page_break(doc)

    # ---- 1. ملخص البيانات ----
    _heading(doc, "1. ملخص البيانات", 1)
    _para(doc, f"قراءة المؤشرات: {draft.recommendation['verdict']}", 14, True, GOLD)
    if draft.recommendation.get("conditions"):
        _para(doc, draft.recommendation["conditions"], 11, color=MUTED)
    pb = metrics.get("payback")
    _table(doc, ["المؤشر", "القيمة (سيناريو الأساس)"], [
        ["رأس المال (دولار)", _money(metrics.get("capex"))],
        ["صافي القيمة الحالية شاملاً القيمة النهائية (دولار)", _money(metrics.get("npv_tv"))],
        ["معدل العائد الداخلي للمشروع", _pct(metrics.get("irr_tv"))],
        ["فترة الاسترداد", "أكثر من 5 سنوات" if pb is None else f"{pb:.1f} سنة"],
        ["أدنى نسبة تغطية لخدمة الدين", "—" if metrics.get("min_dscr") is None else f"{metrics['min_dscr']:.2f}x"],
        ["إيراد السنة الخامسة (دولار)", _money(metrics.get("revenue_y5"))],
    ])
    _render_text(doc, draft.executive)
    _page_break(doc)

    # ---- 2. نظرة عامة ----
    _heading(doc, "2. نظرة عامة على المشروع", 1)
    plan = draft.plan or {}
    _table(doc, ["البند", "الوصف"], [
        ["المشروع", project], ["الموقع", location], ["رأس المال المقترح", capital or "تقدير آلي"],
        ["القطاع", plan.get("sector") or "—"], ["نموذج العمل", plan.get("business_model") or "—"],
    ])

    # ---- 3..7 الأقسام المتخصصة ----
    for i, key in enumerate(["market", "technical", "legal", "hr", "financial"], 3):
        _page_break(doc)
        _heading(doc, f"{i}. {SECTIONS[key]['title']}", 1)
        if key == "financial":
            _heading(doc, "مقارنة السيناريوهات", 2)
            rows = []
            for label, k, f in (("صافي القيمة الحالية (دولار)", "npv_tv", _money), ("معدل العائد الداخلي", "irr_tv", _pct),
                                ("إيراد السنة 5 (دولار)", "revenue_y5", _money), ("EBITDA السنة 5 (دولار)", "ebitda_y5", _money)):
                rows.append([label] + [f((scenarios.get(s) or {}).get(k)) for s in ("Downside", "Base", "Upside")])
            _table(doc, ["المؤشر", "متشائم", "أساس", "متفائل"], rows)
            if tornado:
                _heading(doc, "تحليل الحساسية (أثر تغيير ±10% على صافي القيمة الحالية)", 2)
                _table(doc, ["المتغير", "الأسوأ (دولار)", "الأفضل (دولار)", "مدى التأثير (دولار)"],
                       [[t["label"], _money(t["low"]), _money(t["high"]), _money(t["swing"])] for t in tornado])
        _render_text(doc, draft.sections.get(key, ""))

    # ---- 8. المخاطر ----
    _page_break(doc)
    _heading(doc, "8. المخاطر وخطط التخفيف", 1)
    if draft.risks:
        _table(doc, ["الخطر", "الفئة", "الاحتمال", "الأثر", "التخفيف", "المصادر"], [
            [r.get("risk", ""), r.get("category", ""), r.get("likelihood", ""), r.get("impact", ""),
             r.get("mitigation", ""), " ".join(f"[{x}]" for x in r.get("refs", []))]
            for r in draft.risks
        ], size=9)
    else:
        _para(doc, "تعذّر إعداد مصفوفة المخاطر آلياً؛ تتطلب إعداداً يدوياً.", 11, color=MUTED)

    # ---- 9. التوصية ----
    _heading(doc, "9. قراءة المؤشرات والخطوات التالية", 1)
    _para(doc, f"قراءة المؤشرات: {draft.recommendation['verdict']}", 13, True, NAVY)
    _para(doc, "أساس القراءة: قاعدة ثابتة على مؤشرات النموذج المالي (صافي القيمة الحالية موجب، والعائد الداخلي أعلى "
               "من معدل الخصم، وتغطية خدمة الدين 1.2x أو أكثر، وتوثيق نصف الفرضيات على الأقل بمصادر).", 10, color=MUTED)
    low = [a for a in assumptions if a.get("confidence") == "Low"]
    if low:
        _para(doc, "فرضيات تحتاج تحققاً ميدانياً قبل اتخاذ القرار:", 11, True)
        for a in low:
            _para(doc, f"• {a['label']}", 10.5)

    # ---- ملحق أ ----
    _page_break(doc)
    _heading(doc, "ملحق أ: سجل الفرضيات ومصادرها", 1)
    _table(doc, ["الرمز", "الفرضية", "الوحدة", "أساس", "متشائم", "متفائل", "الثقة", "المصدر"], [
        [a["id"], a["label"], a["unit"], _val(a, "base"), _val(a, "down"), _val(a, "up"),
         CONF_AR.get(a["confidence"], a["confidence"]), a["source"]]
        for a in assumptions
    ], size=8)

    # ---- ملحق ب ----
    _heading(doc, "ملحق ب: المصادر", 1)
    if findings:
        for i, f in enumerate(findings, 1):
            _para(doc, f"[{i}] {'(رسمي) ' if f.get('official') else ''}{f.get('title', '')} — {f.get('url', '')}", 9)
    else:
        _para(doc, "لم تُجمع مصادر بحث في هذه الدراسة.", 10, color=MUTED)

    # ---- ملحق ج ----
    _heading(doc, "ملحق ج: تقرير التدقيق والجودة", 1)
    documented = sum(1 for a in assumptions if a.get("confidence") != "Low")
    official = sum(1 for f in findings if f.get("official"))
    _para(doc, f"الفرضيات الموثقة بمصدر: {documented} من {len(assumptions)}. المصادر الرسمية: {official} من {len(findings)}.", 10.5)
    for n in draft.qa_notes or ["لم يسجل المدقق ملاحظات جوهرية."]:
        _para(doc, f"• {n}", 10)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
