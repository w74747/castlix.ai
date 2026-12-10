"""تقرير استكشاف الفرص في دولة: التعرف على أي دولة، إشارات التجارة، الترتيب بقاعدة ثابتة، والملف."""
import io
import json

from pypdf import PdfReader

from agents import opportunity_scan as osc
from utils import country_profile as cp
from utils.country_data import country_name_en, resolve_country
from utils.opportunity_pdf import build_scan_pdf
from utils.trade_data import comtrade_code


def test_resolve_any_country():
    assert resolve_country("البرازيل")["iso3"] == "BRA"
    assert resolve_country("فرص في إندونيسيا")["iso3"] == "IDN"
    assert resolve_country("Kazakhstan")["iso3"] == "KAZ"
    assert resolve_country("غينيا الاستوائية")["iso3"] == "GNQ"
    assert resolve_country("غينيا")["iso3"] == "GIN"
    assert resolve_country("ساحل العاج")["iso3"] == "CIV"
    assert resolve_country("كوريا الجنوبية")["name_ar"] == "كوريا الجنوبية"
    # القائمة الأساسية تبقى أولاً، وما ليس دولة لا يُطابق
    assert resolve_country("شمال عمان")["iso3"] == "OMN"
    assert resolve_country("المريخ") is None
    assert country_name_en("ZMB") == "Zambia"


def test_comtrade_codes():
    assert comtrade_code("TCD") == 148
    assert comtrade_code("IND") == 699 and comtrade_code("FRA") == 251
    assert comtrade_code("BRA") == 76
    assert comtrade_code(None) is None


TS = {"reporter": 148, "exports_year": 2023, "imports_year": 2023,
      "exports": {"27": 3.0e9, "52": 150e6, "12": 120e6, "01": 90e6, "41": 2e6},
      "imports": {"62": 40e6, "61": 25e6, "15": 60e6, "84": 300e6, "42": 30e6, "27": 200e6}}


def test_value_add_gaps_and_structure():
    an = cp.analyze_trade(TS)
    chains = {g["raw"]: g for g in an["value_add_gaps"]}
    assert "52" in chains and chains["52"]["processed_imports"] == 65e6       # قطن يُصدَّر وملابس تُستورد
    assert "12" in chains                                                     # بذور زيتية ← زيوت
    assert "41" not in chains                                                 # صادرات الجلود دون الحد
    assert an["top_exports"][0]["hs"] == "27" and an["top3_export_share"] > 0.9
    f = cp.trade_findings("TCD", "تشاد", TS, an)
    assert any(x["topic"] == "comtrade_gaps" and "قطن" in x["content"] for x in f)
    assert all(x["official"] for x in f)


def test_scoring_rules():
    strong = osc.score_opportunity({"title": "أ", "refs": [1], "risk": {"score": 2},
                                    "scores": {k: {"score": 5} for k, _l, _w in osc.CRITERIA}})
    assert strong["total"] == 100
    risky = osc.score_opportunity({"title": "ب", "refs": [1], "risk": {"score": 5},
                                   "scores": {k: {"score": 5} for k, _l, _w in osc.CRITERIA}})
    assert risky["total"] == 100 - 2 * osc.RISK_PENALTY
    no_ref = osc.score_opportunity({"title": "ج", "refs": [], "risk": 3,
                                    "scores": {k: 5 for k, _l, _w in osc.CRITERIA}})
    assert no_ref["capped"] and no_ref["total"] == osc.NO_EVIDENCE_CAP
    bad = osc.score_opportunity({"title": "د", "refs": [1], "scores": {"resource": {"score": "9"}}})
    assert bad["scores"]["resource"]["score"] == 5 and bad["scores"]["demand"]["score"] == 1


FINDINGS = [
    {"url": "https://data.worldbank.org/x", "title": "البنك الدولي — ريع الموارد", "content": "ريع النفط 12%",
     "official": True, "topic": "wb_resources"},
    {"url": "https://comtradeplus.un.org/y", "title": "Comtrade — صادرات", "content": "صادرات القطن 150 مليون",
     "official": True, "topic": "comtrade_X"},
    {"url": "https://example.com/z", "title": "خبر", "content": "خطة وطنية للتصنيع", "official": False},
]


class FakeGateway:
    def available_any(self):
        return True

    def generate_with_failover(self, prompt, system_prompt, tracker=None, max_tokens=None, **kw):
        if "أعد JSON فقط" in system_prompt:
            ops = [
                {"title": "مصنع غزل ونسيج القطن", "sector": "نسيج", "thesis": "صادرات القطن [2] وفجوة ملابس [9].",
                 "scores": {k: {"score": 4, "why": "دليل [2]"} for k, _l, _w in osc.CRITERIA},
                 "risk": {"score": 4, "why": "أمن"}, "refs": [2, 9], "next_steps": ["عينات القطن"]},
                {"title": "تكرير زيت الفول السوداني", "sector": "أغذية", "thesis": "استنتاج: سوق محلي.",
                 "scores": {k: {"score": 5} for k, _l, _w in osc.CRITERIA}, "risk": {"score": 3}, "refs": []},
                {"title": "مصنع غزل ونسيج القطن", "sector": "مكرر"},
            ]
            return json.dumps({"opportunities": ops}, ensure_ascii=False)
        return "### عنوان\nريع النفط 12% [1] وحقيقة مخترعة [7].\n- استنتاج: موارد غنية."


def test_agent_ranks_and_cleans_citations():
    signals = cp.analyze_trade(TS)
    draft = osc.OpportunityScanAgent(gateway=FakeGateway(), max_workers=2).run(
        {"iso3": "TCD", "iso2": "TD", "name_ar": "تشاد"}, "", FINDINGS, signals)
    assert len(draft.opportunities) == 2                       # المكرر حُذف
    first, second = draft.opportunities
    assert first["title"] == "مصنع غزل ونسيج القطن"           # الفرصة الموثقة تتقدم رغم درجاتها الأقل
    assert second["capped"] and second["total"] == osc.NO_EVIDENCE_CAP
    assert first["refs"] == [2] and "[9]" not in first["thesis"]
    assert "[7]" not in draft.sections["resources"] and "[1]" in draft.sections["resources"]
    assert draft.executive and first["rank"] == 1


def test_signals_block_mentions_gaps():
    txt = osc.signals_block(cp.analyze_trade(TS))
    assert "فجوات القيمة المضافة" in txt and "قطن" in txt


def test_queries_cover_official_sources():
    items = osc.research_queries("تشاد", "Chad", "TCD", "الزراعة")
    domains = {d for it in items for d in (it["domains"] or [])}
    assert {"usgs.gov", "imf.org", "ifc.org", "eiti.org"} <= domains
    assert any("الزراعة" in it["query"] for it in items)


def test_collect_official_offline_is_safe():
    findings, profile, signals = osc.collect_official({"iso3": "TCD", "iso2": "TD", "name_ar": "تشاد"})
    assert findings == [] and profile == {} and signals == {}


def test_scan_pdf_builds():
    profile = {
        "economy": [{"code": "NY.GDP.MKTP.CD", "label": "الناتج المحلي الإجمالي", "unit": "usd", "value": 1.8e10, "year": 2024},
                    {"code": "SP.POP.TOTL", "label": "عدد السكان", "unit": "n", "value": 1.9e7, "year": 2024}],
        "resources": [{"code": "NY.GDP.TOTL.RT.ZS", "label": "إجمالي ريع الموارد", "unit": "%", "value": 14.2, "year": 2021}],
        "enablers": [{"code": "EG.ELC.ACCS.ZS", "label": "الكهرباء", "unit": "%", "value": 11.7, "year": 2022}],
    }
    findings = cp.wb_findings("TCD", "TD", "تشاد", profile) + FINDINGS
    signals = cp.analyze_trade(TS)
    signals["products"] = [{"item": "Sorghum", "tonnes": 2.9e6, "year": "2023", "code": 83}]
    draft = osc.OpportunityScanAgent(gateway=FakeGateway(), max_workers=2).run(
        {"iso3": "TCD", "iso2": "TD", "name_ar": "تشاد"}, "الزراعة", findings, signals)
    pdf = build_scan_pdf(draft, findings, profile, ["ملاحظة اختبار"])
    reader = PdfReader(io.BytesIO(pdf))
    assert len(reader.pages) >= 8
    # ملف بلا فرص (فشل الوكيل) يُبنى أيضاً ببيانات الدولة فقط
    empty = osc.ScanDraft(country={"iso3": "TCD", "name_ar": "تشاد"}, notes=["تعذّر"])
    assert build_scan_pdf(empty, findings, profile).startswith(b"%PDF")


def test_bot_has_scan_flow(monkeypatch, tmp_path):
    import importlib
    import config
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11")
    monkeypatch.setenv("PERSISTENCE_PATH", str(tmp_path / "state.pkl"))
    monkeypatch.setenv("ALLOWED_USER_IDS", "1")
    importlib.reload(config)
    import bot
    importlib.reload(bot)
    app = bot.build_application()
    conv = next(h for h in app.handlers[0] if h.__class__.__name__ == "ConversationHandler")
    assert bot.SCAN_COUNTRY in conv.states and bot.SCAN_CONFIRM in conv.states
    assert any("study" in getattr(h, "commands", ()) for h in conv.entry_points)
