"""المصادر حسب القطاع، أسعار السلع (Pink Sheet)، USDA PSD، مؤشرات البنك الدولي القطاعية، تنبيه قِدم البيانات،
شروط فشل المشروع، وورقة INPUTS."""
import csv
import datetime as dt
import io
import os
import shlex
import subprocess
import tempfile
import zipfile
from types import SimpleNamespace

import pytest
from openpyxl import Workbook, load_workbook

from agents.finance import ROW, FinancialModelingAgent, params_for
from agents.finance_core import failure_conditions, run_model
from utils import commodity_prices, data_age, sector_sources, usda_psd, wb_sector

RECALC = os.getenv("RECALC_CMD")


# ---------------------------------------------------------------- القطاعات
def test_classify_by_keywords_and_planner():
    assert sector_sources.classify("مسلخ لحوم أبقار مبردة")[0] == "livestock"
    assert "logistics" in sector_sources.classify("شركة توصيل طرود ومستودعات")
    assert "tech_ai" in sector_sources.classify("منصة ذكاء اصطناعي لخدمة العملاء")
    keys = sector_sources.classify("مصنع بتروكيماويات يعتمد على الغاز")
    assert "energy" in keys and "manufacturing" in keys
    # ما يختاره المخطط يتقدم، والرموز غير الصالحة تُهمل
    assert sector_sources.classify("مطعم", {"sector_keys": ["logistics", "bogus"]}) == ["logistics"]
    assert len(sector_sources.classify("مصنع أعلاف ولحوم ودواجن وزيت وتوصيل")) <= sector_sources.MAX_SECTORS


def test_source_plan_merges_without_duplicates():
    sp = sector_sources.source_plan(["agri_food", "livestock"])
    codes = [w[0] for w in sp["wb"]]
    assert len(codes) == len(set(codes)) and "EG.ELC.ACCS.ZS" in codes    # المؤشرات العامة مضافة دائماً
    assert sp["psd"] and sp["value_chain"] and "beef" in sp["pink"]
    assert not sector_sources.source_plan(["tech_ai"])["value_chain"]
    q = sector_sources.sector_queries(["energy"], "methanol", "Oman")
    assert q and all("{" not in x["query"] for x in q) and "eia.gov" in q[0]["domains"]
    assert sector_sources.is_official("https://www.eia.gov/x") and not sector_sources.is_official("https://fbx.freightos.com")
    assert "EIA" in sector_sources.sources_note(["energy"])


# ---------------------------------------------------------------- Pink Sheet
def _pink_xlsx(path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Monthly Prices"
    ws.append(["World Bank Commodity Price Data (The Pink Sheet)"])
    ws.append([None])
    ws.append([None, "Crude oil, Brent", "Beef **", "Wheat, US HRW", "Urea "])
    ws.append([None, "($/bbl)", "($/kg)", "($/mt)", "($/mt)"])
    ws.append([None, "CRUDE_BRENT", "BEEF", "WHEAT_US_HRW", "UREA_EE_BULK"])
    for y in range(2020, 2027):
        for m in range(1, 13):
            if y == 2026 and m > 10:
                break
            ws.append([f"{y}M{m:02d}", 60.0 + y - 2020, 4.0 + (y - 2020) * 0.5, 250.0, "…"])
    wb.save(path)


def test_pink_sheet_parse_and_finding(tmp_path, monkeypatch):
    path = tmp_path / "p.xlsx"
    _pink_xlsx(path)
    got = commodity_prices.parse(str(path), ["beef", "wheat", "urea", "gold"])
    assert set(got) == {"beef", "wheat"}                     # اليوريا بلا قيم رقمية، والذهب غير موجود
    assert got["beef"]["unit"] == "$/kg" and got["beef"]["values"]["2026M10"] == 7.0
    monkeypatch.setenv("PINKSHEET", "1")
    monkeypatch.delenv("CASTLIX_OFFLINE", raising=False)
    monkeypatch.setattr(commodity_prices, "_file", lambda: str(path))
    f = commodity_prices.price_findings(["beef", "wheat"])
    assert f and f[0]["official"] and f[0]["year"] == 2026
    assert "لحم البقر: آخر سعر 7.00 $/kg (2026M10)" in f[0]["content"]
    assert "+56%" in f[0]["content"]                          # 7.0 مقابل 4.5 في 2021M10


def test_commodity_selection_prefers_project_words():
    assert commodity_prices.select("مسلخ لحم بقر", ["chicken", "maize"])[:2] == ["beef", "chicken"]
    assert commodity_prices.select("مصنع ألمنيوم")[0] == "aluminum"
    assert "coffee" not in commodity_prices.select("محطة بنزين")       # «بن» داخل كلمة لا تعني البن


# ---------------------------------------------------------------- USDA PSD
def _psd_zip(path):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Commodity_Code", "Commodity_Description", "Country_Code", "Country_Name", "Market_Year",
                "Calendar_Year", "Month", "Attribute_ID", "Attribute_Description", "Unit_ID", "Unit_Description", "Value"])
    this = dt.date.today().year
    for y in range(this - 6, this + 1):
        for attr, v in (("Production", 30), ("Imports", 80), ("Exports", 5), ("Domestic Consumption", 105)):
            w.writerow(["0111000", "Meat, Beef and Veal", "MU", "Oman", y, y, 10, 1, attr, 21, "(1000 MT CWE)", v + y - this])
        w.writerow(["0111000", "Meat, Beef and Veal", "SA", "Saudi Arabia", y, y, 10, 1, "Production", 21, "(1000 MT CWE)", 999])
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("psd_livestock.csv", buf.getvalue())


def test_usda_psd_scan_and_finding(tmp_path, monkeypatch):
    path = tmp_path / "livestock.zip"
    _psd_zip(path)
    this = dt.date.today().year
    rows = usda_psd.scan(str(path), "Oman", ["meat, beef"], this - 4)
    assert rows and all(r["year"] >= this - 4 for r in rows)
    monkeypatch.delenv("CASTLIX_OFFLINE", raising=False)
    monkeypatch.setattr(usda_psd, "_file", lambda group: str(path))
    f = usda_psd.psd_findings("OMN", "سلطنة عُمان", usda_psd.select("مسلخ لحوم"))
    assert len(f) == 1 and f[0]["official"] and f[0]["year"] == this - 1
    c = f[0]["content"]
    assert "الإنتاج" in c and "الواردات" in c and "الاستهلاك المحلي" in c and "(تقدير USDA)" in c
    assert "999" not in c                                     # صفوف دولة أخرى لا تدخل
    assert usda_psd.psd_findings("XXX", "", ["beef"]) == []


# ---------------------------------------------------------------- البنك الدولي القطاعي + قِدم البيانات
def test_wb_sector_findings_mark_old_years(monkeypatch):
    this = dt.date.today().year
    vals = {"LP.LPI.OVRL.XQ": (3.1, str(this - 3)), "IT.NET.USER.ZS": (95.123, str(this - 1))}
    monkeypatch.setattr(wb_sector, "_wb_value", lambda iso3, code, n: vals.get(code))
    sp = sector_sources.source_plan(["logistics", "tech_ai"])
    f = wb_sector.wb_sector_findings("OMN", "OM", "عُمان", sp["wb"], sp["labels"])
    assert len(f) == 1 and f[0]["year"] == this - 1
    assert "95.1%" in f[0]["content"] and f"⚠ بيانات قديمة ({this - 3})" in f[0]["content"]
    assert wb_sector.wb_sector_findings(None, None, "", sp["wb"], []) == []


def test_mark_stale_uses_year_or_published_date():
    today = dt.date(2026, 12, 5)
    fs = [{"year": 2023}, {"year": 2024}, {"published_date": "2021-05-01"}, {"title": "بلا تاريخ"},
          {"year": "متوسط 2019–2023"}]
    assert data_age.mark_stale(fs, today) == 3
    assert [bool(f.get("stale")) for f in fs] == [True, False, True, False, True]
    assert fs[2]["data_year"] == 2021
    assert "3 من مصادر الملف" in data_age.stale_note(fs)
    assert data_age.stale_note([{}]) is None


# ---------------------------------------------------------------- شروط الفشل
def test_failure_conditions_thresholds_hit_zero_npv():
    _, items, _, _ = FinancialModelingAgent().build_workbook("مصنع", "صحار", "1 مليون دولار")
    p = params_for(items, "base")
    base = run_model(p)["metrics"]
    conds = failure_conditions(p, {"Downside": {"npv_tv": -1.0}}, {a.key: a.unit for a in items})
    assert conds
    th = [c for c in conds if c.get("threshold") is not None]
    if base["npv_tv"] > 0:
        assert th, conds
        closeness = [abs(c["change"]) * (5 if c["kind"] == "pts" else 1) for c in th]
        assert closeness == sorted(closeness)                 # الأقرب أولاً
        price = next((c for c in th if c["key"] == "price"), None)
        if price:
            from dataclasses import replace
            npv = run_model(replace(p, price=price["threshold"]))["metrics"]["npv_tv"]
            assert abs(npv) < max(1.0, abs(base["npv_tv"]) * 1e-4)
            assert "يصبح صافي القيمة الحالية سالباً" in price["text"]
        assert any(c["key"] == "downside" for c in conds)
    assert any(c["key"] == "break_even" for c in conds)


def test_failure_conditions_when_already_negative():
    _, items, _, _ = FinancialModelingAgent().build_workbook("مصنع", "صحار", "50 مليون دولار")
    p = params_for(items, "base")
    if run_model(p)["metrics"]["npv_tv"] <= 0:
        conds = failure_conditions(p)
        assert conds[0]["key"] == "base" and conds[0]["severity"] == "high"


# ---------------------------------------------------------------- ورقة INPUTS
def test_inputs_sheet_feeds_assumptions():
    agent = FinancialModelingAgent()
    wb, items, _, _ = agent.build_workbook("مصنع", "صحار", "2 مليون دولار")
    assert wb.sheetnames[0] == "INPUTS" and wb.active.title == "INPUTS"
    I, A = wb["INPUTS"], wb["Assumptions"]
    assert A["C3"].value == "=INPUTS!$C$4" and I["C4"].value == "Base"
    for a in items:
        r = ROW[a.key]
        assert I[f"D{r}"].value == a.base and A[f"D{r}"].value == f"=INPUTS!D{r}"
        for col, val in (("E", a.down), ("F", a.up)):
            f = A[f"{col}{r}"].value
            assert f.startswith(f"=D{r}")
            # الصيغة تعطي القيمة الأصلية حين لا يُعدَّل الأساس
            got = eval(f[1:].replace(f"D{r}", repr(a.base)))  # noqa: S307 — صيغ حسابية بسيطة من صنعنا
            assert got == pytest.approx(val, rel=1e-9, abs=1e-12)
    res = agent.generate_financial_model("مصنع", "صحار", "2 مليون دولار")
    assert res.failure and all("text" in c for c in res.failure)
    texts = [load_workbook(io.BytesIO(res.file_bytes))["INPUTS"].cell(row=r, column=2).value for r in range(28, 45)]
    assert any(t and "صافي القيمة الحالية" in str(t) for t in texts)


@pytest.mark.skipif(not RECALC, reason="RECALC_CMD غير مضبوط (يتطلب LibreOffice)")
def test_editing_inputs_updates_model():
    """تعديل سعر الأساس في INPUTS واختيار Downside من هناك يطابق نسخة بايثون بالقيم المعدّلة."""
    from dataclasses import replace
    agent = FinancialModelingAgent()
    wb, items, _, _ = agent.build_workbook("مصنع", "صحار", "2 مليون دولار")
    r = ROW["price"]
    price = next(a for a in items if a.key == "price")
    wb["INPUTS"][f"D{r}"] = price.base * 1.2
    wb["INPUTS"]["C4"] = "Downside"
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "m.xlsx")
        wb.save(path)
        out = subprocess.run(shlex.split(RECALC) + [path, "120"], capture_output=True, text=True, timeout=180)
        assert '"total_errors": 0' in out.stdout, out.stdout
        S = load_workbook(path, data_only=True)["Summary"]
        I = load_workbook(path, data_only=True)["INPUTS"]
    p = replace(params_for(items, "down"), price=price.down * 1.2)
    m = run_model(p)["metrics"]
    assert S["B6"].value == pytest.approx(m["npv_tv"], rel=1e-6)
    assert I["I8"].value == pytest.approx(m["npv_tv"], rel=1e-6)


# ---------------------------------------------------------------- فريق الكتابة
def test_value_chain_only_for_physical_sectors():
    from agents.study_team import OPTIONAL_SECTIONS, StudyTeam
    from tests.test_study_team import FINDINGS, FakeGateway
    fin = FinancialModelingAgent().generate_financial_model("منصة توصيل", "مسقط", "200 ألف دولار")
    draft = StudyTeam(gateway=FakeGateway(), max_workers=2).run(
        "منصة توصيل طلبات", "مسقط", "200 ألف دولار", FINDINGS, fin.metrics, fin.scenarios, fin.tornado,
        fin.undocumented, fin.total_assumptions, 0.10, failure=fin.failure,
        plan={"sector": "خدمات توصيل", "business_model": "عمولة على كل طلب", "key_questions": {}})
    assert not (set(draft.sections) & OPTIONAL_SECTIONS)
    assert draft.failure == fin.failure
    assert "logistics" in draft.plan["sector_keys_resolved"]


def test_snippets_flag_stale_sources():
    from agents.study_team import StudyTeam
    txt = StudyTeam.snippets([{"title": "LPI", "url": "u", "content": "c", "official": True, "stale": True,
                               "data_year": 2018}])
    assert "(رسمي) ⚠ بيانات قديمة (2018) LPI" in txt


def test_pdf_has_failure_chapter_and_sector_refs():
    from pypdf import PdfReader
    from utils.report_pdf import build_project_pdf
    fin = FinancialModelingAgent().generate_financial_model("مصنع إسمنت", "صحار", "2 مليون دولار")
    findings = [{"url": "https://data.worldbank.org/x", "title": "LPI", "content": "c", "official": True,
                 "stale": True, "data_year": 2018}]
    draft = SimpleNamespace(plan={"sector_keys_resolved": ["manufacturing"]}, sections={}, risks=[], executive="",
                            recommendation={"verdict": "x", "code": "CONDITIONAL"}, qa_notes=[], missing_info=[],
                            failure=fin.failure)
    pdf = build_project_pdf("مصنع إسمنت", "صحار", "2 مليون دولار", draft, fin.metrics, fin.scenarios, fin.tornado,
                            fin.assumptions, findings, "", [], None, None, fin.reverse)
    text = "".join(pg.extract_text() or "" for pg in PdfReader(io.BytesIO(pdf)).pages)
    assert "USGS" in text and "UNIDO" in text
    assert len(pdf) > 10000
