"""ترقية جودة البيانات: معدل خصم بمخاطر الدولة، وحد القيمة النهائية، وفترة السماح، وبيانات Comtrade، وتصفية المصادر."""
from dataclasses import replace

from agents.finance import FinancialModelingAgent, default_assumptions, params_for
from agents.finance_core import run_model
from agents.study_team import StudyDraft, metrics_block
from utils import country_data, trade_data
from utils.report_pdf import _cited_refs, render_markdown


def test_wacc_includes_country_risk():
    ov, _ = country_data.macro_overrides("تشاد")
    assert 0.19 < ov["wacc"]["base"] < 0.24 and ov["wacc"]["confidence"] == "Medium"   # متوسط دول الجوار
    assert ov["tax"]["base"] == 0.35
    ov, _ = country_data.macro_overrides("سلطنة عمان")       # بلا قطاع: متوسط السوق
    assert abs(ov["wacc"]["base"] - (0.0837 + 0.0285 + 0.02)) < 1e-9 and ov["wacc"]["confidence"] == "High"
    ov, _ = country_data.macro_overrides("تشاد", "مصنع استخلاص زيت السمسم")   # قطاع الصناعات الغذائية
    assert abs(ov["wacc"]["base"] - (0.0666 + (0.0971 + 0.1295) / 2 + 0.02)) < 1e-9
    assert "Food Processing" in ov["wacc"]["source"] and "Damodaran" in ov["wacc"]["source"]


def test_country_names_do_not_collide():
    assert country_data.resolve_country("الصومال")["iso3"] == "SOM"
    assert country_data.resolve_country("مالي")["iso3"] == "MLI"
    assert country_data.resolve_country("شمال عمان")["iso3"] == "OMN"


def test_terminal_value_never_negative_and_share_reported():
    p = params_for(default_assumptions(1_000_000, "u"), "base")
    bad = run_model(replace(p, price=p.var_cost * 1.01))       # مشروع خاسر
    assert bad["series"]["tv"][5] == 0.0
    assert bad["metrics"]["npv_tv"] == bad["metrics"]["npv_explicit"]
    good = run_model(p)["metrics"]
    assert good["tv_share"] is None or 0 <= good["tv_share"] <= 1.5


def test_grace_period_delays_principal():
    p = params_for(default_assumptions(1_000_000, "u"), "base")
    s = run_model(replace(p, grace=2))["series"]
    assert s["repay"][1] == 0 and s["repay"][2] == 0 and s["repay"][3] > 0


def test_writers_get_annual_table():
    fin = FinancialModelingAgent().generate_financial_model("مصنع", "تشاد", "1 مليون دولار")
    assert len(fin.metrics["annual"]) == 5
    block = metrics_block(fin.metrics, fin.scenarios, fin.tornado, 1, 19, 0.2)
    assert "الجدول السنوي" in block and "السنة 5" in block


def test_comtrade_mirror_and_importers(monkeypatch):
    def fake_get(params):
        if params.get("flowCode") == "X":
            return []                                     # تشاد لا تعلن صادراتها
        if params.get("partnerCode") == 148:
            return [{"reporterCode": 156, "reporterDesc": "China", "primaryValue": 60e6, "netWgt": 40e6},
                    {"reporterCode": 818, "reporterDesc": "Egypt", "primaryValue": 20e6, "netWgt": 15e6}]
        return [{"reporterCode": 392, "reporterDesc": "Japan", "primaryValue": 30e6, "netWgt": 4e6},
                {"reporterCode": 842, "reporterDesc": "USA", "primaryValue": 70e6, "netWgt": 11e6}]
    monkeypatch.setattr(trade_data, "_get", fake_get)
    out = trade_data.trade_findings(["120740", "bad"], "TCD", "تشاد")
    assert len(out) == 2 and all(f["official"] for f in out)
    assert "بيانات المرآة" in out[0]["content"] and "China" in out[0]["content"] and "1,455 دولار للطن" in out[0]["content"]
    assert "USA" in out[1]["content"].split("أكبر المستوردين")[1].split("؛")[0]


def test_only_cited_sources_and_title_dedupe():
    draft = StudyDraft(plan={}, sections={"market": "نص [2] و[5]"}, risks=[{"refs": [7]}], executive="[1]",
                       recommendation={"verdict": "x", "code": "GO"})
    assert _cited_refs(draft, [{"source": "[3] t — u"}], "") == {1, 2, 3, 5, 7}
    flows = render_markdown("## بيانات السوق والمنافسة\nنص", 400, skip_title="بيانات السوق والمنافسة")
    assert len(flows) == 1
