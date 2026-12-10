"""
teaser_pdf.py — «التقرير المبدئي»: ورقتان للمستثمر تعرّفان بالمشروع وحجم الفرصة وحجم السوق.

يُبنى من الأرقام والنصوص نفسها التي في التقرير المفصل (ملف PDF الآخر) فلا يختلف عنه رقم:
  - المؤشرات المالية من النموذج المالي مباشرة.
  - أرقام حجم السوق من وكيل التقرير المبدئي (agents/study_team._teaser)، وكل رقم منها طوبق مع نص مصدره.
  - وبلا نموذج لغوي يُبنى من ملخص السوق وأقسام الدراسة المتاحة.
مصادر كل صفحة في تذييلها كالتقرير المفصل.
"""
from __future__ import annotations

import io
from typing import Any, Dict, List, Optional, Tuple

from reportlab.lib.colors import HexColor, white
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Flowable, Frame, KeepTogether, NextPageTemplate,
                                PageTemplate, Spacer, Table, TableStyle)

import config_branding as brand
from agents.finance_core import payback_text
from utils import report_pdf as R
from utils.report_pdf import (AMBER, AMBER_PALE, BLUE_PALE, FONT, FONT_BOLD, FONT_MED, GOLD, GOLD_LINE, GOLD_PALE,
                              HEAD, INK, MUTED, VERDICT_COLORS, RTLText, Rule, _money, _neg, _pct, _register_fonts,
                              _tokens, _wrap, _draw_line, ar_date, callout, clean, draw_rtl, kpi_cards, rtl_table,
                              short_title)

PAGE_W, PAGE_H = R.PAGE_W, R.PAGE_H
MARGIN_X = R.MARGIN_X
HEADER_H = 150            # شريط العنوان أعلى الصفحة الأولى
TEASER_NAME = "التقرير المبدئي"


def _big(v: Optional[float]) -> str:
    """رقم مختصر للبطاقات: 2.4 مليون، 850 ألف."""
    if v is None:
        return "—"
    a = abs(v)
    txt = f"{a / 1e6:,.1f} مليون" if a >= 1e6 else f"{a / 1e3:,.0f} ألف" if a >= 1e4 else f"{a:,.0f}"
    return _neg(txt, v)


class _TeaserDoc(R._Doc):
    """قالب التقرير المبدئي: بلا غلاف مستقل، شريط عنوان في الصفحة الأولى، ومصادر كل صفحة في تذييلها."""

    def __init__(self, buf, meta: Dict[str, Any]):
        BaseDocTemplate.__init__(self, buf, pagesize=R.A4, leftMargin=MARGIN_X, rightMargin=MARGIN_X,
                                 topMargin=R.MARGIN_TOP, bottomMargin=R.MARGIN_BOTTOM, title=meta["title"],
                                 author="Castlix", subject=TEASER_NAME, creator="Castlix")
        self.meta = meta
        w = PAGE_W - 2 * MARGIN_X
        first = Frame(MARGIN_X, R.MARGIN_BOTTOM, w, PAGE_H - R.MARGIN_TOP - HEADER_H - R.MARGIN_BOTTOM, id="first",
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        body = Frame(MARGIN_X, R.MARGIN_BOTTOM, w, PAGE_H - R.MARGIN_TOP - R.MARGIN_BOTTOM, id="body",
                     leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates([PageTemplate("first", [first], onPage=self._first, onPageEnd=self._footnotes),
                               PageTemplate("body", [body], onPage=self._footer, onPageEnd=self._footnotes)])

    def _footer(self, c, doc):
        c.saveState()
        y = 34
        c.setStrokeColor(GOLD_LINE)
        c.setLineWidth(0.6)
        c.line(MARGIN_X, y + 12, PAGE_W - MARGIN_X, y + 12)
        right = PAGE_W - MARGIN_X
        c.setFont(FONT_BOLD, 8.5)
        c.setFillColor(HEAD)
        c.drawRightString(right, y, "Castlix")
        w = pdfmetrics.stringWidth("Castlix", FONT_BOLD, 8.5) + 6
        draw_rtl(c, f"{TEASER_NAME}  ·  {self.meta['short']}  ·  {self.meta['date']}", right - w, y, FONT, 7.5, MUTED)
        c.setFont(FONT, 8)
        c.setFillColor(MUTED)
        c.drawString(MARGIN_X, y, str(c.getPageNumber()))
        c.restoreState()

    def _first(self, c, doc):
        m = self.meta
        self._footer(c, doc)
        c.saveState()
        for r, col in ((190, "#FBF8F2"), (135, "#F7F1E6"), (85, "#F2EADB")):
            c.setFillColor(HexColor(col))
            c.circle(40, PAGE_H - 30, r, stroke=0, fill=1)
        right = PAGE_W - MARGIN_X
        top = PAGE_H - R.MARGIN_TOP
        c.setFont(FONT_BOLD, 15)
        c.setFillColor(HEAD)
        c.drawRightString(right, top - 8, "Castlix")
        # وسم الوثيقة
        tag = "تقرير مبدئي للمستثمر"
        tw = pdfmetrics.stringWidth(R._shape(tag), FONT_BOLD, 8.5) + 22
        c.setStrokeColor(GOLD)
        c.setFillColor(GOLD_PALE)
        c.setLineWidth(0.8)
        c.roundRect(right - tw, top - 40, tw, 19, 3, stroke=1, fill=1)
        draw_rtl(c, tag, right - 11, top - 34, FONT_BOLD, 8.5, GOLD)
        # العنوان
        y = top - 50
        for line in _wrap(_tokens(m["short"], FONT_BOLD, FONT_BOLD, 22, HEAD), PAGE_W - 2 * MARGIN_X)[:2]:
            y -= 30
            _draw_line(c, line, right, y)
        sub = "  ·  ".join(x for x in (m["location"], m.get("sector"), m["date"]) if x and x != "—")
        draw_rtl(c, sub, right, y - 20, FONT_MED, 10, GOLD)
        c.setStrokeColor(GOLD_LINE)
        c.setLineWidth(0.7)
        c.line(MARGIN_X, PAGE_H - R.MARGIN_TOP - HEADER_H + 10, right, PAGE_H - R.MARGIN_TOP - HEADER_H + 10)
        c.restoreState()


def _h(text: str) -> RTLText:
    return RTLText(text, size=13, font=FONT_BOLD, color=HEAD, space_after=3, space_before=4)


def _figure_cards(figs: List[Dict[str, Any]], W: float) -> Table:
    """بطاقات حجم السوق: الرقم كبير، وما يقيسه وسنته ومصدره تحته."""
    per_row = 2 if len(figs) in (2, 4) else min(len(figs), 3)
    gap = 8
    cw = (W - gap * (per_row - 1)) / per_row
    rows, widths = [], []
    for i in range(0, len(figs), per_row):
        chunk = figs[i:i + per_row]
        cells = []
        for f in chunk:
            year = f" ({clean(f['year'])})" if f.get("year") else ""
            cells.append([RTLText(clean(f["value"]), size=17, font=FONT_BOLD, color=HEAD, align="center",
                                  leading=24, space_after=1),
                          RTLText(f"{clean(f['label'])}{year} [{f['ref']}]", size=8.5, color=MUTED, align="center",
                                  leading=12, space_after=0)])
        cells += [""] * (per_row - len(chunk))
        row = []
        for j, c in enumerate(cells[::-1]):
            if j:
                row.append("")
            row.append(c)
        rows.append(row)
    for j in range(per_row):
        if j:
            widths.append(gap)
        widths.append(cw)
    t = Table(rows, colWidths=widths)
    st = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 9),
          ("BOTTOMPADDING", (0, 0), (-1, -1), 8), ("LEFTPADDING", (0, 0), (-1, -1), 6),
          ("RIGHTPADDING", (0, 0), (-1, -1), 6)]
    for r_i, row in enumerate(rows):
        for c_i in range(0, len(row), 2):
            if row[c_i] != "":
                st += [("BACKGROUND", (c_i, r_i), (c_i, r_i), GOLD_PALE),
                       ("LINEABOVE", (c_i, r_i), (c_i, r_i), 1.6, GOLD)]
        if r_i:
            st.append(("TOPPADDING", (0, r_i), (-1, r_i), 14))
    t.setStyle(TableStyle(st))
    return t


def teaser_content(project: str, draft=None, market_summary: str = "") -> Dict[str, Any]:
    """محتوى التقرير: من وكيل التقرير المبدئي إن وجد، وإلا من الملخص وأقسام الدراسة."""
    from agents.presentation import points
    t = dict((getattr(draft, "teaser", None) or {}) if draft else {})
    plan = (getattr(draft, "plan", None) or {}) if draft else {}
    sections = (getattr(draft, "sections", None) or {}) if draft else {}
    if not t.get("intro"):
        bm = clean(plan.get("business_model") or "")
        desc = clean(project)
        if len(desc) > 380:
            desc = desc[:380].rsplit(" ", 1)[0] + "…"
        t["intro"] = bm if bm and len(bm) > 30 else desc
    if not t.get("opportunity"):
        src = sections.get("market") or market_summary or (getattr(draft, "executive", "") if draft else "")
        t["opportunity"] = points(src, 4, 200)
    t.setdefault("market", [])
    t.setdefault("advantages", [])
    t.setdefault("headline", "")
    return t


def build_teaser_pdf(
    project: str,
    location: str,
    capital: str,
    draft=None,
    metrics: Optional[Dict[str, Any]] = None,
    scenarios: Optional[Dict[str, Dict[str, Any]]] = None,
    findings: Optional[List[Dict[str, Any]]] = None,
    recommendation: Optional[Dict[str, str]] = None,
    market_summary: str = "",
) -> bytes:
    _register_fonts()
    m, scenarios, findings = metrics or {}, scenarios or {}, findings or []
    R._SRC.clear()
    R._SRC.update({i: f for i, f in enumerate(findings, 1)})
    R._PAGE_REFS.clear()
    plan = (getattr(draft, "plan", None) or {}) if draft else {}
    reco = (draft.recommendation if draft else None) or recommendation or {"verdict": "يتطلب مراجعة",
                                                                           "code": "CONDITIONAL"}
    vcol, vbg = VERDICT_COLORS.get(reco.get("code", "CONDITIONAL"), (HEAD, BLUE_PALE))
    t = teaser_content(project, draft, market_summary)
    meta = {"short": short_title(project, plan, 70), "location": clean(location) or "—",
            "sector": clean(plan.get("sector", "")), "date": ar_date()}
    meta["title"] = f"{TEASER_NAME} — {meta['short']}"
    W = PAGE_W - 2 * MARGIN_X

    story: List[Flowable] = [NextPageTemplate("body")]
    if t["headline"]:
        story.append(RTLText(t["headline"], size=14, font=FONT_BOLD, color=HEAD, leading=22, space_after=6))
    if t["intro"] and clean(t["intro"]).strip(" .") != meta["short"].strip(" .…"):
        story.append(RTLText(t["intro"], size=10.5, color=INK, space_after=10))
    else:
        story.append(Spacer(1, 4))

    # ---- الفرصة بالأرقام ----
    total_inv = m.get("total_investment") or m.get("capex")
    pb = payback_text(m).split(" (")[0] if m else "—"
    story += [kpi_cards([
        ("الاستثمار المطلوب (دولار)", _big(total_inv)),
        ("إيراد السنة 5 (دولار)", _big(m.get("revenue_y5"))),
        ("العائد الداخلي 5 سنوات", _pct(m.get("irr_explicit"))),
        ("فترة الاسترداد", pb),
    ], W), Spacer(1, 12)]

    # ---- حجم السوق ----
    story.append(_h("حجم السوق"))
    if t["market"]:
        story += [_figure_cards(t["market"], W), Spacer(1, 4)]
    else:
        story.append(RTLText("لم يرد رقم موثق لحجم السوق في المصادر المتاحة، فلم يوضع مكانه تقدير. "
                             "بيانات الطلب والتجارة والأسعار المتاحة في فصل السوق بالتقرير المفصل.",
                             size=9.5, color=MUTED, space_after=4))

    # ---- لماذا هذه فرصة ----
    if t["opportunity"]:
        story.append(_h("لماذا هذه فرصة"))
        story += [RTLText(p, size=10, bullet="•", space_after=3, bold_color=HEAD) for p in t["opportunity"]]
    if t["advantages"]:
        story.append(_h("ما يميز المشروع"))
        story += [RTLText(p, size=10, bullet="•", space_after=3, bold_color=HEAD) for p in t["advantages"]]

    # ---- لمحة مالية ----
    annual = m.get("annual") or []
    if annual:
        rows = [["البند (دولار)"] + [f"السنة {r['year']}" for r in annual]]
        for lab, key in (("الإيراد", "revenue"), ("EBITDA", "ebitda"), ("صافي الربح", "ni")):
            rows.append([lab] + [_money(r.get(key)) for r in annual])
        down, up = scenarios.get("Downside") or {}, scenarios.get("Upside") or {}
        story += [CondPageBreak(150), _h("لمحة مالية"),
                  rtl_table(rows, [1.4] + [1] * len(annual), W, size=8.5, first_bold=True)]
        if down.get("irr_tv") is not None or up.get("irr_tv") is not None:
            story.append(RTLText(
                f"العائد الداخلي بافتراض الاستمرار: {_pct(m.get('irr_tv'))} في سيناريو الأساس، "
                f"ويتراوح بين {_pct(down.get('irr_tv'))} (متشائم) و{_pct(up.get('irr_tv'))} (متفائل). "
                f"هامش EBITDA في السنة الثالثة {_pct(m.get('ebitda_margin_y3'))}.", size=9, color=MUTED, space_before=4))
        story.append(Spacer(1, 8))

    # ---- قراءة المؤشرات وأهم المخاطر ----
    body = [RTLText(reco.get("verdict", ""), size=13, font=FONT_BOLD, color=vcol, space_after=2)]
    if reco.get("conditions"):
        body.append(RTLText(reco["conditions"], size=9, space_after=0))
    story += [KeepTogether([callout("قراءة المؤشرات", body, W, bg=vbg, accent=vcol)]), Spacer(1, 8)]
    risks = list(getattr(draft, "risks", None) or []) if draft else []
    if risks:
        order = {"مرتفع": 0, "متوسط": 1, "منخفض": 2}
        top = sorted(risks, key=lambda r: (order.get(r.get("impact"), 1), order.get(r.get("likelihood"), 1)))[:3]
        story.append(_h("أهم المخاطر وطرق تخفيفها"))
        for r in top:
            mit = clean(r.get("mitigation") or "")
            story.append(RTLText(f"**{clean(r.get('risk', ''))}:**" + (f" {mit}" if mit else ""),
                                 size=9.5, bullet="•", space_after=3, bold_color=HEAD))

    # ---- الخطوة التالية ----
    story += [Spacer(1, 8), callout("الخطوة التالية", [RTLText(
        "التفاصيل الكاملة في «التقرير المفصل» المرفق: تفصيل رأس المال بنداً بنداً، والسيناريوهات والحساسية، "
        "وشروط الفشل، والمخاطر، وسجل الفرضيات بمصادرها. والنموذج المالي في ملف Excel قابل للتعديل.",
        size=9.5, space_after=0)], W), Spacer(1, 8),
        Rule(space=4),
        RTLText(clean(brand.DISCLAIMER_TEXT) + " الأرقام بالدولار الأمريكي، والقيم السالبة بين قوسين.",
                size=7.5, color=MUTED, space_after=0)]

    buf = io.BytesIO()
    _TeaserDoc(buf, meta).build(story)
    return buf.getvalue()
