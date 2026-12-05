"""المصادر الرسمية الجديدة (IMF، WITS، FAOSTAT، Damodaran)، بحث Exa، التخزين المؤقت، ووكيل التدقيق."""
import io
from types import SimpleNamespace

import pytest
from pypdf import PdfReader

from utils import data_cache, fao_data, imf_data, tariff_data


class Resp:
    def __init__(self, payload=None, text="", status=200):
        self._p, self.text, self.status_code = payload, text, status

    def json(self):
        return self._p

    def raise_for_status(self):
        if self.status_code >= 400:
            raise __import__("requests").HTTPError(str(self.status_code))


@pytest.fixture
def online(monkeypatch, tmp_path):
    """يسمح بالاستدعاءات (المزيفة) ويفعّل التخزين المؤقت في ملف مؤقت."""
    monkeypatch.delenv("CASTLIX_OFFLINE", raising=False)
    monkeypatch.delenv("CASTLIX_NO_CACHE", raising=False)
    monkeypatch.setenv("CASTLIX_CACHE_PATH", str(tmp_path / "cache.sqlite"))
    monkeypatch.setattr(data_cache, "_redis", lambda: None)
    return tmp_path


def test_cache_stores_only_non_empty_results(online):
    calls = []
    assert data_cache.cached("t", ["a"], 60, lambda: calls.append(1) or {"v": 1}) == {"v": 1}
    assert data_cache.cached("t", ["a"], 60, lambda: calls.append(1) or {"v": 2}) == {"v": 1}   # من المخزن
    assert len(calls) == 1
    data_cache.cached("t", ["empty"], 60, lambda: calls.append(1) or [])
    data_cache.cached("t", ["empty"], 60, lambda: calls.append(1) or [])
    assert len(calls) == 3                                                 # الفارغ لا يُخزن
    data_cache.put("t", ["old"], 1, -5)                                    # منتهي الصلاحية
    assert data_cache.get("t", ["old"]) is None


def test_imf_forecast_average_and_finding(online, monkeypatch):
    payload = {"values": {"PCPIPCH": {"TCD": {"2025": 4.0, "2026": 3.0, "2027": 3.0, "2028": 3.0, "2029": 3.0,
                                              "2030": 3.0, "2031": 9.0}}}}
    hits = []
    monkeypatch.setattr(imf_data.requests, "get", lambda url, timeout=0: hits.append(url) or Resp(payload))
    f = imf_data.forecast("PCPIPCH", "TCD", this_year=2026)
    assert abs(f["value"] - 0.03) < 1e-9 and f["years"] == "2026–2030"
    imf_data.forecast("PCPIPCH", "TCD", this_year=2026)
    assert len(hits) == 1                                                  # الطلب الثاني من المخزن


def test_macro_inflation_prefers_imf_forecast(monkeypatch):
    from utils import country_data
    monkeypatch.setattr(country_data, "imf_forecast", lambda ind, iso3: {
        "value": 0.031, "years": "2026–2030", "label": "التضخم", "url": "https://www.imf.org/x"})
    monkeypatch.setattr(country_data, "_wb_value", lambda *a, **k: (9.0, "2024"))
    ov, _ = country_data.macro_overrides("تشاد")
    assert abs(ov["inflation"]["base"] - 0.031) < 1e-9 and "صندوق النقد" in ov["inflation"]["source"]


def test_wits_parsing_and_reporter_codes(online, monkeypatch):
    ss = '<m:StructureSpecificData xmlns:m="x"><m:DataSet><Series><Obs TIME_PERIOD="2023" OBS_VALUE="6.4"/></Series></m:DataSet></m:StructureSpecificData>'
    gen = '<g:GenericData xmlns:g="y"><g:Obs><g:ObsValue value="2.5"/></g:Obs></g:GenericData>'
    assert tariff_data._parse(ss) == 6.4 and tariff_data._parse(gen) == 2.5
    assert tariff_data.wits_reporter(842) == 840 and tariff_data.wits_reporter(276) == 918
    monkeypatch.setattr(tariff_data.requests, "get", lambda url, timeout=0: Resp(text=ss))
    assert tariff_data.mfn_tariff(840, "151550")[0] == 6.4
    f = tariff_data.tariff_findings(["151550"], [(842, "USA"), (276, "Germany"), (251, "France")], (148, "تشاد"))
    assert len(f) == 1 and "الاتحاد الأوروبي: 6.4%" in f[0]["content"] and f[0]["content"].count("الاتحاد") == 1
    assert "(السوق المحلية)" in f[0]["content"] and f[0]["official"]


def test_faostat_login_and_crop_finding(online, monkeypatch):
    monkeypatch.setenv("FAOSTAT_USERNAME", "u")
    monkeypatch.setenv("FAOSTAT_PASSWORD", "p")
    monkeypatch.setattr(fao_data, "_token", {"value": None, "exp": 0})
    monkeypatch.setattr(fao_data.requests, "post",
                        lambda url, timeout=0, data=None: Resp({"AuthenticationResult": {"AccessToken": "T"}}))
    qcl = [{"Item": "Sesame seed", "Element": "Production", "Year": "2020", "Value": "100000"},
           {"Item": "Sesame seed", "Element": "Production", "Year": "2023", "Value": "133100"},
           {"Item": "Sesame seed", "Element": "Area harvested", "Year": "2023", "Value": "250000"}]
    pp = [{"Element": "Producer Price (USD/tonne)", "Unit": "USD", "Year": "2022", "Value": "980"}]
    seen = []

    def get(url, params=None, headers=None, timeout=0):
        seen.append(headers)
        return Resp({"data": qcl if url.endswith("QCL") else pp})

    monkeypatch.setattr(fao_data.requests, "get", get)
    f = fao_data.crop_findings("TCD", "تشاد", fao_data.resolve_items("مصنع زيت السمسم"))
    assert seen[0] == {"Authorization": "Bearer T"}
    c = f[0]["content"]
    assert "133,100" in c and "10.0%" in c and "980 دولار/طن" in c and "250,000 هكتار" in c


def test_faostat_skipped_without_account(monkeypatch):
    for k in ("FAOSTAT_USERNAME", "FAOSTAT_PASSWORD", "FAOSTAT_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    assert fao_data.crop_findings("TCD", "تشاد", [289]) == []


def test_sector_discount_rate_from_damodaran():
    from utils.damodaran import match_industry, sector_cost_of_equity
    assert match_industry("منصة طلب أونلاين للمتاجر") == "Software (Internet)"
    assert match_industry("x", "food processing") == "Food Processing"
    assert sector_cost_of_equity("Food Processing") == (0.61, 0.0666)


def test_exa_results_merged_with_tavily(online, monkeypatch):
    import config
    from agents import market
    monkeypatch.setattr(config, "EXA_API_KEY", "k")
    monkeypatch.setattr(config, "TAVILY_API_KEY", None)
    posted = []

    def post(url, json=None, timeout=0, headers=None):
        posted.append((url, headers["x-api-key"], json))
        return Resp({"results": [{"url": "https://a.org/1", "title": "A", "text": "سعر الطن 900 دولار"},
                                 {"url": "https://b.org/2", "title": "B", "text": ""}]})

    monkeypatch.setattr(market.requests, "post", post)
    agent = market.MarketResearchAgent()
    assert agent.can_search
    res = agent._execute_search("sesame price", include_domains=["fao.org"])["results"]
    assert [r["url"] for r in res] == ["https://a.org/1"]
    assert posted[0][0] == market.EXA_URL and posted[0][2]["includeDomains"] == ["fao.org"]


def test_verifier_classifies_and_downgrades():
    from agents.verifier import literal_match, verify_overrides
    assert literal_match(0.15, "معدل الضريبة 15%") and literal_match(1_200_000, "بلغت 1.2 مليون دولار")
    assert not literal_match(3400, "السعر 2,100 دولار")
    findings = [{"url": "u1", "title": "t1", "content": "متوسط السعر 3,400 دولار للطن"},
                {"url": "u2", "title": "t2", "content": "تقرير عن الإسمنت في السعودية"},
                {"url": "", "title": "ملف العميل", "content": "عرض", "client": True},
                {"url": "u4", "title": "t4", "content": "تكلفة 1,000 ريال عماني للطن"}]
    ov = {
        "price": {"base": 3400, "source": "[1] t1 — u1", "confidence": "Medium"},
        "fixed_opex": {"base": 500000, "source": "[2] t2 — u2", "confidence": "Medium"},
        "capex": {"base": 480000, "source": "[3] ملف العميل", "confidence": "High"},
        "var_cost": {"base": 2600, "source": "[4] t4 — u4", "confidence": "Medium"},
        "wacc": {"base": 0.2, "source": "معدل خصم ... Damodaran ...", "confidence": "High"},
        "util_y1": {"base": 0.5, "source": "تقدير تحليلي (بلا مصدر منشور)", "confidence": "Low"},
    }

    class Gw:
        def available_any(self):
            return True

        def generate_with_failover(self, prompt, system_prompt, tracker=None, max_tokens=0):
            assert "id: fixed_opex" in prompt and "id: price " not in prompt     # المطابق حرفياً لا يُرسل للنموذج
            return ('{"items": [{"id": "fixed_opex", "status": "unsupported", "note": "المقتطف عن سلعة أخرى"},'
                    ' {"id": "var_cost", "status": "derived", "note": "تحويل من الريال"}]}')

    out, notes, rep = verify_overrides(ov, findings, gateway=Gw())
    st = {r["id"]: r["status"] for r in rep.rows}
    assert st == {"price": "matched", "fixed_opex": "unsupported", "capex": "client", "var_cost": "derived",
                  "wacc": "official", "util_y1": "estimate"}
    assert out["fixed_opex"]["confidence"] == "Low" and "التدقيق" in out["fixed_opex"]["source"]
    assert ov["fixed_opex"]["confidence"] == "Medium"                     # الأصل لم يُعدل
    assert notes and "غير مدعوم" in rep.summary()


def test_verifier_without_llm_marks_unchecked():
    from agents.verifier import verify_overrides
    gw = SimpleNamespace(available_any=lambda: False)
    _, notes, rep = verify_overrides({"price": {"base": 5, "source": "[1] x"}},
                                     [{"url": "u", "title": "x", "content": "لا أرقام"}], gateway=gw)
    assert rep.rows[0]["status"] == "unchecked" and not notes


def test_pdf_includes_verification_table():
    from utils.report_pdf import build_project_pdf
    ver = {"summary": "دُقق 2 رقماً", "rows": [
        {"id": "price", "label": "سعر بيع الوحدة", "value": 3400, "ref": 1, "status": "matched", "note": ""},
        {"id": "wacc", "label": "معدل الخصم", "value": 0.2133, "ref": None, "status": "official", "note": ""}]}
    raw = build_project_pdf("مصنع", "تشاد", "", findings=[{"url": "https://a.org", "title": "A"}], verification=ver)
    assert len(PdfReader(io.BytesIO(raw)).pages) > 3
