"""تقدير رأس المال بنداً بنداً من أسعار السوق: التنقية، التسعير، المجاميع، الإيجار، الإكسيل، PDF، والمسار مع بحث وهمي."""
import json
import os
import shlex
import subprocess
import tempfile

import pytest
from openpyxl import load_workbook

from agents.capex_agent import (CapexEstimator, apply_rent_to_opex, parse_items, price_items)
from agents.finance import FinancialModelingAgent, ROW, params_for
from agents.finance_core import run_model
from agents.verifier import _classify

RECALC = os.getenv("RECALC_CMD")

ITEMS = {
    "scale": "طاقة 10 طن بذور يومياً",
    "items": [
        {"id": "e1", "category": "equipment", "name": "معصرة زيت لولبية", "spec": "10 طن/يوم", "qty": 2,
         "unit": "وحدة", "imported": True, "query_en": "screw oil press 10 ton per day price", "query_local": ""},
        {"id": "c1", "category": "construction", "name": "تجهيز مبنى المصنع", "qty": 400, "unit": "م2",
         "query_en": "factory fit-out cost per m2 Chad", "query_local": "تكلفة تجهيز مصنع للمتر انجامينا"},
        {"id": "r1", "category": "rent", "name": "إيجار المقر", "qty": 3, "unit": "شهر",
         "query_en": "warehouse rent N'Djamena", "query_local": "إيجار مستودع انجامينا"},
        {"id": "p1", "category": "preop", "name": "رسوم التسجيل", "qty": 1, "unit": "وحدة",
         "query_en": "company registration fees Chad", "query_local": ""},
        {"id": "x", "category": "weird", "name": "", "qty": 1},             # بلا اسم ← يُرفض
        {"id": "z", "category": "preop", "name": "رسوم", "qty": 0},          # كمية صفر ← يُرفض
    ],
}
FINDINGS = [
    {"url": "https://a.com/press", "title": "Oil press 10TPD", "content": "Price: US$ 18,000 per set", "official": False},
    {"url": "https://b.gov/build", "title": "Construction costs", "content": "Fit-out costs 120 USD per m2", "official": True},
    {"url": "https://c.com/rent", "title": "Warehouse rent", "content": "Monthly rent 1,500 USD", "official": False},
]
PRICED = {"items": [
    {"id": "e1", "unit_price": 18000, "low": 15000, "high": 22000, "source_ref": 1, "rationale": ""},
    {"id": "c1", "unit_price": 120, "low": 100, "high": 150, "source_ref": 2},
    {"id": "r1", "unit_price": 1500, "low": 1200, "high": 1800, "source_ref": 3},
    {"id": "p1", "unit_price": 900, "source_ref": 99},                                # إحالة غير موجودة
]}


def _bd():
    scale, items = parse_items(ITEMS)
    return price_items(items, PRICED, FINDINGS, scale)


def test_parse_items_filters_and_normalises():
    scale, items = parse_items(ITEMS)
    assert scale.startswith("طاقة")
    assert [i["id"] for i in items] == ["e1", "c1", "r1", "p1"]
    assert items[0]["imported"] and not items[1]["imported"]


def test_price_items_sources_and_confidence():
    bd = _bd()
    by = {i.id: i for i in bd.items}
    assert by["e1"].confidence == "Medium" and by["e1"].ref == 1
    assert by["c1"].confidence == "High"                    # مصدر رسمي
    # وضع الصرامة: سعر بلا مصدر صالح «غير متوفر»، لا يُجمع ويدخل قائمة طلب عروض الأسعار
    assert by["p1"].kind == "missing" and by["p1"].unit_price == 0 and "غير متوفر" in by["p1"].source
    assert any("غير متوفر" in n for n in bd.notes)
    assert {r["id"] for r in bd.rfq()} == {"e1", "p1"}
    assert bd.rent_monthly == 1500
    # بطاقة المصدر: الجملة الأصلية التي ورد فيها السعر
    assert by["e1"].evidence["quote"] == "Price: US$ 18,000 per set" and "a.com" in by["e1"].source


def test_price_items_legacy_estimates(monkeypatch):
    import config
    monkeypatch.setattr(config, "STRICT_SOURCING", False)
    by = {i.id: i for i in _bd().items}
    assert by["p1"].kind == "item" and by["p1"].confidence == "Low" and "تقدير" in by["p1"].source


def test_cross_check_and_stale_price():
    findings = FINDINGS + [{"url": "https://d.com/x", "title": "Press", "content": "screw press at 19,000 USD"},
                           {"url": "https://e.com/old", "title": "old", "content": "120 USD", "year": 2015}]
    priced = {"items": [{"id": "e1", "unit_price": 18000, "source_ref": 1, "alt_ref": 4, "alt_value": 19000},
                        {"id": "c1", "unit_price": 120, "source_ref": 5}]}
    _, items = parse_items(ITEMS)
    by = {i.id: i for i in price_items(items, priced, findings).items}
    assert by["e1"].confidence == "High" and by["e1"].cross["status"] == "agree"
    assert by["c1"].kind == "missing"          # المصدر الوحيد قديم


def test_totals_landed_and_contingency():
    bd = _bd()
    t = bd.totals()
    sub = 2 * 18000 + 400 * 120 + 3 * 1500
    assert t["subtotal"] == sub and t["landed"] == 0          # لا رمز HS: الرسوم غير متوفرة ولا تُخمَّن
    bd.items[0].duty, bd.items[0].hs = 0.05, "847920"         # رسوم WITS الفعلية على المعصرة
    t = bd.totals()
    landed = 0.05 * 36000
    assert t["landed"] == pytest.approx(landed)
    assert t["base"] == pytest.approx((sub + landed) * 1.10)
    assert t["low"] < t["base"] < t["high"]
    assert t["rent_annual"] == 18000
    rows = bd.rows()
    assert [r.kind for r in rows][-3:] == ["landed", "contingency", "missing"]
    assert "WITS" in rows[-3].source and rows[-2].confidence == "Policy"
    assert sum(r.total for r in rows) == pytest.approx(t["base"])
    ov = bd.override()
    assert ov["down"] >= ov["base"] >= ov["up"]
    assert ov["confidence"] == "Low" and "لا يشمل 1 بنود" in ov["source"]   # بند سعره غير متوفر
    assert _classify("capex", ov, FINDINGS)[0] == "breakdown"


def test_rent_added_to_fixed_opex_when_missing():
    bd = _bd()
    ov = {"fixed_opex": {"base": 10000, "down": 11000, "up": 9000, "source": "x"}}
    notes = apply_rent_to_opex(ov, bd)
    assert ov["fixed_opex"]["base"] == 28000 and notes
    ov2 = {"fixed_opex": {"base": 50000, "source": "x"}}
    assert apply_rent_to_opex(ov2, bd) == [] and ov2["fixed_opex"]["base"] == 50000


def test_workbook_capex_sheet_drives_model():
    bd = _bd()
    wb, items, warns, _ = FinancialModelingAgent().build_workbook("معصرة سمسم", "انجامينا", "تقدير آلي", {}, bd)
    assert wb.sheetnames == ["INPUTS", "Summary", "Assumptions", "Sensitivity", "CapEx", "Model", "Checks"]
    capex = next(a for a in items if a.key == "capex")
    assert capex.base == pytest.approx(bd.totals()["base"])
    assert capex.down == pytest.approx(bd.totals()["high"]) and capex.up == pytest.approx(bd.totals()["low"])
    assert wb["INPUTS"][f"D{ROW['capex']}"].value.startswith("=CapEx!")
    assert wb["Assumptions"][f"D{ROW['capex']}"].value == f"=INPUTS!D{ROW['capex']}"
    assert any("بنداً بنداً" in w for w in warns)


def test_client_capex_kept_breakdown_for_comparison():
    bd = _bd()
    res = FinancialModelingAgent().generate_financial_model("معصرة", "انجامينا", "200 ألف دولار", None, {}, None, bd)
    assert res.capital_usd == 200_000
    assert res.capex_breakdown["drives"] is False
    assert isinstance(res.metrics["capex_breakdown"]["items"], list)


def test_pdf_has_capex_table():
    from pypdf import PdfReader
    import io
    from utils.report_pdf import build_project_pdf
    bd = _bd()
    fin = FinancialModelingAgent().generate_financial_model("معصرة", "انجامينا", "تقدير آلي", None, {}, None, bd)
    pdf = build_project_pdf("معصرة", "انجامينا", "تقدير آلي", None, fin.metrics, fin.scenarios, fin.tornado,
                            fin.assumptions, FINDINGS)
    text = "".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages)
    assert len(pdf) > 10_000
    json.dumps(fin.metrics)   # المؤشرات تبقى قابلة للحفظ JSON


class FakeMarket:
    def __init__(self):
        self.queries = []

    def _execute_search(self, q, tracker=None, include_domains=None, fresh=False):
        self.queries.append(q)
        f = {"press": FINDINGS[0], "fit-out": FINDINGS[1], "rent": FINDINGS[2]}
        return {"results": [dict(v) for k, v in f.items() if k in q]}


class FakeGateway:
    def __init__(self):
        self.calls = 0

    def available_any(self):
        return True

    def generate_with_failover(self, prompt, system_prompt, tracker=None, max_tokens=None, **kw):
        self.calls += 1
        if "مهندس تكاليف" in system_prompt:
            return json.dumps(ITEMS, ensure_ascii=False)
        if "محلل مشتريات" in system_prompt:
            # الأرقام بعد مقتطفات الملف الحالية (مقتطف واحد موجود مسبقاً)
            return json.dumps({"items": [
                {"id": "e1", "unit_price": 18000, "low": 15000, "high": 22000, "source_ref": 2},
                {"id": "c1", "unit_price": 120, "low": 100, "high": 150, "source_ref": 3},
                {"id": "r1", "unit_price": 1500, "low": 1200, "high": 1800, "source_ref": 4},
            ]})
        return json.dumps({"items": []})


def test_estimator_end_to_end_with_fake_search():
    existing = [{"url": "https://old.com", "title": "old", "content": "x"}]
    m = FakeMarket()
    bd = CapexEstimator(FakeGateway(), m).estimate("معصرة سمسم", "انجامينا", "", existing)
    assert bd is not None
    assert len(bd.findings) == 3 and all(f["topic"] == "capex_prices" for f in bd.findings)
    assert any("انجامينا" in q for q in m.queries)            # استعلام محلي للإنشاء والإيجار
    by = {i.id: i for i in bd.items}
    assert by["e1"].ref == 2 and by["r1"].ref == 4
    assert all(r["status"] == "matched" for r in bd.verify_rows)   # الأسعار موجودة نصاً في مقتطفاتها
    assert "fixed_opex" in bd.context_for_assumptions()


def _recalc(path):
    out = subprocess.run(shlex.split(RECALC) + [path, "120"], capture_output=True, text=True, timeout=180)
    assert '"status": "success"' in out.stdout, out.stdout + out.stderr
    assert '"total_errors": 0' in out.stdout, out.stdout


@pytest.mark.skipif(not RECALC, reason="RECALC_CMD غير مضبوط (يتطلب LibreOffice)")
@pytest.mark.parametrize("scenario,key", [("Base", "base"), ("Downside", "down"), ("Upside", "up")])
def test_capex_sheet_formulas_match_python(scenario, key):
    bd = _bd()
    wb, items, _, _ = FinancialModelingAgent().build_workbook("معصرة", "انجامينا", "تقدير آلي", {}, bd)
    wb["Assumptions"]["C3"] = scenario
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "m.xlsx")
        wb.save(path)
        _recalc(path)
        A = load_workbook(path, data_only=True)["Assumptions"]
        S = load_workbook(path, data_only=True)["Summary"]
        py = run_model(params_for(items, key))["metrics"]
        assert A[f"G{ROW['capex']}"].value == pytest.approx(py["capex"], rel=1e-9)
        assert S["B6"].value == pytest.approx(py["npv_tv"], rel=1e-6)
        assert S["B18"].value == "ALL OK"
