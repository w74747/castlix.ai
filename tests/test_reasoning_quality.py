"""الاستنتاجات الموسومة، «تعذّر التحقق»، المعلومات الناقصة، والحساسية العكسية."""
import io
import json
from dataclasses import replace

from openpyxl import load_workbook
from pypdf import PdfReader

from agents.finance import FinancialModelingAgent, params_for
from agents.finance_core import describe_reverse, reverse_sensitivity, run_model, scale
from agents.study_team import (AUDITOR_PROMPT, COMMON_RULES, MISSING_PROMPT, PLANNER_PROMPT, RISK_PROMPT, StudyTeam,
                               fallback_missing, metrics_block, unverified_sentences)
from utils.report_pdf import CONCL, ROSE, _tokens, build_project_pdf


def _base_params():
    _, items, _, _ = FinancialModelingAgent().build_workbook("مصنع", "صحار", "1 مليون دولار")
    return params_for(items, "base")


def test_reverse_sensitivity_hits_targets():
    p = _base_params()
    base = run_model(p)["metrics"]
    rev = reverse_sensitivity(p)
    assert len(rev) == 3
    assert rev[0]["swing"] >= rev[1]["swing"] >= rev[2]["swing"]
    for r in rev:
        apply = (lambda c: scale(p, wacc_shift=c)) if r["kind"] == "pts" else (lambda c: scale(p, **{r["key"]: 1 + c}))
        m = run_model(apply(r["npv_drop"]))["metrics"]
        assert abs(m["npv_tv"] - 0.7 * base["npv_tv"]) < 0.001 * abs(base["npv_tv"])
        assert abs(run_model(apply(r["npv_zero"]))["metrics"]["npv_tv"]) < 0.001 * abs(base["npv_tv"])
        if r["irr_drop"] is not None:
            assert abs(run_model(apply(r["irr_drop"]))["metrics"]["irr_tv"] - 0.7 * base["irr_tv"]) < 1e-4
        # التغير اللازم للصفر أكبر من اللازم لانخفاض 30%
        assert abs(r["npv_zero"]) > abs(r["npv_drop"])
    assert describe_reverse(rev[0]).startswith("يكفي ")


def test_reverse_sensitivity_when_npv_negative():
    p = replace(_base_params(), price=_base_params().price * 0.6)
    assert run_model(p)["metrics"]["npv_tv"] < 0
    rev = reverse_sensitivity(p)
    for r in rev:
        assert r["npv_negative"] and r["npv_drop"] is None
    price = next((r for r in rev if r["key"] == "price"), None)
    assert price and price["npv_zero"] > 0                     # يلزم ارتفاع السعر لبلوغ التعادل
    assert "يرتفع صافي القيمة الحالية إلى الصفر" in describe_reverse(price, "npv_zero")


def test_reverse_in_excel_and_metrics_block():
    fin = FinancialModelingAgent().generate_financial_model("مصنع", "صحار", "1 مليون دولار")
    assert len(fin.reverse) == 3
    ws = load_workbook(io.BytesIO(fin.file_bytes))["Sensitivity"]
    text = " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
    assert "الحساسية العكسية" in text and "انخفاض NPV 30%" in text
    block = metrics_block(fin.metrics, fin.scenarios, fin.tornado, 1, 19, 0.1, fin.reverse)
    assert "الحساسية العكسية" in block and "يكفي" in block


def test_prompts_require_labels_and_unverified():
    assert "«استنتاج:»" in COMMON_RULES and "«تعذّر التحقق»" in COMMON_RULES
    assert "رقم تقديري" in COMMON_RULES
    assert "استنتاج" in AUDITOR_PROMPT and "تعذّر التحقق" in AUDITOR_PROMPT


def test_pdf_tokens_highlight_labels():
    toks = _tokens("استنتاج: الطلب ضعيف. حجم السوق: تعذّر التحقق من الرقم.", "Tajawal", "Tajawal-Bold", 10, None)
    assert toks[0].color == CONCL and toks[0].font == "Tajawal-Bold"
    roses = [t.raw for t in toks if t.color == ROSE]
    assert roses == ["تعذّر", "التحقق"]


def test_unverified_and_fallback():
    s = unverified_sentences({"market": "الطلب 5 طن [1]. حجم السوق المحلي: تعذّر التحقق. سطر آخر."})
    assert len(s) == 1 and "تعذّر التحقق" in s[0]
    p = _base_params()
    fin = FinancialModelingAgent().generate_financial_model("مصنع", "صحار", "1 مليون دولار")
    items = fallback_missing(fin.assumptions, reverse_sensitivity(p))
    assert items and all({"item", "impact", "why", "how"} <= set(i) for i in items)


class Gw:
    def available_any(self):
        return True

    def generate_with_failover(self, prompt, system_prompt, tracker=None, max_tokens=None, **kw):
        if system_prompt == PLANNER_PROMPT:
            return json.dumps({"sector": "أغذية", "key_questions": {}, "search_queries": []})
        if system_prompt == RISK_PROMPT:
            return json.dumps({"risks": []})
        if system_prompt == AUDITOR_PROMPT:
            return json.dumps({"issues": []})
        if system_prompt == MISSING_PROMPT:
            assert "الحساسية العكسية" in prompt and "تعذّر التحقق" in prompt
            return json.dumps({"items": [{"item": "حجم السوق المحلي", "impact": "مرتفع",
                                          "why": "يحدد الاستغلال", "how": "جهة الإحصاء"}]}, ensure_ascii=False)
        return "استنتاج: الطلب ينمو. الطلب 1000 طن [1]. حجم السوق المحلي: تعذّر التحقق."


def test_team_produces_missing_info_and_pdf_chapter():
    fin = FinancialModelingAgent().generate_financial_model("مصنع", "صحار", "1 مليون دولار")
    findings = [{"url": "https://ncsi.gov.om/a", "title": "NCSI", "content": "الطلب 1000 طن", "official": True}]
    draft = StudyTeam(gateway=Gw(), max_workers=2).run(
        "مصنع", "صحار", "1 مليون دولار", findings, fin.metrics, fin.scenarios, fin.tornado,
        fin.undocumented, fin.total_assumptions, 0.10, reverse=fin.reverse, assumptions=fin.assumptions)
    assert draft.missing_info[0]["item"] == "حجم السوق المحلي"
    assert any("وُسم" in n and "تعذّر التحقق" in n for n in draft.qa_notes)
    raw = build_project_pdf("مصنع", "صحار", "1 مليون دولار", draft, fin.metrics, fin.scenarios, fin.tornado,
                            fin.assumptions, findings, reverse=fin.reverse)
    assert len(PdfReader(io.BytesIO(raw)).pages) >= 10
