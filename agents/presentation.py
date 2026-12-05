"""
presentation.py — عرض تقديمي يبنيه البوت بنفسه بقالب Castlix (بديل Gamma).

لا خدمة خارجية ولا رصيد: يُبنى العرض من نفس الأرقام والنصوص التي في ملف البيانات، فيبقى متطابقاً معه.
يصدر بصيغتين من محتوى واحد:
  - PPTX قابل للتعديل (python-pptx): نص عربي من اليمين لليسار، جداول RTL، ورسوم بيانية أصلية قابلة للتحرير.
  - PDF بخط Tajawal المضمّن (reportlab) يُعرض بالشكل نفسه على أي جهاز.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from agents.finance_core import payback_text
from utils.report_pdf import (AMBER, BLUE_PALE, BORDER, FONT, FONT_BOLD, GOLD, GOLD_LINE, GREEN, HEAD, INK, MUTED, ROSE,
                              VERDICT_COLORS, RTLText, TornadoChart, _pct, _register_fonts, ar_date, clean, draw_rtl,
                              kpi_cards, rtl_table, short_title)

SCEN_AR = (("Downside", "المتشائم"), ("Base", "الأساس"), ("Upside", "المتفائل"))
SEV_AR = {"high": "مرتفعة", "medium": "متوسطة", "low": "منخفضة"}
HEX = {"head": "2C4A6E", "ink": "3B4350", "gold": "B08D57", "gold_line": "E6D9C3", "gold_pale": "FBF7F0",
       "blue_pale": "EEF3F9", "border": "E3E8EF", "muted": "7A8494", "row_alt": "F8FAFC",
       "green": "2E7D5B", "green_pale": "EAF6EF", "amber": "A86A12", "amber_pale": "FDF5E6",
       "rose": "B4474B", "rose_pale": "FCEEEE", "white": "FFFFFF", "chart2": "9DB4CF"}
VERDICT_HEX = {"GO": ("green", "green_pale"), "CONDITIONAL": ("amber", "amber_pale"), "NO_GO": ("rose", "rose_pale")}
LEVEL_HEX = {"مرتفع": "rose", "مرتفعة": "rose", "high": "rose", "متوسط": "amber", "متوسطة": "amber",
             "medium": "amber", "منخفض": "green", "منخفضة": "green", "low": "green"}
DISCLAIMER = ("هذا العرض ملخص بصري لملف بيانات المشروع المرفق ويعتمد على أرقامه نفسها. هو تجميع وترتيب أولي "
              "لمعلومات من مصادر عامة، وليس دراسة جدوى ولا توصية بالاستثمار، ويلزم التحقق من بياناته قبل أي قرار.")


@dataclass
class Deck:
    pptx: bytes
    pdf: bytes
    slides: int


# ---------------------------------------------------------------------------
# المحتوى: قائمة شرائح مستقلة عن طريقة الرسم
# ---------------------------------------------------------------------------
_REF = re.compile(r"\[(\d{1,3})\]")
_MD = re.compile(r"^\s*(?:#{1,6}\s+|>\s*|[-*•]\s+|\d{1,2}[.)]\s+)")


def _trim(s: str, n: int) -> str:
    """يقصّ النص عند حد كلمة مع الإبقاء على الإحالات [n] في آخره."""
    refs = "".join(dict.fromkeys(f"[{r}]" for r in _REF.findall(s)))
    body = re.sub(r"\s+", " ", _REF.sub("", s)).strip(" ،,.؛:")
    if len(body) > n:
        body = body[:n].rsplit(" ", 1)[0].rstrip(" ،,؛:") + "…"
    return f"{body} {refs}".strip() if refs else body


def points(md: str, n: int = 5, maxlen: int = 170) -> List[str]:
    """أبرز النقاط من نص الوكلاء: البنود المنقطة أولاً، وإلا أول الجمل. يتخطى العناوين والجداول."""
    lines = [ln.rstrip() for ln in clean(md).splitlines()]
    bullets, prose = [], []
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("|") or s.startswith("#") or set(s) <= set("-|: "):
            continue
        if re.match(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+", s):
            bullets.append(_MD.sub("", s))
        else:
            prose.append(_MD.sub("", s))
    items = bullets
    if len(items) < 3:
        sents = [x for x in re.split(r"(?<=[.!؟])\s+", " ".join(prose)) if len(x.strip()) > 25]
        items = items + sents
    out = []
    for it in items:
        t = _trim(it.replace("**", "") if it.count("**") % 2 else it, maxlen)
        if len(_REF.sub("", t).strip()) > 12 and t not in out:
            out.append(t)
        if len(out) >= n:
            break
    return out


def _bold_split(s: str) -> List[Tuple[str, bool]]:
    parts = re.split(r"\*\*(.+?)\*\*", s)
    return [(p, i % 2 == 1) for i, p in enumerate(parts) if p]


def _plain(s: str) -> str:
    return s.replace("**", "")


def _num(v: Optional[float], unit: str = " $") -> str:
    if v is None:
        return "—"
    a = abs(v)
    txt = f"{a / 1e6:,.2f}M" if a >= 1e6 else f"{a / 1e3:,.0f}K" if a >= 1e4 else f"{a:,.0f}"
    return f"({txt}){unit}" if v < 0 else f"{txt}{unit}"


def build_slides(
    project: str,
    location: str,
    capital: str,
    draft=None,
    metrics: Optional[Dict[str, Any]] = None,
    scenarios: Optional[Dict[str, Dict[str, Any]]] = None,
    tornado: Optional[List[Dict[str, Any]]] = None,
    findings: Optional[List[Dict[str, Any]]] = None,
    recommendation: Optional[Dict[str, str]] = None,
    failure: Optional[List[Dict[str, Any]]] = None,
    assumptions: Optional[List[Dict[str, Any]]] = None,
    reverse: Optional[List[Dict[str, Any]]] = None,
    market_summary: str = "",
) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    m, scenarios, findings = metrics or {}, scenarios or {}, findings or []
    plan = (getattr(draft, "plan", None) or {}) if draft else {}
    sections = (getattr(draft, "sections", None) or {}) if draft else {}
    reco = (draft.recommendation if draft else None) or recommendation or {"verdict": "يتطلب مراجعة",
                                                                           "code": "CONDITIONAL"}
    failure = failure or (list(getattr(draft, "failure", None) or []) if draft else [])
    missing = list(getattr(draft, "missing_info", None) or []) if draft else []
    if not missing:
        from agents.study_team import fallback_missing
        missing = fallback_missing(assumptions or [], reverse or [])
    meta = {"short": short_title(project, plan, 60), "location": clean(location) or "—",
            "capital": clean(capital) or "تقدير آلي", "date": ar_date(), "sector": clean(plan.get("sector", ""))}

    S: List[Dict[str, Any]] = [{"kind": "cover"}]
    S.append({
        "kind": "verdict", "kicker": "الخلاصة", "title": "ماذا تقول المؤشرات",
        "verdict": clean(reco.get("verdict", "")), "code": reco.get("code", "CONDITIONAL"),
        "text": clean(reco.get("conditions") or ""),
        "kpis": [("رأس المال", _num(m.get("capex"))), ("صافي القيمة الحالية", _num(m.get("npv_tv"))),
                 ("العائد الداخلي للمشروع", _pct(m.get("irr_tv"))), ("فترة الاسترداد", payback_text(m).split(" (")[0])],
    })
    exec_pts = points(getattr(draft, "executive", "") if draft else "", 5) or points(market_summary, 4)
    if exec_pts:
        S.append({"kind": "points", "kicker": "الملخص", "title": "أبرز ما تكشفه البيانات", "points": exec_pts})
    overview = [f"**المشروع:** {_trim(clean(project), 220)}", f"**الموقع:** {meta['location']}",
                f"**رأس المال المذكور:** {meta['capital']}"]
    if meta["sector"]:
        overview.append(f"**القطاع:** {meta['sector']}")
    S.append({"kind": "points", "kicker": "نظرة عامة", "title": "فكرة المشروع ونطاقه", "points": overview,
              "plain_bullets": True})
    for key, kicker, title in (("market", "السوق", "السوق والطلب والمنافسة"),
                               ("technical", "التشغيل", "البيانات الفنية والتشغيلية"),
                               ("legal", "الإطار التنظيمي", "التراخيص والمتطلبات النظامية")):
        pts = points(sections.get(key, "") or (market_summary if key == "market" and not draft else ""), 5)
        if pts:
            S.append({"kind": "points", "kicker": kicker, "title": title, "points": pts})

    rows = [["المؤشر"] + [ar for _, ar in SCEN_AR]]
    for lab, key, f in (("صافي القيمة الحالية (شاملاً القيمة النهائية)", "npv_tv", _num),
                        ("صافي القيمة الحالية (5 سنوات فقط)", "npv_explicit", _num),
                        ("العائد الداخلي للمشروع", "irr_tv", _pct),
                        ("العائد على حقوق الملكية", "irr_equity", _pct),
                        ("أدنى تغطية لخدمة الدين", "min_dscr", lambda v: "—" if v is None else f"({abs(v):.2f}x)" if v < 0 else f"{v:.2f}x")):
        rows.append([lab] + [f((scenarios.get(en) or (m if en == "Base" else {})).get(key)) for en, _ in SCEN_AR])
    S.append({
        "kind": "financial", "kicker": "المالية", "title": "التقديرات المالية المبدئية",
        "kpis": [("إيراد السنة 1", _num(m.get("revenue_y1"))), ("إيراد السنة 5", _num(m.get("revenue_y5"))),
                 ("EBITDA السنة 5", _num(m.get("ebitda_y5"))), ("هامش EBITDA السنة 3", _pct(m.get("ebitda_margin_y3"))),
                 ("استغلال التعادل", _pct(m.get("break_even_util")))],
        "table": rows,
        "annual": [(f"س{r['year']}", r.get("revenue") or 0.0, r.get("ebitda") or 0.0) for r in (m.get("annual") or [])],
        "note": "المبالغ بالدولار الأمريكي. M = مليون، K = ألف، والقيم السالبة بين قوسين.",
    })
    torn = [t for t in (tornado or []) if t.get("low") is not None and t.get("high") is not None][:7]
    if torn:
        S.append({"kind": "tornado", "kicker": "الحساسية", "title": "أي الافتراضات تحرك النتيجة أكثر",
                  "items": torn, "base": m.get("npv_tv") or 0.0,
                  "note": "أثر تغيّر كل افتراض ±10% على صافي القيمة الحالية مع ثبات البقية. الخط الذهبي = سيناريو الأساس."})
    if failure:
        S.append({"kind": "table", "kicker": "شروط الفشل", "title": "متى تنقلب المؤشرات إلى سلبية",
                  "weights": [8, 1.4],
                  "rows": [["الشرط", "الخطورة"]] + [[_trim(clean(f.get("text", "")), 210),
                                                    ("level", SEV_AR.get(f.get("severity"), "—"))]
                                                   for f in failure[:5]]})
    risks = list(getattr(draft, "risks", None) or []) if draft else []
    if risks:
        S.append({"kind": "table", "kicker": "المخاطر", "title": "أهم المخاطر وخطط التخفيف",
                  "weights": [4, 1.2, 1.2, 4.6],
                  "rows": [["الخطر", "الاحتمال", "الأثر", "التخفيف"]] + [
                      [_trim(clean(r.get("risk", "")), 110), ("level", clean(r.get("likelihood", "—"))),
                       ("level", clean(r.get("impact", "—"))), _trim(clean(r.get("mitigation", "")), 130)]
                      for r in risks[:5]]})
    if missing:
        S.append({"kind": "table", "kicker": "الخطوات التالية", "title": "بيانات يلزم استكمالها قبل القرار",
                  "weights": [4, 1.2, 4.4],
                  "rows": [["المعلومة", "الأثر", "كيف نحصل عليها"]] + [
                      [_trim(clean(i.get("item", "")), 120), ("level", clean(i.get("impact", "—"))),
                       _trim(clean(i.get("how", "")), 130)] for i in missing[:5]]})

    cited = sorted({int(r) for s in S for r in _REF.findall(repr(s)) if 1 <= int(r) <= len(findings)})
    picks = cited or list(range(1, min(len(findings), 8) + 1))
    if picks:
        src_rows = [["#", "المصدر", "الموقع"]]
        for n in picks[:9]:
            f = findings[n - 1]
            url = f.get("url") or ""
            host = url.split("/")[2].replace("www.", "") if "://" in url else ""
            src_rows.append([f"[{n}]", ("رسمي · " if f.get("official") else "") + _trim(clean(f.get("title", "")), 90),
                             host])
        S.append({"kind": "table", "kicker": "المصادر", "title": "مصادر الأرقام الواردة في العرض",
                  "weights": [0.7, 7, 3], "rows": src_rows,
                  "note": "القائمة الكاملة مع الروابط وسجل الفرضيات في ملف البيانات المرفق."})
    S.append({"kind": "closing", "title": "شكراً", "text": DISCLAIMER})
    return meta, S


# ---------------------------------------------------------------------------
# PPTX
# ---------------------------------------------------------------------------
PPT_FONT = "Tajawal"   # نفس خط ملف PDF، ويُضمَّن داخل ملف PPTX فيظهر حتى على جهاز لا يحويه
FONT_FILES = (("regular", "Tajawal-Regular.ttf"), ("bold", "Tajawal-Bold.ttf"))


def _embed_fonts(prs) -> None:
    """يضمّن Tajawal (عادي وعريض) في العرض بصيغة EOT كما يفعل PowerPoint عند «تضمين الخطوط»."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.opc.package import Part
    from pptx.opc.packuri import PackURI
    from pptx.oxml.ns import qn
    from utils.eot import ttf_to_eot
    from utils.report_pdf import FONT_DIR

    pres = prs.part._element
    lst = pres.makeelement(qn("p:embeddedFontLst"), {})
    ef = lst.makeelement(qn("p:embeddedFont"), {})
    ef.append(ef.makeelement(qn("p:font"), {"typeface": PPT_FONT, "pitchFamily": "2", "charset": "0"}))
    for i, (style, fname) in enumerate(FONT_FILES, 1):
        blob = ttf_to_eot((FONT_DIR / fname).read_bytes())
        part = Part(PackURI(f"/ppt/fonts/font{i}.fntdata"), "application/x-fontdata", prs.part.package, blob)
        ef.append(ef.makeelement(qn(f"p:{style}"), {qn("r:id"): prs.part.relate_to(part, RT.FONT)}))
    lst.append(ef)
    # الترتيب في المخطط: بعد sldSz/notesSz وقبل defaultTextStyle
    anchor = pres.find(qn("p:notesSz"))
    anchor.addnext(lst)
    pres.set("embedTrueTypeFonts", "1")
    pres.set("saveSubsetFonts", "0")


def _pptx(meta: Dict[str, str], slides: List[Dict[str, Any]]) -> bytes:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.oxml.ns import qn
    from pptx.util import Emu, Inches, Pt

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    SW, SH = prs.slide_width, prs.slide_height
    MX = Inches(0.6)
    blank = prs.slide_layouts[6]
    rgb = lambda k: RGBColor.from_string(HEX.get(k, k))  # noqa: E731

    def para(p, text: str, size: float, color: str = "ink", bold: bool = False, align: str = "r",
             bullet: bool = False, space_after: float = 0) -> None:
        pPr = p._p.get_or_add_pPr()
        pPr.set("rtl", "1")
        pPr.set("algn", align)
        p.alignment = {"r": PP_ALIGN.RIGHT, "ctr": PP_ALIGN.CENTER, "l": PP_ALIGN.LEFT}[align]
        if space_after:
            p.space_after = Pt(space_after)
        if bullet:
            pPr.set("marL", str(Emu(Inches(0.3))))
            pPr.set("indent", str(-Emu(Inches(0.3))))
            clr = pPr.makeelement(qn("a:buClr"), {})
            clr.append(clr.makeelement(qn("a:srgbClr"), {"val": HEX["gold"]}))
            pPr.append(clr)
            pPr.append(pPr.makeelement(qn("a:buFont"), {"typeface": "Arial"}))   # نقطة أوضح من نقطة Tajawal
            pPr.append(pPr.makeelement(qn("a:buChar"), {"char": "•"}))
        for chunk, b in _bold_split(text) or [("", False)]:
            r = p.add_run()
            r.text = chunk
            f = r.font
            f.size, f.bold, f.name = Pt(size), bold or b, PPT_FONT
            f.color.rgb = rgb("head" if (b and not bold) else color)
            rPr = r._r.get_or_add_rPr()
            rPr.set("lang", "ar-SA")
            rPr.append(rPr.makeelement(qn("a:cs"), {"typeface": PPT_FONT}))

    def box(sl, x, y, w, h, text="", size=14, color="ink", bold=False, align="r", anchor=MSO_ANCHOR.TOP,
            paras: Optional[List[str]] = None, bullet=False, gap=6):
        tb = sl.shapes.add_textbox(x, y, w, h)
        tf = tb.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = anchor
        tf.margin_left = tf.margin_right = Inches(0.05)
        for i, t in enumerate(paras if paras is not None else [text]):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            para(p, t, size, color, bold, align, bullet, gap)
        return tb

    def rect(sl, x, y, w, h, fill, line=None, shape=MSO_SHAPE.RECTANGLE):
        s = sl.shapes.add_shape(shape, x, y, w, h)
        s.fill.solid()
        s.fill.fore_color.rgb = rgb(fill)
        if line:
            s.line.color.rgb = rgb(line)
            s.line.width = Pt(0.75)
        else:
            s.line.fill.background()
        st = s._element.find(qn("p:style"))
        if st is not None:
            s._element.remove(st)
        return s

    def chrome(sl, sd, n):
        rect(sl, SW - MX - Inches(0.6), Inches(0.45), Inches(0.6), Pt(2.5), "gold")
        box(sl, MX, Inches(0.55), SW - 2 * MX, Inches(0.35), sd.get("kicker", ""), 12, "gold", True)
        box(sl, MX, Inches(0.85), SW - 2 * MX, Inches(0.8), sd["title"], 28, "head", True)
        rect(sl, MX, SH - Inches(0.55), SW - 2 * MX, Pt(0.75), "gold_line")
        box(sl, SW - MX - Inches(6), SH - Inches(0.5), Inches(6), Inches(0.35),
            f"**Castlix**  ·  {meta['short']}  ·  {meta['date']}", 10, "muted")
        box(sl, MX, SH - Inches(0.5), Inches(1), Inches(0.35), str(n), 10, "muted", align="l")

    def kpis(sl, items, y, h=Inches(1.15)):
        gap = Inches(0.15)
        w = (SW - 2 * MX - gap * (len(items) - 1)) / len(items)
        for i, (lab, val) in enumerate(items):
            x = SW - MX - (i + 1) * w - i * gap
            rect(sl, int(x), y, int(w), h, "blue_pale")
            rect(sl, int(x), y, int(w), Pt(2.5), "gold")
            box(sl, int(x), y + Inches(0.12), int(w), Inches(0.55), val, 24 if len(val) < 12 else 17, "head", True,
                "ctr")
            box(sl, int(x), y + Inches(0.68), int(w), Inches(0.4), lab, 11, "muted", align="ctr")

    def table(sl, rows, weights, x, y, w, size=12):
        nr, nc = len(rows), len(rows[0])
        row_h = Inches(0.45)
        gf = sl.shapes.add_table(nr, nc, x, y, w, row_h * nr)
        tbl = gf.table
        tbl._tbl.tblPr.set("bandRow", "0")
        tot = float(sum(weights))
        for i, wt in enumerate(weights):   # العمود الأول منطقياً يظهر في أقصى اليمين
            tbl.columns[nc - 1 - i].width = int(w * wt / tot)
        for r_i, row in enumerate(rows):
            for c_i, v in enumerate(row):
                cell = tbl.cell(r_i, nc - 1 - c_i)
                level = isinstance(v, tuple)
                txt = v[1] if level else str(v)
                cell.fill.solid()
                cell.fill.fore_color.rgb = rgb("blue_pale" if r_i == 0 else ("row_alt" if r_i % 2 == 0 else "white"))
                cell.margin_left = cell.margin_right = Inches(0.08)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                tf = cell.text_frame
                tf.word_wrap = True
                col = "head" if r_i == 0 else (LEVEL_HEX.get(txt.strip(), "ink") if level else "ink")
                para(tf.paragraphs[0], txt, size, col, r_i == 0 or level)
        return gf

    def chart_fonts(ch, size=11):
        ch.font.size = Pt(size)
        ch.font.name = PPT_FONT
        ch.font.color.rgb = rgb("ink")
        for d in ch._chartSpace.iter(qn("a:defRPr")):
            d.append(d.makeelement(qn("a:cs"), {"typeface": PPT_FONT}))

    for n, sd in enumerate(slides, 1):
        sl = prs.slides.add_slide(blank)
        k = sd["kind"]
        if k == "cover":
            rect(sl, 0, 0, SW, SH, "white")
            for r, col in ((Inches(3.6), "FBF8F2"), (Inches(2.7), "F7F1E6"), (Inches(1.8), "F2EADB")):
                rect(sl, -r // 2, -r // 2, r * 2 // 1, r * 2 // 1, col, shape=MSO_SHAPE.OVAL)
            rect(sl, SW - Inches(3.2), SH - Inches(2.6), Inches(5), Inches(5), "F3F6FA", shape=MSO_SHAPE.OVAL)
            rect(sl, SW - MX - Inches(0.8), Inches(1.2), Inches(0.8), Pt(3), "gold")
            box(sl, MX, Inches(1.35), SW - 2 * MX, Inches(0.6), "Castlix", 26, "head", True)
            box(sl, MX, Inches(1.9), SW - 2 * MX, Inches(0.4), "القلعة الرقمية  ·  جمع معلومات وبيانات السوق", 13,
                "gold")
            box(sl, MX, Inches(2.9), SW - 2 * MX, Inches(0.4), "عرض بيانات مشروع مبدئية", 16, "gold", True)
            box(sl, MX, Inches(3.3), SW - 2 * MX, Inches(1.6), meta["short"], 40, "head", True)
            rect(sl, SW - MX - Inches(5.5), Inches(5.35), Inches(5.5), Pt(0.75), "gold_line")
            box(sl, MX, Inches(5.5), SW - 2 * MX, Inches(1.0),
                paras=[f"**الموقع:** {meta['location']}", f"**التاريخ:** {meta['date']}"], size=14, color="muted")
            continue
        if k == "closing":
            rect(sl, 0, 0, SW, SH, "white")
            rect(sl, SW / 2 - Inches(0.4), Inches(2.3), Inches(0.8), Pt(3), "gold")
            box(sl, MX, Inches(2.5), SW - 2 * MX, Inches(0.9), sd["title"], 40, "head", True, "ctr")
            box(sl, Inches(2), Inches(3.6), SW - Inches(4), Inches(1.4), sd["text"], 13, "muted", align="ctr")
            box(sl, MX, Inches(5.6), SW - 2 * MX, Inches(0.5), "Castlix", 18, "head", True, "ctr")
            continue
        chrome(sl, sd, n)
        top = Inches(1.85)
        if k == "verdict":
            c, bg = VERDICT_HEX.get(sd["code"], ("head", "blue_pale"))
            rect(sl, MX, top, SW - 2 * MX, Inches(2.0), bg)
            rect(sl, SW - MX - Pt(5), top, Pt(5), Inches(2.0), c)
            box(sl, MX + Inches(0.3), top + Inches(0.2), SW - 2 * MX - Inches(0.6), Inches(0.4),
                "قراءة المؤشرات بقواعد ثابتة قابلة للتدقيق", 12, "muted")
            box(sl, MX + Inches(0.3), top + Inches(0.55), SW - 2 * MX - Inches(0.6), Inches(0.6), sd["verdict"], 28, c,
                True)
            box(sl, MX + Inches(0.3), top + Inches(1.2), SW - 2 * MX - Inches(0.6), Inches(0.75),
                _trim(sd["text"], 260) or "لا توجد ملاحظات إضافية على المؤشرات.", 14, "ink")
            kpis(sl, sd["kpis"], top + Inches(2.35), Inches(1.3))
        elif k == "points":
            box(sl, MX, top + Inches(0.1), SW - 2 * MX, SH - top - Inches(0.9),
                paras=sd["points"], size=18 if len(sd["points"]) <= 4 else 16, bullet=True, gap=14)
        elif k == "financial":
            kpis(sl, sd["kpis"], top, Inches(1.05))
            ty = top + Inches(1.3)
            tw = int((SW - 2 * MX) * 0.56)
            table(sl, sd["table"], [3.4, 1.3, 1.3, 1.3], SW - MX - tw, ty, tw, 12)
            if sd["annual"]:
                cd = CategoryChartData()
                cd.categories = [a for a, _, _ in sd["annual"]]
                cd.add_series("الإيراد", [round(r) for _, r, _ in sd["annual"]])
                cd.add_series("EBITDA", [round(e) for _, _, e in sd["annual"]])
                cw = SW - 2 * MX - tw - Inches(0.3)
                gf = sl.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, MX, ty - Inches(0.05), cw, Inches(3.4), cd)
                ch = gf.chart
                chart_fonts(ch, 10)
                ch.has_legend = True
                ch.legend.position = XL_LEGEND_POSITION.TOP
                ch.legend.include_in_layout = False
                for s, col in zip(ch.plots[0].series, ("head", "gold")):
                    s.format.fill.solid()
                    s.format.fill.fore_color.rgb = rgb(col)
                ch.plots[0].gap_width = 60
                ch.value_axis.tick_labels.number_format = '#,##0,"K"'
                ch.value_axis.tick_labels.number_format_is_linked = False
                ch.value_axis.major_gridlines.format.line.color.rgb = rgb("border")
                ch.value_axis.format.line.fill.background()
            box(sl, MX, SH - Inches(0.95), SW - 2 * MX, Inches(0.35), sd["note"], 10, "muted")
        elif k == "tornado":
            items = sd["items"]
            base = sd["base"]
            cd = CategoryChartData()
            cd.categories = [clean(i.get("label", "")) for i in items]
            cd.add_series("أثر سلبي", [round(min(i["low"], i["high"]) - base) for i in items])
            cd.add_series("أثر إيجابي", [round(max(i["low"], i["high"]) - base) for i in items])
            gf = sl.shapes.add_chart(XL_CHART_TYPE.BAR_STACKED, MX, top, SW - 2 * MX, SH - top - Inches(1.1), cd)
            ch = gf.chart
            chart_fonts(ch, 11)
            ch.has_legend = True
            ch.legend.position = XL_LEGEND_POSITION.TOP
            ch.legend.include_in_layout = False
            plot = ch.plots[0]
            plot.overlap, plot.gap_width = 100, 50
            for s, col in zip(plot.series, ("rose", "green")):
                s.format.fill.solid()
                s.format.fill.fore_color.rgb = rgb(col)
            ch.category_axis.reverse_order = True
            ch.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.HIGH   # أسماء الافتراضات يميناً
            ch.value_axis.tick_labels.number_format = '#,##0,"K";(#,##0,"K")'
            ch.value_axis.tick_labels.number_format_is_linked = False
            ch.value_axis.major_gridlines.format.line.color.rgb = rgb("border")
            box(sl, MX, SH - Inches(0.95), SW - 2 * MX, Inches(0.35),
                sd["note"].replace("الخط الذهبي = سيناريو الأساس", f"الصفر = سيناريو الأساس ({_num(base)})"), 10,
                "muted")
        elif k == "table":
            table(sl, sd["rows"], sd["weights"], MX, top + Inches(0.05), SW - 2 * MX, 13 if len(sd["rows"]) <= 6 else 12)
            if sd.get("note"):
                box(sl, MX, SH - Inches(0.95), SW - 2 * MX, Inches(0.35), sd["note"], 10, "muted")

    prs.core_properties.title = f"عرض بيانات مشروع — {meta['short']}"
    prs.core_properties.author = "Castlix"
    _embed_fonts(prs)
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------
# PDF (نفس الشرائح، 16:9)
# ---------------------------------------------------------------------------
PW, PH = 960.0, 540.0          # صفحة 16:9 بحجم الشريحة
SCALE = 1.4                    # نرسم بإحداثيات أصغر ثم نكبّر، فتظهر مكونات تقرير A4 بحجم مناسب للشرائح
VW, VH = PW / SCALE, PH / SCALE
PMX = 32.0


class _AnnualBars:
    """أعمدة الإيراد وEBITDA سنوياً (Flowable بسيط)."""

    def __new__(cls, data, height=230):
        from reportlab.platypus import Flowable

        class Bars(Flowable):
            def wrap(self, aw, ah):
                self.width, self.height = aw, height
                return aw, height

            def draw(self):
                c = self.canv
                vals = [v for _, r, e in data for v in (r, e)] + [0.0]
                lo, hi = min(vals), max(vals)
                span = (hi - lo) or 1.0
                top, bot = self.height - 26, 18
                Y = lambda v: bot + (v - lo) / span * (top - bot)  # noqa: E731
                gw = self.width / len(data)
                bw = min(gw * 0.3, 26)
                c.setStrokeColor(BORDER)
                c.setLineWidth(0.6)
                c.line(0, Y(0), self.width, Y(0))
                c.setFont(FONT, 8)
                for i, (lab, r, e) in enumerate(data):
                    cx = gw * (i + 0.5)
                    for j, (v, col) in enumerate(((r, HEAD), (e, GOLD))):
                        x = cx - bw - 1 if j == 0 else cx + 1
                        c.setFillColor(col)
                        c.rect(x, min(Y(0), Y(v)), bw, abs(Y(v) - Y(0)), stroke=0, fill=1)
                    draw_rtl(c, lab, cx + 6, 4, FONT, 8.5, MUTED)
                c.setFillColor(HEAD)
                c.rect(self.width - 10, self.height - 10, 8, 8, stroke=0, fill=1)
                draw_rtl(c, "الإيراد", self.width - 14, self.height - 9, FONT, 8.5, INK)
                c.setFillColor(GOLD)
                c.rect(self.width - 70, self.height - 10, 8, 8, stroke=0, fill=1)
                draw_rtl(c, "EBITDA", self.width - 74, self.height - 9, FONT, 8.5, INK)

        return Bars()


class _BigTornado(TornadoChart):
    """مخطط الحساسية نفسه في التقرير، مكبّراً ليملأ الشريحة."""
    K = 1.45

    def wrap(self, aw, ah):
        _, h = super().wrap(aw / self.K, ah)
        return aw, h * self.K

    def draw(self):
        self.canv.scale(self.K, self.K)
        super().draw()


def _pdf(meta: Dict[str, str], slides: List[Dict[str, Any]]) -> bytes:
    from reportlab.lib.colors import HexColor, white
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Frame, KeepInFrame, Spacer, Table, TableStyle

    _register_fonts()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PW, PH))
    c.setTitle(f"عرض بيانات مشروع — {meta['short']}")
    c.setAuthor("Castlix")
    W = VW - 2 * PMX
    LEVEL = {"rose": ROSE, "amber": AMBER, "green": GREEN}

    def place(flows: Sequence[Any], x: float, y: float, w: float, h: float) -> None:
        f = Frame(x, y, w, h, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, showBoundary=0)
        f.addFromList([KeepInFrame(w, h, list(flows), mode="shrink")], c)

    def cells(rows):
        out = []
        for r_i, row in enumerate(rows):
            line = []
            for v in row:
                if isinstance(v, tuple):
                    col = LEVEL.get(LEVEL_HEX.get(v[1].strip(), ""), INK)
                    line.append(RTLText(v[1], size=9, font=FONT_BOLD, color=col, space_after=0, leading=14))
                else:
                    line.append(v)
            out.append(line)
        return out

    for n, sd in enumerate(slides, 1):
        k = sd["kind"]
        c.setFillColor(white)
        c.rect(0, 0, PW, PH, stroke=0, fill=1)
        c.scale(SCALE, SCALE)
        right = VW - PMX
        if k == "cover":
            for r, col in ((260, "#FBF8F2"), (195, "#F7F1E6"), (130, "#F2EADB")):
                c.setFillColor(HexColor(col))
                c.circle(0, VH, r * 0.72, stroke=0, fill=1)
            c.setFillColor(HexColor("#F3F6FA"))
            c.circle(VW + 14, -14, 165, stroke=0, fill=1)
            c.setFillColor(GOLD)
            c.rect(right - 40, VH - 60, 40, 2, stroke=0, fill=1)
            c.setFont(FONT_BOLD, 17)
            c.setFillColor(HEAD)
            c.drawRightString(right, VH - 82, "Castlix")
            draw_rtl(c, "القلعة الرقمية  ·  جمع معلومات وبيانات السوق", right, VH - 97, FONT, 8, GOLD)
            draw_rtl(c, "عرض بيانات مشروع مبدئية", right, VH - 150, FONT_BOLD, 10, GOLD)
            place([RTLText(meta["short"], size=26, font=FONT_BOLD, color=HEAD, leading=38, space_after=0)],
                  PMX, VH - 250, W, 92)
            c.setStrokeColor(GOLD_LINE)
            c.setLineWidth(0.7)
            c.line(right - 270, 92, right, 92)
            place([RTLText(f"**الموقع:** {meta['location']}", size=9, color=MUTED, bold_color=HEAD, space_after=1),
                   RTLText(f"**التاريخ:** {meta['date']}", size=9, color=MUTED, bold_color=HEAD)], PMX, 34, W, 52)
            c.showPage()
            continue
        if k == "closing":
            c.setFillColor(GOLD)
            c.rect(VW / 2 - 20, VH / 2 + 56, 40, 2, stroke=0, fill=1)
            place([RTLText(sd["title"], size=26, font=FONT_BOLD, color=HEAD, align="center", leading=36),
                   Spacer(1, 6),
                   RTLText(sd["text"], size=9, color=MUTED, align="center", leading=15)],
                  105, VH / 2 - 50, VW - 210, 104)
            c.setFont(FONT_BOLD, 10)
            c.setFillColor(HEAD)
            c.drawCentredString(VW / 2, 56, "Castlix")
            c.showPage()
            continue

        # الإطار: وسم، عنوان، تذييل
        c.setFillColor(GOLD)
        c.rect(right - 32, VH - 24, 32, 1.6, stroke=0, fill=1)
        draw_rtl(c, sd.get("kicker", ""), right, VH - 37, FONT_BOLD, 8, GOLD)
        place([RTLText(sd["title"], size=17, font=FONT_BOLD, color=HEAD, leading=24, space_after=0)],
              PMX, VH - 70, W, 28)
        c.setStrokeColor(GOLD_LINE)
        c.setLineWidth(0.6)
        c.line(PMX, 27, right, 27)
        c.setFont(FONT_BOLD, 6.5)
        c.setFillColor(HEAD)
        c.drawRightString(right, 17, "Castlix")
        draw_rtl(c, f"{meta['short']}  ·  {meta['date']}", right - 32, 17, FONT, 6, MUTED)
        c.setFont(FONT, 6.5)
        c.setFillColor(MUTED)
        c.drawString(PMX, 17, str(n))

        top, bottom = VH - 82, 36
        H = top - bottom
        note = [RTLText(sd["note"], size=7, color=MUTED, space_after=0)] if sd.get("note") else []
        if k == "verdict":
            col, bg = VERDICT_COLORS.get(sd["code"], (HEAD, BLUE_PALE))
            panel = Table([[[RTLText("قراءة المؤشرات بقواعد ثابتة قابلة للتدقيق", size=7.5, color=MUTED, space_after=1),
                             RTLText(sd["verdict"], size=17, font=FONT_BOLD, color=col, leading=25, space_after=1),
                             RTLText(_trim(sd["text"], 260) or "لا توجد ملاحظات إضافية على المؤشرات.", size=9.5,
                                     leading=15, space_after=0)]]], colWidths=[W])
            panel.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("LINEAFTER", (0, 0), (-1, -1), 3, col),
                                       ("LEFTPADDING", (0, 0), (-1, -1), 18), ("RIGHTPADDING", (0, 0), (-1, -1), 18),
                                       ("TOPPADDING", (0, 0), (-1, -1), 14), ("BOTTOMPADDING", (0, 0), (-1, -1), 12)]))
            place([panel, Spacer(1, 16), kpi_cards(sd["kpis"], W)], PMX, bottom, W, H)
        elif k == "points":
            size = 12.5 if len(sd["points"]) <= 4 else 11.5
            place([RTLText(p, size=size, leading=size * 1.7, space_after=size * 0.75, bullet="•", bold_color=HEAD)
                   for p in sd["points"]], PMX, bottom, W, H - 6)
        elif k == "financial":
            tw = W * 0.56
            tbl = rtl_table(sd["table"], [3.4, 1.3, 1.3, 1.3], tw, size=8.5, first_bold=True)
            right_col = [tbl]
            left_col = [_AnnualBars(sd["annual"], 165)] if sd["annual"] else []
            grid = Table([[left_col, "", right_col]], colWidths=[W - tw - 16, 16, tw])
            grid.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                      ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0)]))
            place([kpi_cards(sd["kpis"], W), Spacer(1, 12), grid, Spacer(1, 6)] + note, PMX, bottom, W, H)
        elif k == "tornado":
            place([_BigTornado(sd["items"], sd["base"]), Spacer(1, 10)] + note, PMX, bottom, W, H)
        elif k == "table":
            size = 9.5 if len(sd["rows"]) <= 6 else 8.5
            t = rtl_table(cells(sd["rows"]), sd["weights"], W, size=size)
            t.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
            place([t, Spacer(1, 10)] + note, PMX, bottom, W, H)
        c.showPage()
    c.save()
    return buf.getvalue()


# ---------------------------------------------------------------------------
def _notes(sd: Dict[str, Any], meta: Dict[str, str]) -> str:
    """نص الشريحة في ملاحظات المتحدث، ليبقى قابلاً للنسخ والبحث رغم أن الشريحة صورة."""
    k = sd["kind"]
    if k == "cover":
        return f"{meta['short']}\nالموقع: {meta['location']}\nالتاريخ: {meta['date']}"
    lines = [sd.get("title", "")]
    if k == "verdict":
        lines += [sd["verdict"], sd["text"]] + [f"{a}: {b}" for a, b in sd["kpis"]]
    elif k == "points":
        lines += [f"• {_plain(p)}" for p in sd["points"]]
    elif k == "financial":
        lines += [f"{a}: {b}" for a, b in sd["kpis"]] + [" | ".join(r) for r in sd["table"]]
    elif k == "table":
        lines += [" | ".join(c[1] if isinstance(c, tuple) else str(c) for c in r) for r in sd["rows"]]
    elif k == "tornado":
        lines += [clean(i.get("label", "")) for i in sd["items"]]
    if sd.get("text") and k == "closing":
        lines.append(sd["text"])
    if sd.get("note"):
        lines.append(sd["note"])
    return "\n".join(x for x in lines if x)


def _pptx_from_pdf(pdf: bytes, meta: Dict[str, str], slides: List[Dict[str, Any]], scale: float = 2.0) -> bytes:
    """PowerPoint شرائحه صور شرائح PDF نفسها: الخط والتصميم متطابقان على أي جهاز أو برنامج،
    لأن معظم البرامج (معاينة الجوال، Keynote، وبعض نسخ PowerPoint) تتجاهل الخطوط المضمّنة."""
    import pypdfium2 as pdfium
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    doc = pdfium.PdfDocument(pdf)
    try:
        for i, sd in enumerate(slides):
            img = doc[i].render(scale=scale).to_pil()
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            buf.seek(0)
            sl = prs.slides.add_slide(prs.slide_layouts[6])
            sl.shapes.add_picture(buf, 0, 0, prs.slide_width, prs.slide_height)
            sl.notes_slide.notes_text_frame.text = _notes(sd, meta)
    finally:
        doc.close()
    prs.core_properties.title = f"عرض بيانات مشروع — {meta['short']}"
    prs.core_properties.author = "Castlix"
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def build_deck(project: str, location: str, capital: str, draft=None, editable: bool = False, **kw) -> Deck:
    """يبني العرض بصيغتي PPTX وPDF من نفس المحتوى. متزامن: استدعِه عبر asyncio.to_thread.

    editable=False (الافتراضي): شرائح PowerPoint صور مطابقة لملف PDF بخط Tajawal.
    editable=True: نصوص وجداول ورسوم قابلة للتعديل (يظهر الخط صحيحاً فقط حيث يتوفر Tajawal)."""
    meta, slides = build_slides(project, location, capital, draft, **kw)
    pdf = _pdf(meta, slides)
    pptx = _pptx(meta, slides) if editable else _pptx_from_pdf(pdf, meta, slides)
    return Deck(pptx=pptx, pdf=pdf, slides=len(slides))
