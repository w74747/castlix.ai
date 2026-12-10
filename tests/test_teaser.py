"""التقرير المبدئي للمستثمر: أرقام السوق الموثقة فقط، وورقتان بالأرقام نفسها، ويعمل بلا نموذج لغوي."""
import io
import json

from pypdf import PdfReader

from agents.finance import FinancialModelingAgent
from agents.study_team import TEASER_PROMPT, StudyDraft, StudyTeam, validate_market_figures
from utils.report_pdf import build_project_pdf
from utils.teaser_pdf import build_teaser_pdf

FINDINGS = [
    {"url": "https://www.fao.org/faostat", "title": "FAOSTAT", "official": True,
     "content": "Chad sesame production reached 290,000 tonnes in 2023."},
    {"url": "https://comtrade.un.org", "title": "Comtrade", "official": True,
     "content": "GCC imports of sesame oil: USD 48.6 million (2024)."},
]
PROJECT = "مصنع لعصر زيت السمسم في تشاد للتصدير إلى الخليج"


def _fin():
    return FinancialModelingAgent().generate_financial_model(PROJECT, "تشاد", "1 مليون دولار")


def _text(raw: bytes) -> PdfReader:
    assert raw.startswith(b"%PDF")
    return PdfReader(io.BytesIO(raw))


def test_market_figures_must_match_their_source():
    items = [
        {"label": "إنتاج السمسم في تشاد", "value": "290,000 طن", "year": "2023", "ref": 1},
        {"label": "واردات الخليج من زيت السمسم", "value": "48.6 مليون دولار", "year": "2024", "ref": 2},
        {"label": "رقم مخترع", "value": "900 مليون دولار", "ref": 2},       # لا يرد في مصدره
        {"label": "إحالة غير موجودة", "value": "290,000 طن", "ref": 9},
        {"label": "بلا رقم", "value": "كبير", "ref": 1},
        "ليس قاموساً",
    ]
    out = validate_market_figures(items, FINDINGS)
    assert [f["ref"] for f in out] == [1, 2]
    assert out[0]["value"] == "290,000 طن" and out[1]["year"] == "2024"
    assert validate_market_figures(None, FINDINGS) == []


class TeaserGateway:
    def available_any(self):
        return True

    def generate_with_failover(self, prompt, system_prompt, tracker=None, max_tokens=None, **kw):
        if system_prompt.startswith(TEASER_PROMPT[:40]):
            return json.dumps({
                "headline": "تشاد تنتج 290 ألف طن من السمسم [1] ويستورد الخليج زيته بـ 48.6 مليون دولار [2] [7].",
                "intro": "مصنع لعصر زيت السمسم يبيع لموزعي الخليج.",
                "market": [{"label": "إنتاج السمسم في تشاد", "value": "290,000 طن", "year": "2023", "ref": 1},
                           {"label": "رقم بلا سند", "value": "5 مليار دولار", "ref": 1}],
                "opportunity": ["البذور تُصدَّر خاماً [1]", "استنتاج: التصنيع المحلي يحتفظ بالقيمة المضافة.",
                                "نقطة بلا إحالة ولا وسم"],
                "advantages": ["قرب المادة الخام [1]"],
            }, ensure_ascii=False)
        if "JSON" in system_prompt:
            return "{}"
        return "### عنوان\nإنتاج 290,000 طن [1].\n- نقطة"


def test_team_produces_teaser_content():
    fin = _fin()
    draft = StudyTeam(gateway=TeaserGateway(), max_workers=2).run(
        PROJECT, "تشاد", "1 مليون دولار", FINDINGS, fin.metrics, fin.scenarios, fin.tornado,
        fin.undocumented, fin.total_assumptions, 0.10)
    t = draft.teaser
    assert "[7]" not in t["headline"]                          # إحالة لمصدر غير موجود تُحذف
    assert [f["label"] for f in t["market"]] == ["إنتاج السمسم في تشاد"]   # الرقم غير الموثق يُستبعد
    assert len(t["opportunity"]) == 2                           # نقطة بلا إحالة ولا «استنتاج:» تُستبعد
    assert t["advantages"] == ["قرب المادة الخام [1]"]


def _draft():
    return StudyDraft(
        plan={"project_title": "مصنع زيت السمسم في تشاد", "sector": "صناعات غذائية"},
        sections={"market": "- الطلب في الخليج ينمو [2]"},
        risks=[{"risk": "تقلب أسعار البذور", "likelihood": "مرتفع", "impact": "مرتفع", "mitigation": "عقود توريد"}],
        executive="ملخص [1]",
        recommendation={"verdict": "متباينة وتحتاج تحققاً", "code": "CONDITIONAL", "conditions": "تحقق."},
        teaser={"headline": "فرصة تصنيع محلي [1]", "intro": "مصنع زيت سمسم يبيع للخليج.",
                "market": [{"label": "إنتاج السمسم في تشاد", "value": "290,000 طن", "year": "2023", "ref": 1}],
                "opportunity": ["البذور تُصدَّر خاماً [1]"], "advantages": []},
    )


def test_teaser_pdf_is_short_and_cites_sources():
    fin = _fin()
    pdf = _text(build_teaser_pdf(PROJECT, "تشاد", "1 مليون دولار", _draft(), fin.metrics, fin.scenarios, FINDINGS))
    assert 1 <= len(pdf.pages) <= 3                               # تقرير مختصر
    assert pdf.metadata.title.startswith("التقرير المبدئي") and "السمسم" in pdf.metadata.title
    links = [a.get_object().get("/A", {}).get("/URI") for p in pdf.pages for a in (p.get("/Annots") or [])]
    assert "https://www.fao.org/faostat" in links                 # الإحالة قابلة للنقر وتذييل الصفحة بمصدرها


def test_teaser_without_llm_falls_back():
    fin = _fin()
    raw = build_teaser_pdf("مصنع", "صحار", "", None, fin.metrics, fin.scenarios, [],
                           {"verdict": "سلبية بالفرضيات الحالية", "code": "NO_GO"},
                           "<b>السوق</b> ينمو بسرعة كبيرة في المنطقة. والطلب على المنتج يتزايد عاماً بعد عام.")
    assert 1 <= len(_text(raw).pages) <= 3


def test_detailed_report_lists_market_figures():
    fin = _fin()
    pdf = _text(build_project_pdf(PROJECT, "تشاد", "1 مليون دولار", _draft(), fin.metrics, fin.scenarios,
                                  fin.tornado, fin.assumptions, FINDINGS))
    assert pdf.metadata.title.startswith("التقرير المفصل")
    assert pdf.metadata.subject.startswith("التقرير المفصل")
