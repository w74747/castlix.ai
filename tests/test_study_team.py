"""فريق الوكلاء وتقرير الدراسة: التوصية بقواعد ثابتة، تنظيف الإحالات، التدقيق والتصحيح، وبناء ملف Word."""
import io
import json

from docx import Document

from agents.finance import FinancialModelingAgent
from agents.study_team import AUDITOR_PROMPT, PLANNER_PROMPT, RISK_PROMPT, StudyTeam, check_citations, recommend
from utils.report_builder import build_feasibility_docx

FINDINGS = [
    {"url": "https://ncsi.gov.om/a", "title": "NCSI", "content": "الطلب 1000 طن", "official": True},
    {"url": "https://example.com/b", "title": "Blog", "content": "السعر 4 دولار", "official": False},
]


class FakeGateway:
    def __init__(self):
        self.calls = []

    def available_any(self):
        return True

    def generate_with_failover(self, prompt, system_prompt, tracker=None, max_tokens=None, **kw):
        self.calls.append(system_prompt[:30])
        if system_prompt == PLANNER_PROMPT:
            return json.dumps({"sector": "أغذية", "business_model": "تصنيع وبيع", "key_questions": {"market": ["ما حجم الطلب؟"]},
                               "search_queries": ["q1"]}, ensure_ascii=False)
        if system_prompt == RISK_PROMPT:
            return json.dumps({"risks": [{"risk": "تقلب أسعار المواد", "category": "تشغيلية", "likelihood": "متوسط",
                                          "impact": "مرتفع", "mitigation": "عقود توريد", "refs": [1, 9]}]}, ensure_ascii=False)
        if system_prompt == AUDITOR_PROMPT:
            # أول تدقيق فقط يطلب تصحيح قسم السوق
            return json.dumps({"issues": [{"section": "market", "severity": "high", "issue": "رقم بلا إحالة", "fix": "أضف [1]"}]},
                              ensure_ascii=False)
        return "### عنوان\nالطلب 1000 طن [1] والسعر 4 دولار [2] وحقيقة مخترعة [7].\n- نقطة"


def test_recommendation_rules():
    assert recommend({"npv_tv": -5, "irr_tv": 0.05}, 0.10, 0, 18)["code"] == "NO_GO"
    assert recommend({"npv_tv": 5, "irr_tv": 0.2, "min_dscr": 1.5}, 0.10, 2, 18)["code"] == "GO"
    assert recommend({"npv_tv": 5, "irr_tv": 0.2, "min_dscr": 1.0}, 0.10, 2, 18)["code"] == "CONDITIONAL"
    assert recommend({"npv_tv": 5, "irr_tv": 0.2, "min_dscr": 2.0}, 0.10, 15, 18)["code"] == "CONDITIONAL"


def test_invalid_citations_removed():
    out = check_citations("أ [1] ب [5] ج [2]", 2)
    assert "[5]" not in out["text"] and out["invalid"] == [5] and out["valid"] == 2


def test_team_writes_audits_and_builds_docx():
    fin = FinancialModelingAgent().generate_financial_model("مصنع", "صحار", "1 مليون دولار")
    gw = FakeGateway()
    msgs = []
    draft = StudyTeam(gateway=gw, max_workers=2).run(
        "مصنع", "صحار", "1 مليون دولار", FINDINGS, fin.metrics, fin.scenarios, fin.tornado,
        fin.undocumented, fin.total_assumptions, 0.10, progress=msgs.append,
    )
    # «مصنع» نشاط تصنيعي: يُضاف فصل الصناعات التحويلية من المواد الخام المحلية
    assert set(draft.sections) == {"market", "technical", "legal", "hr", "value_chain", "financial"}
    assert all("[7]" not in v for v in draft.sections.values())          # الإحالة لمصدر غير موجود حُذفت
    assert draft.risks and draft.risks[0]["refs"] == [1]                  # الإحالة 9 غير صالحة حُذفت
    assert any("صُحِّح" in n for n in draft.qa_notes)                    # جولة التصحيح بعد التدقيق
    assert draft.recommendation["code"] in {"GO", "CONDITIONAL", "NO_GO"}
    assert msgs  # رسائل التقدم وصلت

    raw = build_feasibility_docx("مصنع", "صحار", "1 مليون دولار", draft, fin.metrics, fin.scenarios,
                                 fin.tornado, fin.assumptions, FINDINGS)
    doc = Document(io.BytesIO(raw))
    text = "\n".join(p.text for p in doc.paragraphs)
    for heading in ("ملخص البيانات", "بيانات السوق والمنافسة", "البيانات والتقديرات المالية", "المخاطر وخطط التخفيف",
                    "ملحق أ: سجل الفرضيات ومصادرها", "ncsi.gov.om"):
        assert heading in text
    assert len(doc.tables) >= 5
