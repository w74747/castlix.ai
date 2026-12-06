"""تحسينات ما يهم المستثمر: رأس المال العامل في الاستثمار الأولي، وتكلفة لا تقل عن ثمن المادة الخام."""
from agents.assumptions_agent import validate_assumptions
from agents.finance_core import Params, run_model
from agents.study_team import recommend

# أرقام تجربة السمسم في تشاد (ديسمبر 2026)
SESAME = Params(capex=616_880, capacity=2_680, util_y1=0.5, util_step=0.12, util_max=0.9, price=2_443,
                price_growth=0.02, var_cost=1_589.75, fixed_opex=470_000, inflation=0.027, wacc=0.20,
                debt_share=0.5, interest=0.07, tenor=5, tax=0.35, dep_life=10, nwc_pct=0.40, terminal_g=0.02, grace=1)


def test_working_capital_funded_before_sales():
    r = run_model(SESAME)
    m, s = r["metrics"], r["series"]
    wc0 = SESAME.capacity * SESAME.util_y1 * SESAME.price * SESAME.nwc_pct
    assert abs(m["initial_wc"] - wc0) < 1e-6
    assert abs(m["total_investment"] - (SESAME.capex + wc0)) < 1e-6
    assert abs(s["fcf"][0] + SESAME.capex + wc0) < 1e-6
    # كانت تغطية خدمة الدين ‎-39x لأن مخزون السنة الأولى خُصم من تدفقها؛ الآن موجبة
    assert m["min_dscr"] > 1


FINDINGS = [{"title": "FAOSTAT", "url": "u", "content": "سعر المنتج (المزرعة) 1,598 دولار/طن", "official": True},
            {"title": "Tridge", "url": "u", "content": "tahini 2.97-7.20 USD/kg"}]


def _data(raw=None):
    return {
        "unit": "طن منتج",
        "product_mix": [
            {"product": "زيت", "share": 0.3, "price": 4200, "var_cost": 3100, "source_ref": 2},
            {"product": "طحينة", "share": 0.35, "price": 3100, "var_cost": 1870, "source_ref": 2},
            {"product": "كسب", "share": 0.35, "price": 280, "var_cost": 15},
        ],
        "raw_material": raw,
        "assumptions": {"price": {"base": 2443, "down": 2100, "up": 2800},
                        "var_cost": {"base": 1590, "down": 1900, "up": 1400}},
    }


def test_var_cost_raised_to_raw_material_cost():
    raw = {"name": "بذور السمسم", "price": 1598, "source_ref": 1, "input_per_unit": 1.12, "other_var_cost": 160}
    out, warns, _ = validate_assumptions(_data(raw), FINDINGS, None)
    floor = 1598 * 1.12 + 160
    vc = out["var_cost"]
    assert abs(vc["base"] - floor) < 1e-6
    assert vc["down"] > vc["base"] > vc["up"]
    assert abs(sum(m["share"] * m["var_cost"] for m in vc["mix"]) - floor) < 1e-6   # المزيج يتبع الحد
    assert vc["source"].startswith("تكلفة مبنية من ثمن المادة الخام")
    assert any("رُفعت" in w for w in warns)


def test_var_cost_kept_when_above_raw_cost():
    raw = {"name": "بذور", "price": 500, "source_ref": 1, "input_per_unit": 1.0, "other_var_cost": 0}
    out, warns, _ = validate_assumptions(_data(raw), FINDINGS, None)
    assert out["var_cost"]["base"] < 1600 and not any("رُفعت" in w for w in warns)


def test_raw_cost_above_price_is_kept_as_a_finding():
    raw = {"name": "بذور", "price": 3000, "source_ref": 1, "input_per_unit": 1.0, "other_var_cost": 0}
    out, warns, _ = validate_assumptions(_data(raw), FINDINGS, None)
    assert out["var_cost"]["base"] >= out["price"]["base"]          # لا يُحذف: هذه نتيجة لا خطأ
    assert any("خاسر" in w for w in warns)


def test_terminal_value_dependence_is_not_positive():
    m = {"npv_tv": 1_858_884, "npv_explicit": -194_926, "irr_tv": 0.499, "min_dscr": 3.0, "tv_dependent": True}
    rec = recommend(m, 0.20, 0, 10)
    assert rec["code"] == "CONDITIONAL" and "5 سنوات" in rec["conditions"]
