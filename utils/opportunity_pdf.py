"""
opportunity_pdf.py — ملف PDF لتقرير «استكشاف الفرص في دولة» بهوية Castlix نفسها (utils/report_pdf).

الفصول: الملخص التنفيذي، الثروات والموارد، الاقتصاد والتجارة، مصفوفة تقييم الفرص، بطاقات الفرص،
الممكنات والقيود، الخطوات التالية، والملاحق (المنهجية وسجل المصادر).
المصادر تظهر في تذييل كل صفحة كما في ملف بيانات المشروع.
"""
from __future__ import annotations

import io
from typing import Any, Dict, List, Optional

from reportlab.pdfbase import pdfmetrics
from reportlab.lib.colors import HexColor, white
from reportlab.platypus import CondPageBreak, Flowable, KeepTogether, NextPageTemplate, PageBreak, Spacer

import config_branding as brand
from agents.opportunity_scan import CRITERIA, NO_EVIDENCE_CAP, RISK_PENALTY, SECTION_BRIEFS
from utils import report_pdf as rp
from utils.country_profile import INDICATOR_GROUPS, fmt_value
from utils.report_pdf import (AMBER, AMBER_PALE, BLUE_PALE, FONT, FONT_BOLD, GOLD, GOLD_LINE, GOLD_PALE, GREEN,
                              GREEN_PALE, HEAD, MARGIN_X, MUTED, PAGE_H, PAGE_W, ROSE, RTLText, Rule, _draw_line,
                              _tokens, _wrap, callout, clean, draw_rtl, kpi_cards, render_markdown, rtl_table)

CHAPTERS = [
    ("exec", "الملخص التنفيذي", "أين تكمن ميزة الدولة، وأبرز الفرص حسب مصفوفة التقييم."),
    ("resources", "الثروات والموارد الطبيعية", "الطاقة والمعادن والأرض والمياه والمنتجات الزراعية."),
    ("economy", "الاقتصاد والتجارة ومناخ الاستثمار", "حجم الاقتصاد وهيكله، وما تصدّره الدولة وما تستورده."),
    ("matrix", "مصفوفة تقييم الفرص", "كل الفرص المرشحة بدرجاتها على المعايير الخمسة والمخاطر."),
    ("cards", "بطاقات الفرص", "تفاصيل الفرص الأعلى ترتيباً: الدليل والسوق والممكنات وخطوات التحقق."),
    ("enablers", "الممكنات والقيود", "البنية التحتية وقوة العمل والمخاطر التي تؤثر في التنفيذ."),
    ("next", "الخطوات التالية", "كيف تنتقل من فرصة مرشحة إلى ملف بيانات مشروع."),
    ("appx", "الملاحق", "منهجية التقييم وسجل المصادر."),
]
CARDS = 6


def _tier_color(total: float):
    return (GREEN, GREEN_PALE) if total >= 70 else ((AMBER, AMBER_PALE) if total >= 50 else (ROSE, HexColor("#FCEEEE")))


class ScoreBars(Flowable):
    """أعمدة أفقية لدرجات الفرص من 100، الاسم يميناً والدرجة يساراً."""

    def __init__(self, items: List[Dict[str, Any]]):
        super().__init__()
        self.items = items[:12]

    def wrap(self, aw, ah):
        self.width = aw
        self.height = 18 * len(self.items) + 6
        return aw, self.height

    def draw(self):
        c = self.canv
        label_w = self.width * 0.42
        bar_w = self.width - label_w - 40
        y = self.height - 14
        for op in self.items:
            title = f"{op['rank']}. {clean(op['title'])}"
            toks = _tokens(title, FONT, FONT_BOLD, 8.5, HEAD)
            lines = _wrap(toks, label_w - 6)
            line = lines[0] if lines else toks
            _draw_line(c, line, self.width, y)
            col, _bg = _tier_color(op["total"])
            right = self.width - label_w
            c.setFillColor(HexColor("#EEF2F7"))
            c.rect(right - bar_w, y - 2, bar_w, 9, stroke=0, fill=1)
            c.setFillColor(col)
            w = bar_w * max(0.0, min(op["total"], 100.0)) / 100.0
            c.rect(right - w, y - 2, w, 9, stroke=0, fill=1)
            c.setFont(FONT_BOLD, 8.5)
            c.setFillColor(HEAD)
            c.drawRightString(right - bar_w - 6, y - 1, f"{op['total']:.0f}")
            y -= 18


class _ScanDoc(rp._Doc):
    def __init__(self, buf, meta):
        super().__init__(buf, meta)
        self.subject = "استكشاف الفرص في دولة"

    def _cover(self, c, doc):
        m = self.meta
        c.saveState()
        c.setFillColor(white)
        c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
        for r, col in ((250, "#FBF8F2"), (190, "#F7F1E6"), (130, "#F2EADB")):
            c.setFillColor(HexColor(col))
            c.circle(70, PAGE_H - 60, r, stroke=0, fill=1)
        c.setFillColor(HexColor("#F3F6FA"))
        c.circle(PAGE_W + 40, 120, 210, stroke=0, fill=1)
        c.setFillColor(GOLD)
        c.rect(PAGE_W - MARGIN_X - 46, PAGE_H - 70, 46, 2.2, stroke=0, fill=1)
        right = PAGE_W - MARGIN_X
        c.setFont(FONT_BOLD, 20)
        c.setFillColor(HEAD)
        c.drawRightString(right, PAGE_H - 100, "Castlix")
        draw_rtl(c, "القلعة الرقمية  ·  جمع معلومات وبيانات السوق", right, PAGE_H - 118, FONT, 9, GOLD)

        tag = "استكشاف الفرص"
        tw = pdfmetrics.stringWidth(rp._shape(tag), FONT_BOLD, 8.5) + 22
        top = PAGE_H * 0.55
        c.setStrokeColor(GOLD)
        c.setFillColor(GOLD_PALE)
        c.setLineWidth(0.8)
        c.roundRect(right - tw, top, tw, 20, 3, stroke=1, fill=1)
        draw_rtl(c, tag, right - 11, top + 6.5, FONT_BOLD, 8.5, GOLD)
        y = top - 56
        _draw_line(c, _tokens(f"فرص المشاريع في {m['country']}", FONT_BOLD, FONT_BOLD, 28, HEAD), right, y)
        y -= 30
        draw_rtl(c, "مسح أولي للفرص المبنية على الثروات والموارد والمؤشرات الاقتصادية", right, y, FONT, 12.5, GOLD)
        if m.get("focus"):
            y -= 22
            draw_rtl(c, f"التركيز: {clean(m['focus'])[:90]}", right, y, FONT, 10, MUTED)

        y = 150
        c.setStrokeColor(GOLD_LINE)
        c.line(MARGIN_X, y + 34, PAGE_W - MARGIN_X, y + 34)
        cols = [("الدولة", m["country"]), ("الفرص المرشحة", str(m["n_ops"])),
                ("المصادر الرسمية", f"{m['official']} من {m['sources']}"), ("تاريخ الإصدار", m["date"])]
        cw = (PAGE_W - 2 * MARGIN_X) / len(cols)
        for i, (lab, val) in enumerate(cols):
            x = right - i * cw
            draw_rtl(c, lab, x, y + 16, FONT_BOLD, 7.5, GOLD)
            for k, line in enumerate(_wrap(_tokens(clean(val), FONT_BOLD, FONT_BOLD, 10, HEAD), cw - 12)[:2]):
                _draw_line(c, line, x, y - k * 13)
        y = 92
        for line in _wrap(_tokens(clean(brand.DISCLAIMER_TEXT), FONT, FONT_BOLD, 7.5, MUTED), PAGE_W - 2 * MARGIN_X):
            _draw_line(c, line, right, y)
            y -= 12
        c.restoreState()


def _ind_rows(profile: Dict[str, List[Dict[str, Any]]], groups: List[str]) -> List[List[str]]:
    rows = [["المؤشر", "القيمة", "السنة"]]
    for g in groups:
        for r in profile.get(g) or []:
            rows.append([r["label"], fmt_value(r["value"], r["unit"]), str(r["year"] or "—")])
    return rows


def _ref(findings: List[Dict[str, Any]], topic: str) -> str:
    """إحالة إلى أول مقتطف بالموضوع المطلوب (لتظهر مصادر الجداول في تذييل الصفحة)."""
    for i, f in enumerate(findings, 1):
        if f.get("topic") == topic:
            return f" [{i}]"
    return ""


def build_scan_pdf(draft, findings: List[Dict[str, Any]], profile: Dict[str, List[Dict[str, Any]]],
                   notes: Optional[List[str]] = None) -> bytes:
    rp._register_fonts()
    notes = list(notes or []) + list(getattr(draft, "notes", None) or [])
    rp._SRC.clear()
    rp._SRC.update({i: f for i, f in enumerate(findings, 1)})
    rp._PAGE_REFS.clear()
    country = draft.country.get("name_ar") or draft.country.get("iso3", "")
    ops = list(draft.opportunities or [])
    signals = draft.signals or {}
    official = sum(1 for f in findings if f.get("official"))
    meta = {"title": f"استكشاف الفرص — {country}", "short": f"استكشاف الفرص في {country}", "country": country,
            "focus": draft.focus, "n_ops": len(ops), "official": official, "sources": len(findings),
            "date": rp.ar_date(), "location": country, "capital": "", "verdict": "", "code": "", "project": ""}
    W = PAGE_W - 2 * MARGIN_X
    chapters = [c for c in CHAPTERS if c[0] not in ("matrix", "cards") or ops]

    def build(pages: Dict[str, int]) -> bytes:
        story: List[Flowable] = [NextPageTemplate("body"), PageBreak()]
        num = {k: i for i, (k, _t, _d) in enumerate(chapters, 1)}

        def chapter(key: str) -> None:
            _k, title, intro = next(c for c in chapters if c[0] == key)
            story.append(PageBreak())

            def rec(p, key=key):
                pages.setdefault(key, p - 1)

            story.append(RTLText(f"القسم {num[key]:02d}", size=8.5, font=FONT_BOLD, color=GOLD, space_after=0, on_draw=rec))
            story.append(RTLText(title, size=19, font=FONT_BOLD, color=HEAD, space_after=2, leading=28))
            story.append(RTLText(intro, size=10, color=MUTED, space_after=0))
            story.append(Rule(space=7))

        def sub(text: str, note: str = "") -> None:
            story.append(CondPageBreak(90))
            story.append(RTLText(text, size=12.5, font=FONT_BOLD, color=HEAD, space_after=2 if note else 4))
            if note:
                story.append(RTLText(note, size=9, color=MUTED, space_after=5))

        # ---- المحتويات ----
        story.append(rp.label("المحتويات"))
        story.append(RTLText("ما الذي يحتويه هذا الملف", size=19, font=FONT_BOLD, color=HEAD, leading=28, space_after=2))
        story.append(RTLText(f"مسح أولي لفرص المشاريع في {country} انطلاقاً من ثرواتها ومواردها الطبيعية وموادها الخام "
                             "ومؤشراتها الاقتصادية وهيكل تجارتها، من مصادر رسمية ودولية قدر الإمكان.", size=10, color=MUTED))
        story.append(Spacer(1, 8))
        toc = [[RTLText(f"{i:02d}", size=10, font=FONT_BOLD, color=GOLD, space_after=0),
                [RTLText(t, size=11, font=FONT_BOLD, color=HEAD, space_after=0), RTLText(d, size=8.5, color=MUTED, space_after=0)],
                RTLText(str(pages.get(k, "")), size=10, color=MUTED, space_after=0, align="left")]
               for i, (k, t, d) in enumerate(chapters, 1)]
        story.append(rtl_table(toc, [0.6, 8, 0.8], W, header=False, zebra=False))
        story.append(Spacer(1, 10))
        story.append(callout("قبل أن تقرأ", [
            RTLText("هذا مسح أولي آلي للفرص، وليس دراسة جدوى ولا توصية استثمارية. الفرص **مرشحة للدراسة**، وترتيبها "
                    "يأتي من مصفوفة تقييم بأوزان ثابتة معلنة في الملاحق، لا من رأي النموذج اللغوي.", size=9.5, space_after=4,
                    bold_color=HEAD),
            RTLText("الحقيقة تتبعها إحالة رقمية لمصدرها، وما يبدأ بـ استنتاج: تفسير للحقائق، و تعذّر التحقق تعني أن "
                    "المعلومة غير متاحة في المصادر فلم يوضع مكانها رقم تقديري.", size=9.5, space_after=0, bold_color=HEAD)], W))

        # ---- الملخص التنفيذي ----
        chapter("exec")
        gdp = next((r for r in profile.get("economy") or [] if r["code"] == "NY.GDP.MKTP.CD"), None)
        pop = next((r for r in profile.get("economy") or [] if r["code"] == "SP.POP.TOTL"), None)
        rents = next((r for r in profile.get("resources") or [] if r["code"] == "NY.GDP.TOTL.RT.ZS"), None)
        story += [kpi_cards([
            ("الناتج المحلي" + (f" ({gdp['year']})" if gdp else ""), fmt_value(gdp["value"], "usd") if gdp else "—"),
            ("السكان" + (f" ({pop['year']})" if pop else ""), fmt_value(pop["value"], "n") if pop else "—"),
            ("ريع الموارد الطبيعية من الناتج", fmt_value(rents["value"], "%") if rents else "—"),
            ("الصادرات السلعية" + (f" ({signals.get('exports_year')})" if signals.get("exports_year") else ""),
             fmt_value(signals["exports_total"], "usd") if signals.get("exports_total") else "—"),
        ], W), Spacer(1, 12)]
        if draft.executive:
            story += render_markdown(draft.executive, W)
        if ops:
            story += [Spacer(1, 6), CondPageBreak(120)]
            sub("أبرز الفرص حسب مصفوفة التقييم")
            rows = [["#", "الفرصة", "القطاع", "الدرجة", "التصنيف"]]
            for op in ops[:5]:
                col, _bg = _tier_color(op["total"])
                rows.append([str(op["rank"]), clean(op["title"]), clean(op.get("sector", "")), f"{op['total']:.0f}/100",
                             RTLText(op["tier"], size=8.5, font=FONT_BOLD, color=col, space_after=0)])
            story.append(rtl_table(rows, [0.35, 3.2, 1.4, 0.8, 1.1], W, size=8.5))

        # ---- الموارد ----
        chapter("resources")
        if profile.get("resources") or profile.get("land"):
            sub("مؤشرات الموارد الرسمية" + _ref(findings, "wb_resources"),
                "ريع الموارد = قيمة إنتاج المورد بالأسعار العالمية ناقص تكلفة استخراجه، كنسبة من الناتج (البنك الدولي).")
            story += [rtl_table(_ind_rows(profile, ["resources", "land"]), [3, 1.4, 0.7], W, size=8.5, first_bold=True),
                      Spacer(1, 10)]
        prods = signals.get("products") or []
        if prods:
            sub("أكبر المنتجات الزراعية والحيوانية بالكمية" + _ref(findings, "faostat"))
            story += [rtl_table([["المنتج", "الإنتاج (طن)", "السنة"]] + [
                [p["item"], f"{p['tonnes']:,.0f}", p["year"]] for p in prods], [3, 1.4, 0.7], W, size=8.5),
                Spacer(1, 10)]
        if draft.sections.get("resources"):
            story += render_markdown(draft.sections["resources"], W, skip_title=SECTION_BRIEFS["resources"]["title"])

        # ---- الاقتصاد والتجارة ----
        chapter("economy")
        if profile.get("economy") or profile.get("structure"):
            sub("المؤشرات الاقتصادية" + _ref(findings, "wb_economy"))
            story += [rtl_table(_ind_rows(profile, ["economy", "structure"]), [3, 1.4, 0.7], W, size=8.5, first_bold=True),
                      Spacer(1, 10)]
        for key, title, topic in (("top_exports", "أكبر الصادرات حسب فصول النظام المنسق", "comtrade_X"),
                                  ("top_imports", "أكبر الواردات حسب فصول النظام المنسق", "comtrade_M")):
            rows = signals.get(key) or []
            if rows:
                year = signals.get("exports_year" if key == "top_exports" else "imports_year")
                sub(f"{title} ({year})" + _ref(findings, topic))
                story += [rtl_table([["الفصل", "البيان", "القيمة", "الحصة"]] + [
                    [r["hs"], r["name"], fmt_value(r["value"], "usd"), f"{r['share']:.0%}"] for r in rows],
                    [0.6, 3, 1.4, 0.7], W, size=8.5), Spacer(1, 10)]
        gaps = signals.get("value_add_gaps") or []
        if gaps:
            sub("فجوات القيمة المضافة" + _ref(findings, "comtrade_gaps"),
                "مادة خام تُصدَّر بينما تُستورد منتجاتها المصنعة في السنة نفسها: أقوى دليل رقمي على فرصة تصنيع محلي.")
            story += [rtl_table([["سلسلة القيمة", "صادرات الخام", "واردات المصنعات"]] + [
                [g["chain"], fmt_value(g["raw_exports"], "usd"), fmt_value(g["processed_imports"], "usd")] for g in gaps],
                [3, 1.3, 1.3], W, size=8.5), Spacer(1, 10)]
        if profile.get("trade"):
            sub("هيكل التجارة السلعية" + _ref(findings, "wb_trade"))
            story += [rtl_table(_ind_rows(profile, ["trade"]), [3, 1.4, 0.7], W, size=8.5, first_bold=True), Spacer(1, 10)]
        if draft.sections.get("economy"):
            story += render_markdown(draft.sections["economy"], W, skip_title=SECTION_BRIEFS["economy"]["title"])

        # ---- مصفوفة التقييم ----
        if "matrix" in num:
            chapter("matrix")
            story.append(ScoreBars(ops))
            story.append(Spacer(1, 10))
            head = ["#", "الفرصة", "المورد", "الطلب", "الفجوة", "الممكنات", "الحوافز", "المخاطر", "الدرجة"]
            rows = [head]
            for op in ops:
                col, _bg = _tier_color(op["total"])
                rows.append([str(op["rank"]), clean(op["title"])]
                            + [str(op["scores"][k]["score"]) for k, _l, _w in CRITERIA]
                            + [str(op["risk"]["score"]),
                               RTLText(f"{op['total']:.0f}" + ("*" if op.get("capped") else ""), size=8.5,
                                       font=FONT_BOLD, color=col, space_after=0)])
            story.append(rtl_table(rows, [0.35, 2.6] + [0.8] * 5 + [0.8, 0.75], W, size=8))
            story.append(RTLText(
                "الدرجات من 1 إلى 5 لكل معيار، والمخاطر من 1 (منخفضة) إلى 5 (مرتفعة جداً). الدرجة الكلية من 100 = المتوسط المرجّح "
                "للمعايير (" + "، ".join(f"{lab} {w:.0%}" for _k, lab, w in CRITERIA) + f") ناقص {RISK_PENALTY:.0f} نقاط عن كل درجة "
                f"مخاطر فوق 3. * فرصة بلا مصدر موثق، فسُقفت درجتها عند {NO_EVIDENCE_CAP:.0f}.", size=8.5, color=MUTED,
                space_before=5))

        # ---- بطاقات الفرص ----
        if "cards" in num:
            chapter("cards")
            for op in ops[:CARDS]:
                col, bg = _tier_color(op["total"])
                refs = " ".join(f"[{r}]" for r in op.get("refs") or [])
                body: List[Flowable] = [
                    RTLText(f"{op['total']:.0f}/100 · {op['tier']} · {clean(op.get('sector', ''))}", size=9,
                            font=FONT_BOLD, color=col, space_after=4),
                    RTLText(clean(op.get("thesis", "")) + (f" {refs}" if refs and refs not in op.get("thesis", "") else ""),
                            size=10, space_after=4),
                ]
                for lab, key in (("المورد الأساسي", "resource_base"), ("السوق المستهدف", "target_market"),
                                 ("الحجم", "scale")):
                    if op.get(key):
                        body.append(RTLText(f"**{lab}:** {clean(op[key])}", size=9.5, space_after=2, bold_color=HEAD))
                story += [CondPageBreak(330), callout(f"{op['rank']}. {clean(op['title'])}", body, W, bg=bg, accent=col),
                          Spacer(1, 6)]
                rows = [["المعيار", "الدرجة", "السبب"]] + [
                    [lab, str(op["scores"][k]["score"]), clean(op["scores"][k].get("why") or "—")] for k, lab, _w in CRITERIA]
                rows.append(["المخاطر", str(op["risk"]["score"]), clean(op["risk"].get("why") or "—")])
                story += [rtl_table(rows, [1.8, 0.6, 5], W, size=8.5, first_bold=True), Spacer(1, 4)]
                for lab, key in (("ما يلزم لنجاحها", "enablers_needed"), ("أول خطوات التحقق", "next_steps")):
                    items = [x for x in (op.get(key) or []) if isinstance(x, str) and x.strip()]
                    if items:
                        story.append(RTLText(lab, size=10, font=FONT_BOLD, color=GOLD, space_before=4, space_after=2))
                        story += [RTLText(x, size=9.5, bullet="•", space_after=2) for x in items[:5]]
                story.append(Spacer(1, 14))
            if len(ops) > CARDS:
                story.append(RTLText(f"بقية الفرص ({len(ops) - CARDS}) بدرجاتها في مصفوفة التقييم.", size=9, color=MUTED))

        # ---- الممكنات والقيود ----
        chapter("enablers")
        if profile.get("enablers"):
            sub("مؤشرات البنية التحتية وقوة العمل" + _ref(findings, "wb_enablers"))
            story += [rtl_table(_ind_rows(profile, ["enablers"]), [3, 1.4, 0.7], W, size=8.5, first_bold=True),
                      Spacer(1, 10)]
        if draft.sections.get("enablers"):
            story += render_markdown(draft.sections["enablers"], W, skip_title=SECTION_BRIEFS["enablers"]["title"])

        # ---- الخطوات التالية ----
        chapter("next")
        story.append(RTLText("كل فرصة في هذا الملف مرشحة للدراسة، وتحتاج قبل أي قرار إلى ملف بيانات مشروع تفصيلي: "
                             "حجم الطلب والأسعار والمنافسين، وتسعير المعدات والإنشاء بنداً بنداً، ونموذج مالي بثلاثة سيناريوهات.",
                             size=10.5))
        if ops:
            story.append(RTLText("لبدء جمع بيانات أي فرصة أرسل في المحادثة الأمر المقابل لها:", size=10.5))
            story.append(rtl_table([["الفرصة", "الأمر"]] + [[clean(op["title"]), f"/study {op['rank']}"] for op in ops[:5]],
                                   [4, 1.2], W, size=9.5))

        # ---- الملاحق ----
        chapter("appx")
        sub("ملحق أ: منهجية التقييم")
        story += [rtl_table([["المعيار", "الوزن", "ما يقيسه"]] + [
            [lab, f"{w:.0%}", desc] for (_k, lab, w), desc in zip(CRITERIA, (
                "هل المادة الخام أو المورد متاح محلياً وبأي حجم",
                "حجم السوق المحلي والإقليمي والتصديري للمنتج",
                "مادة خام تُصدَّر ومصنّعها يُستورد، أو واردات كبيرة يمكن إحلالها",
                "الكهرباء والنقل والموانئ والعمالة اللازمة للفرصة",
                "أولوية القطاع في خطط الدولة وحوافزها المعلنة"))],
            [1.8, 0.6, 4], W, size=8.5), Spacer(1, 4),
            RTLText("يقترح النموذج اللغوي الفرص ودرجاتها مع سبب ومصدر لكل درجة، ثم يُحسب الترتيب بالقاعدة أعلاه آلياً. "
                    "الإشارات الرقمية (فجوات القيمة المضافة وأكبر الواردات) محسوبة مباشرة من بيانات Comtrade الرسمية.",
                    size=9, color=MUTED, space_after=8)]
        sub("ملحق ب: سجل المصادر", f"المصادر الرسمية والدولية: {official} من {len(findings)}.")
        rows = [["#", "المصدر", "الموقع", "رسمي"]]
        for i, f in enumerate(findings, 1):
            url = f.get("url") or ""
            host = url.split("/")[2].replace("www.", "") if "://" in url else ""
            rows.append([str(i), clean(f.get("title", ""))[:140], host, "نعم" if f.get("official") else "—"])
        story.append(rtl_table(rows, [0.4, 4.2, 1.6, 0.5], W, size=7.5))
        if notes:
            sub("ملحق ج: ملاحظات على البيانات")
            story += [RTLText(n, size=8.5, bullet="•", space_after=2) for n in notes]

        buf = io.BytesIO()
        _ScanDoc(buf, meta).build(story)
        return buf.getvalue()

    pages: Dict[str, int] = {}
    build(pages)
    return build(dict(pages))
