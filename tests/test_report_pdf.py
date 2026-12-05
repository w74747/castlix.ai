"""تقرير PDF: يبنى بخلفية بيضاء وخط عربي مضمّن، ويعمل مع فريق الوكلاء أو بدونه."""
import io

from pypdf import PdfReader

from agents.finance import FinancialModelingAgent
from agents.study_team import StudyDraft
from utils.report_pdf import _money, _pct, build_project_pdf, short_title
from utils.text_fix import fix_mojibake

PROJECT = ("منصة طلب أونلاين وسيطة (Marketplace) تربط المتاجر بشركات التوصيل (3PL). مصادر الإيرادات: "
           "اشتراكات رمزية ورسوم خدمة 3%.")


def _draft():
    return StudyDraft(
        plan={"project_title": "منصة ربط المتاجر بشركات التوصيل", "sector": "تقنية"},
        sections={"market": "## الخلاصة\n- **نقطة:** نص [1]\n| أ | ب |\n|---|---|\n| 1 | 2 |\n> معادلة",
                  "technical": "نص", "legal": "نص", "hr": "نص", "financial": "1. أولاً\n2. ثانياً"},
        risks=[{"risk": "تسرب", "category": "سوقية", "likelihood": "مرتفع", "impact": "مرتفع",
                "mitigation": "حوافز", "refs": [1]}],
        executive="**مجدٍ بشروط.** سبب [1].", qa_notes=["ملاحظة"],
        recommendation={"verdict": "مجدٍ بشروط", "code": "CONDITIONAL", "conditions": "تحقق من الفرضيات."},
    )


def _pages(raw: bytes) -> PdfReader:
    assert raw.startswith(b"%PDF")
    return PdfReader(io.BytesIO(raw))


def test_pdf_with_team_draft():
    fin = FinancialModelingAgent().generate_financial_model(PROJECT, "سلطنة عُمان", "تقدير آلي")
    raw = build_project_pdf(PROJECT, "سلطنة عُمان", "تقدير آلي", _draft(), fin.metrics, fin.scenarios,
                                fin.tornado, fin.assumptions,
                                [{"url": "https://ncsi.gov.om", "title": "NCSI", "official": True}],
                                notes=["رأس المال تقديري."])
    pdf = _pages(raw)
    assert len(pdf.pages) >= 10                                   # غلاف + محتويات + 10 فصول
    assert "منصة ربط المتاجر" in pdf.metadata.title
    fonts = {str(f) for p in pdf.pages for f in (p["/Resources"].get("/Font") or {}).values()}
    assert fonts                                                  # الخط مضمّن


def test_pdf_without_llm_uses_market_summary():
    fin = FinancialModelingAgent().generate_financial_model("مصنع", "صحار", "1 مليون دولار")
    raw = build_project_pdf("مصنع", "صحار", "1 مليون دولار", None, fin.metrics, fin.scenarios, fin.tornado,
                                fin.assumptions, [], market_summary="<b>ملخص</b> السوق",
                                recommendation={"verdict": "غير مجدٍ", "code": "NO_GO"})
    assert len(_pages(raw).pages) >= 6


def test_helpers():
    assert short_title(PROJECT).startswith("منصة طلب أونلاين وسيطة")
    assert len(short_title("كلمة " * 50)) <= 72
    assert _money(-85639) == "(85,639)" and _pct(-0.238) == "(23.8%)" and _money(None) == "—"
    broken = "".join(chr(b) if b in (0x81, 0x8D, 0x8F, 0x90, 0x9D) else bytes([b]).decode("cp1252")
                     for b in "Top “3PL” Company".encode())
    assert fix_mojibake(broken) == "Top “3PL” Company"
    assert fix_mojibake("نص عادي") == "نص عادي"


def test_no_feasibility_or_confidential_wording():
    """الملف والبوت لا يصفان المخرجات بأنها دراسة جدوى ولا يحملان صيغة سرية أو استشارية."""
    import pathlib
    import re
    import config_branding as brand
    from agents.study_team import recommend
    for code_v in ({"npv_tv": -1}, {"npv_tv": 5, "irr_tv": 0.3, "min_dscr": 2}):
        assert "مجد" not in recommend(code_v, 0.1, 0, 18)["verdict"]
    assert "Advisory" not in brand.COMPANY_NAME_AR + brand.COMPANY_NAME_EN
    root = pathlib.Path(__file__).resolve().parent.parent
    for rel in ("bot.py", "utils/report_pdf.py", "agents/presentation.py"):
        text = (root / rel).read_text(encoding="utf-8")
        strings = re.findall(r'"([^"\n]*)"', text)
        visible = [x for x in strings if re.search(r"دراسة جدوى|سري|Advisory|استشار", x)]
        assert all("ليس" in x or "ليست" in x for x in visible), visible


def test_sources_are_page_footnotes_with_links():
    """المصادر تظهر في تذييل الصفحة التي استُخدمت فيها وروابطها قابلة للنقر، ولا يوجد ملحق مصادر مكدّس."""
    findings = [{"url": "https://ncsi.gov.om/a", "title": "NCSI", "official": True},
                {"url": "https://data.worldbank.org/b", "title": "World Bank", "official": True}]
    raw = build_project_pdf(PROJECT, "سلطنة عُمان", "تقدير آلي", _draft(), findings=findings)
    pdf = _pages(raw)
    uris = {}
    for i, p in enumerate(pdf.pages):
        for a in p.get("/Annots") or []:
            act = a.get_object().get("/A") or {}
            if act.get("/URI"):
                uris.setdefault(act["/URI"], set()).add(i)
    assert "https://ncsi.gov.om/a" in uris                       # [1] مستشهد به ⇐ رابط في الصفحة
    assert "https://data.worldbank.org/b" not in uris            # [2] غير مستشهد به ⇐ لا يظهر
    assert 0 not in uris["https://ncsi.gov.om/a"]                 # الغلاف بلا تذييل مصادر
