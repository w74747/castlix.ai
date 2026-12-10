"""وكيل الفرضيات وبيانات الدولة: لا رقم بلا مصدر، وفحوص المعقولية، وأثر الفرضيات على النموذج."""
from agents.assumptions_agent import AssumptionExtractor, build_overrides, validate_assumptions
from agents.finance import FinancialModelingAgent, default_assumptions, params_for
from agents.finance_core import run_model
from utils import country_data

FINDINGS = [
    {"url": "https://ncsi.gov.om/x", "title": "NCSI prices", "content": "price 4.2", "official": True},
    {"url": "https://blog.example.com/y", "title": "Blog", "content": "cost 1.9", "official": False},
]


def test_resolve_country():
    assert country_data.resolve_country("مسقط، سلطنة عمان")["iso3"] == "OMN"
    assert country_data.resolve_country("Riyadh")["iso3"] == "SAU"
    assert country_data.resolve_country("المريخ") is None


def test_macro_overrides_with_world_bank(monkeypatch):
    vals = {"FP.CPI.TOTL.ZG": (1.2, "2025"), "FR.INR.LEND": (6.0, "2025")}
    monkeypatch.setattr(country_data, "_wb_value", lambda iso3, ind, years=1: vals.get(ind))
    ov, notes = country_data.macro_overrides("صحار")
    assert abs(ov["inflation"]["base"] - 0.012) < 1e-9 and ov["inflation"]["confidence"] == "High"
    assert abs(ov["interest"]["base"] - 0.06) < 1e-9 and "worldbank" in ov["interest"]["source"]
    assert ov["tax"]["base"] == 0.15 and "pwc" in ov["tax"]["source"]


def test_sources_drive_confidence():
    data = {"unit": "لتر", "assumptions": {
        "price": {"base": 4.2, "down": 4.0, "up": 4.5, "source_ref": 1},
        "var_cost": {"base": 1.9, "down": 2.1, "up": 1.8, "source_ref": 2},
        "util_y1": {"base": 0.5, "down": 0.4, "up": 0.6, "source_ref": None, "rationale": "معيار القطاع"},
        "fixed_opex": {"base": 50_000, "down": 55_000, "up": 45_000, "source_ref": 99},
    }}
    ov, warns, unit = validate_assumptions(data, FINDINGS, 1_000_000)
    assert unit == "لتر"
    assert ov["price"]["confidence"] == "High" and "ncsi.gov.om" in ov["price"]["source"]
    assert ov["var_cost"]["confidence"] == "Medium"
    # الوضع الصارم (الافتراضي): ما لا مصدر له لا يُقدَّر، بل يُرفض ويوسم «غير متوفر»
    assert "util_y1" not in ov and "fixed_opex" not in ov
    assert any("غير متوفر" in w and "الاستغلال" in w for w in warns)
    assert any("غير متوفر" in w and "مصدر غير موجود" in w for w in warns)
    assert ov["price"]["unit"] == "USD/لتر"


def test_legacy_mode_allows_labelled_estimates(monkeypatch):
    import config
    monkeypatch.setattr(config, "STRICT_SOURCING", False)
    data = {"assumptions": {
        "util_y1": {"base": 0.5, "source_ref": None, "rationale": "معيار القطاع"},
        "fixed_opex": {"base": 50_000, "source_ref": 99},
    }}
    ov, warns, _ = validate_assumptions(data, FINDINGS, 1_000_000)
    assert ov["util_y1"]["confidence"] == "Low" and "تقدير تحليلي" in ov["util_y1"]["source"]
    assert ov["fixed_opex"]["confidence"] == "Low" and any("غير موجود" in w for w in warns)
    from agents.assumptions_agent import system_prompt
    assert "يجوز التقدير التحليلي" in system_prompt()


def test_rejects_nonsense():
    data = {"assumptions": {
        "price": {"base": 5, "source_ref": 1},
        "var_cost": {"base": 7, "source_ref": 2},       # تكلفة أعلى من السعر
        "util_y1": {"base": 55, "source_ref": None},    # 55 بدل 0.55
    }}
    ov, warns, _ = validate_assumptions(data, FINDINGS, 1_000_000)
    assert "price" not in ov and "var_cost" not in ov and "util_y1" not in ov
    assert len(warns) >= 2


def test_scenarios_ordered_by_direction():
    data = {"assumptions": {"var_cost": {"base": 2, "down": 1.5, "up": 2.5, "source_ref": 2}}}
    ov, _, _ = validate_assumptions(data, FINDINGS, None)
    assert ov["var_cost"]["down"] == 2.5 and ov["var_cost"]["up"] == 1.5  # المتشائم = تكلفة أعلى


def test_overrides_change_the_model():
    class FakeGateway:
        def generate_with_failover(self, **kw):
            return ('{"unit": "وجبة", "assumptions": {"price": {"base": 6, "down": 5.5, "up": 6.5, "source_ref": 1},'
                    '"var_cost": {"base": 2.4, "down": 2.6, "up": 2.2, "source_ref": 2}}}')

    ov, _ = build_overrides("مطعم", "مسقط", 300_000, FINDINGS, extractor=AssumptionExtractor(FakeGateway()))
    generic = run_model(params_for(default_assumptions(300_000, "x"), "base"))["metrics"]
    sourced_items = default_assumptions(300_000, "x", ov)
    sourced = run_model(params_for(sourced_items, "base"))["metrics"]
    assert sourced["revenue_y1"] != generic["revenue_y1"]
    assert {a.key: a for a in sourced_items}["price"].confidence == "High"
    res = FinancialModelingAgent().generate_financial_model("مطعم", "مسقط", "300 ألف دولار", None, ov)
    assert res.undocumented < len(sourced_items) - 1
