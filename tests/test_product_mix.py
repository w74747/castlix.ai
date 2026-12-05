"""مزيج المنتجات: التنقية، السعر والتكلفة المرجحان، ربط الإكسيل، التدقيق، وجدول PDF."""
import io
import os
import shlex
import subprocess
import tempfile

import pytest
from openpyxl import load_workbook

from agents.assumptions_agent import SYSTEM_PROMPT, parse_product_mix, validate_assumptions
from agents.finance import FinancialModelingAgent, ROW, params_for
from agents.finance_core import run_model
from agents.verifier import verify_overrides

RECALC = os.getenv("RECALC_CMD")
FINDINGS = [
    {"url": "https://comtradeplus.un.org/x", "title": "UN Comtrade", "content": "average 10,397 USD per ton chilled",
     "official": True},
    {"url": "https://b.com", "title": "dried", "content": "dried meat 14,200 USD per ton", "official": False},
]
DATA = {
    "unit": "طن",
    "product_mix": [
        {"product": "لحم بقري مبرد", "share": 0.7, "price": 8000, "var_cost": 5000, "source_ref": 1},
        {"product": "لحم مجفف", "share": 0.2, "price": 12000, "var_cost": 9000, "source_ref": 2},
        {"product": "لحم معلب", "share": 0.2, "price": 7000, "var_cost": 4000, "source_ref": None},
        {"product": "خاسر", "share": 0.1, "price": 100, "var_cost": 200},
    ],
    "assumptions": {"price": {"base": 8500, "down": 7650, "up": 9350, "source_ref": 1},
                    "var_cost": {"base": 5500, "down": 6050, "up": 5000, "source_ref": None},
                    "capacity": {"base": 3000, "down": 3000, "up": 3000}},
}


def test_prompt_has_export_and_mix_rules():
    assert "CIF" in SYSTEM_PROMPT and "product_mix" in SYSTEM_PROMPT
    assert "لا تستخدم سعر الجملة المحلي" in SYSTEM_PROMPT


def test_parse_mix_filters_and_normalises_shares():
    mix, warns = parse_product_mix(DATA["product_mix"], FINDINGS)
    assert [m["product"] for m in mix] == ["لحم بقري مبرد", "لحم مجفف", "لحم معلب"]
    assert abs(sum(m["share"] for m in mix) - 1) < 1e-9
    assert any("أُعيد توزيعها" in w for w in warns) and any("خاسر" in w for w in warns)
    assert parse_product_mix([DATA["product_mix"][0]], FINDINGS)[0] == []   # منتج واحد ليس مزيجاً


def test_weighted_price_replaces_llm_values():
    out, _, _ = validate_assumptions(DATA, FINDINGS, 1e6)
    mix = out["price"]["mix"]
    price = sum(m["share"] * m["price"] for m in mix)
    assert out["price"]["base"] == pytest.approx(price)
    assert out["price"]["down"] == pytest.approx(price * 0.9) and out["price"]["up"] == pytest.approx(price * 1.1)
    assert out["var_cost"]["base"] == pytest.approx(sum(m["share"] * m["var_cost"] for m in mix))
    assert out["price"]["source"].startswith("مزيج منتجات")
    assert out["price"]["confidence"] == "Medium"     # 75% من الحصص بمصدر


def test_verifier_checks_each_mix_price():
    out, _, _ = validate_assumptions(DATA, FINDINGS, 1e6)
    v, notes, rep = verify_overrides(out, FINDINGS, gateway=type("G", (), {"available_any": lambda s: False})())
    rows = {r["id"]: r for r in rep.rows}
    assert rows["price"]["status"] == "mix"
    assert rows["mix:1"]["status"] == "unchecked" or rows["mix:1"]["status"] in ("matched", "unsupported")
    assert not any(k.startswith("mix:") for k in v)            # المدخلات المؤقتة لا تتسرب للنموذج


def _fin():
    out, _, _ = validate_assumptions(DATA, FINDINGS, 1e6)
    return FinancialModelingAgent(), out


def test_workbook_links_inputs_to_mix_and_pdf_table():
    agent, ov = _fin()
    wb, items, _, _ = agent.build_workbook("لحوم", "تشاد", "1 مليون دولار", ov)
    assert "ProductMix" in wb.sheetnames
    assert wb["INPUTS"][f"D{ROW['price']}"].value.startswith("=ProductMix!")
    res = agent.generate_financial_model("لحوم", "تشاد", "1 مليون دولار", None, ov)
    assert len(res.metrics["product_mix"]) == 3
    from utils.report_pdf import build_project_pdf
    pdf = build_project_pdf("لحوم", "تشاد", "1 مليون", None, res.metrics, res.scenarios, res.tornado, res.assumptions,
                            FINDINGS)
    assert len(pdf) > 10_000


def _recalc(path):
    out = subprocess.run(shlex.split(RECALC) + [path, "120"], capture_output=True, text=True, timeout=180)
    assert '"status": "success"' in out.stdout, out.stdout + out.stderr
    assert '"total_errors": 0' in out.stdout, out.stdout


@pytest.mark.skipif(not RECALC, reason="RECALC_CMD غير مضبوط (يتطلب LibreOffice)")
def test_mix_formulas_match_python():
    agent, ov = _fin()
    wb, items, _, _ = agent.build_workbook("لحوم", "تشاد", "1 مليون دولار", ov)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "m.xlsx")
        wb.save(path)
        _recalc(path)
        A = load_workbook(path, data_only=True)["Assumptions"]
        S = load_workbook(path, data_only=True)["Summary"]
    m = run_model(params_for(items, "base"))["metrics"]
    assert A[f"G{ROW['price']}"].value == pytest.approx(ov["price"]["base"], rel=1e-9)
    assert S["B6"].value == pytest.approx(m["npv_tv"], rel=1e-6)
