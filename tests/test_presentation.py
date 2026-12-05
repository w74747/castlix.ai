"""العرض التقديمي الداخلي: يُبنى بلا خدمة خارجية، بصيغتي PPTX وPDF، وبأرقام النموذج المالي نفسها."""
import io

from pptx import Presentation
from pypdf import PdfReader

from agents.finance import FinancialModelingAgent
from agents.presentation import build_deck, build_slides, points
from test_report_pdf import PROJECT, _draft


def _texts(pptx_bytes):
    prs = Presentation(io.BytesIO(pptx_bytes))
    out = []
    for sl in prs.slides:
        for sh in sl.shapes:
            if sh.has_text_frame:
                out.append(sh.text_frame.text)
            if sh.has_table:
                out += [c.text for r in sh.table.rows for c in r.cells]
    return prs, "\n".join(out)


def test_deck_with_team_draft():
    fin = FinancialModelingAgent().generate_financial_model(PROJECT, "سلطنة عُمان", "تقدير آلي")
    deck = build_deck(PROJECT, "سلطنة عُمان", "تقدير آلي", _draft(), metrics=fin.metrics, scenarios=fin.scenarios,
                      tornado=fin.tornado, findings=[{"url": "https://ncsi.gov.om/a", "title": "NCSI", "official": True}],
                      failure=fin.failure, assumptions=fin.assumptions, reverse=fin.reverse, editable=True)
    prs, text = _texts(deck.pptx)
    assert len(prs.slides) == deck.slides >= 10
    assert len(PdfReader(io.BytesIO(deck.pdf)).pages) == deck.slides       # الصيغتان من المحتوى نفسه
    assert "منصة ربط المتاجر" in text and "مجدٍ بشروط" in text
    assert "ncsi.gov.om" in text                                             # المصادر المستشهد بها
    # المؤشرات المالية تطابق النموذج
    npv = fin.metrics["npv_tv"]
    assert (f"{abs(npv) / 1e6:,.2f}M" if abs(npv) >= 1e6 else f"{abs(npv) / 1e3:,.0f}K") in text
    charts = [sh for sl in prs.slides for sh in sl.shapes if sh.has_chart]
    assert len(charts) == 2                                                  # الإيراد السنوي + الحساسية
    # النص عربي من اليمين لليسار
    assert 'rtl="1"' in prs.slides[1].shapes._spTree.xml
    assert "دراسة جدوى" not in text.replace("وليس دراسة جدوى", "")


def test_deck_without_llm():
    fin = FinancialModelingAgent().generate_financial_model("مصنع", "صحار", "1 مليون دولار")
    deck = build_deck("مصنع", "صحار", "1 مليون دولار", None, metrics=fin.metrics, scenarios=fin.scenarios,
                      tornado=fin.tornado, recommendation={"verdict": "سلبية", "code": "NO_GO"},
                      failure=fin.failure, assumptions=fin.assumptions, reverse=fin.reverse,
                      market_summary="<b>ملخص</b> السوق: الطلب على المنتج ينمو بثبات في السوق المحلي منذ سنوات.")
    assert deck.pptx[:2] == b"PK" and deck.pdf.startswith(b"%PDF") and deck.slides >= 6


def test_points_extraction():
    md = "## عنوان\n- **أ:** نقطة أولى طويلة بما يكفي [1]\n| x | y |\n|---|---|\n- نقطة ثانية طويلة بما يكفي [2]"
    assert points(md) == ["**أ:** نقطة أولى طويلة بما يكفي [1]", "نقطة ثانية طويلة بما يكفي [2]"]
    long = "كلمة " * 80 + "[3]"
    p = points(f"- {long}", maxlen=50)[0]
    assert p.endswith("… [3]") and len(p) < 60


def test_slides_kinds():
    fin = FinancialModelingAgent().generate_financial_model(PROJECT, "عُمان", "")
    _, slides = build_slides(PROJECT, "عُمان", "", _draft(), metrics=fin.metrics, scenarios=fin.scenarios,
                             tornado=fin.tornado)
    kinds = [s["kind"] for s in slides]
    assert kinds[0] == "cover" and kinds[1] == "verdict" and kinds[-1] == "closing"
    assert "financial" in kinds and "tornado" in kinds


def test_pptx_uses_and_embeds_pdf_font():
    """العرض بخط Tajawal نفسه المستخدم في PDF، والخط مضمّن (EOT) فيظهر على أي جهاز."""
    import struct
    import zipfile
    fin = FinancialModelingAgent().generate_financial_model("مصنع", "صحار", "1 مليون دولار")
    deck = build_deck("مصنع", "صحار", "1 مليون دولار", None, metrics=fin.metrics, scenarios=fin.scenarios,
                      tornado=fin.tornado, editable=True)
    z = zipfile.ZipFile(io.BytesIO(deck.pptx))
    pres = z.read("ppt/presentation.xml").decode()
    assert 'embedTrueTypeFonts="1"' in pres and 'typeface="Tajawal"' in pres
    assert "Arial" not in z.read("ppt/slides/slide2.xml").decode().replace('buFont typeface="Arial"', "")
    ttf = open("assets/fonts/Tajawal-Regular.ttf", "rb").read()
    eot = z.read("ppt/fonts/font1.fntdata")
    size, data_size, version, flags = struct.unpack("<4I", eot[:16])
    assert size == len(eot) and data_size == len(ttf) and version == 0x00020001 and flags == 0
    assert eot.endswith(ttf) and struct.unpack("<H", eot[34:36])[0] == 0x504C
    assert "application/x-fontdata" in z.read("[Content_Types].xml").decode()


def test_default_pptx_is_pdf_slides_as_images():
    """الافتراضي: كل شريحة صورة لصفحة PDF المقابلة (خط Tajawal على أي جهاز)، ونصها في ملاحظات المتحدث."""
    fin = FinancialModelingAgent().generate_financial_model(PROJECT, "سلطنة عُمان", "تقدير آلي")
    deck = build_deck(PROJECT, "سلطنة عُمان", "تقدير آلي", _draft(), metrics=fin.metrics, scenarios=fin.scenarios,
                      tornado=fin.tornado, failure=fin.failure)
    prs = Presentation(io.BytesIO(deck.pptx))
    assert len(prs.slides) == deck.slides == len(PdfReader(io.BytesIO(deck.pdf)).pages)
    for sl in prs.slides:
        pics = [sh for sh in sl.shapes if sh.shape_type == 13]
        assert len(pics) == 1 and pics[0].width == prs.slide_width and pics[0].height == prs.slide_height
        assert pics[0].image.size[0] >= 1900                                  # دقة 1920×1080
    notes = "\n".join(sl.notes_slide.notes_text_frame.text for sl in prs.slides)
    assert "منصة ربط المتاجر" in notes and "مجدٍ بشروط" in notes and "التقديرات المالية المبدئية" in notes
