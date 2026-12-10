"""دقة البحث: لا رقم بلا مصدر، بطاقة المصدر، التحقق المتقاطع، الحداثة، أسعار الصرف، حد الجدوى،
وسائل التواصل (Grok وSerpApi)، الأجور وبوابات البيانات الوطنية، وجولة سد الفجوات."""
import json
from types import SimpleNamespace

import pytest

import config
from agents.assumptions_agent import AssumptionExtractor, build_overrides, validate_assumptions
from agents.finance import FinancialModelingAgent, default_assumptions, missing_thresholds, params_for
from agents.finance_core import breakeven, run_model
from agents.questions import build_questions, questions_text
from agents.verifier import verify_overrides
from utils import fx, opex_sources, social_search, sourcing

F = [
    {"url": "https://ncsi.gov.om/a", "title": "NCSI", "content": "Average wholesale price reached 4.2 USD per litre in 2025. Other text.",
     "official": True, "published_date": "2025-11-01"},
    {"url": "https://blog.example.com/b", "title": "Blog", "content": "Producers report a cost of 1.9 USD per litre.",
     "published_date": "2026-01-10"},
    {"url": "https://trade.example.org/c", "title": "Trade", "content": "Wholesale oil sells near 4.3 USD a litre."},
    {"url": "https://old.example.com/d", "title": "Old", "content": "Price was 3.1 USD per litre.", "year": 2016},
    {"url": "https://www.instagram.com/p/x", "title": "IG", "content": "عرض خاص: اللتر بـ 5 دولار", "social": True},
    {"url": "https://ilo.org/w", "title": "ILOSTAT", "content": "مشغلو الآلات والتجميع: 650 دولار شهرياً", "official": True},
]


class Resp:
    def __init__(self, data=None, text="", status=200):
        self._d, self.text, self.status_code = data, text, status

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            raise social_search.requests.HTTPError(response=self)


# ---------------------------------------------------------------------------
# أسعار الصرف
# ---------------------------------------------------------------------------
def test_fx_pegs_offline_and_no_guess():
    assert fx.detect("300 ألف ريال سعودي") == ("SAR", False)
    assert fx.detect("2 مليون فرنك سيفا")[0] == "XAF"
    assert fx.detect("500 ريال") == ("OMR", True)
    assert fx.to_usd(375, "SAR")[0] == pytest.approx(100)
    assert fx.to_usd(1000, "XAF") is None           # بلا سعر حي لليورو: لا يُخمَّن سعر
    assert "غير متوفر" in fx.rates_note(["TCD"])


def test_fx_live_rates(monkeypatch):
    monkeypatch.setenv("CASTLIX_OFFLINE", "0")
    monkeypatch.setattr(fx.requests, "get", lambda url, timeout=0: Resp(
        {"result": "success", "rates": {"USD": 1, "EUR": 0.9, "KWD": 0.307}, "time_last_update_utc": "Thu, 10 Dec 2026"}))
    usd, src = fx.to_usd(307, "KWD")
    assert usd == pytest.approx(1000) and "open.er-api.com" in src
    rate, src = fx.per_usd("XAF")                    # الربط الرسمي باليورو × سعر اليورو الحي
    assert rate == pytest.approx(655.957 * 0.9) and "BEAC" in src


def test_parse_capital_unknown_currency_not_guessed():
    from agents.finance import parse_capital
    val, note = parse_capital("50 مليون فرنك")
    assert val is None and "سعر صرف موثق" in note


# ---------------------------------------------------------------------------
# بطاقة المصدر والتحقق المتقاطع والحداثة
# ---------------------------------------------------------------------------
def test_quote_and_evidence():
    assert sourcing.find_quote(4.2, F[0]["content"]) == "Average wholesale price reached 4.2 USD per litre in 2025."
    assert sourcing.quote_in("price reached 4.2  USD", F[0]["content"])
    assert not sourcing.quote_in("price reached 9.9 USD", F[0]["content"])
    ev = sourcing.evidence(F[0], "q")
    assert ev["publisher"] == "ncsi.gov.om" and ev["published"] == "2025-11-01" and ev["accessed"]
    assert sourcing.cross_check(100, 110)[0] == "agree" and sourcing.cross_check(100, 140)[0] == "diverge"
    assert not sourcing.price_fresh(F[3]) and sourcing.price_fresh(F[1]) and sourcing.price_fresh(F[2])


def test_validate_quote_cross_check_stale_and_social():
    data = {"unit": "لتر", "assumptions": {
        "price": {"base": 4.2, "source_ref": 1, "quote": "", "alt_ref": 3, "alt_value": 4.3},
        "var_cost": {"base": 1.9, "source_ref": 2, "alt_ref": 4, "alt_value": 3.1},     # البديل قديم لكنه مستقل
        "price_growth": {"base": 0.02, "source_ref": 4},
    }}
    ov, warns, _ = validate_assumptions(data, F, 1_000_000)
    p = ov["price"]
    assert p["confidence"] == "High" and p["cross_check"]["status"] == "agree"
    assert p["evidence"]["quote"].startswith("Average wholesale price") and "«" in p["source"]
    assert p["source"].startswith("[1]")              # المدقق يقرأ رقم المقتطف من بداية المصدر
    assert ov["var_cost"]["cross_check"]["status"] == "diverge" and ov["var_cost"]["confidence"] == "Medium"
    assert ov["var_cost"]["down"] == pytest.approx(3.1)   # النطاق وُسّع ليشمل المصدر المخالف
    # مصدر سعر قديم يُرفض
    data2 = {"assumptions": {"price": {"base": 3.1, "source_ref": 4}}}
    ov2, warns2, _ = validate_assumptions(data2, F, 1_000_000)
    assert "price" not in ov2 and any("أقدم من" in w for w in warns2)
    # منشور على وسائل التواصل وحده: ثقة منخفضة
    ov3, _, _ = validate_assumptions({"assumptions": {"price": {"base": 5, "source_ref": 5}}}, F, 1_000_000)
    assert ov3["price"]["confidence"] == "Low"


def test_fixed_breakdown_only_sourced_lines():
    data = {"assumptions": {}, "fixed_breakdown": [
        {"item": "رواتب 5 مشغلي آلات", "amount": 39_000, "source_ref": 6, "quote": "مشغلو الآلات والتجميع: 650 دولار شهرياً"},
        {"item": "صيانة", "amount": 12_000, "source_ref": None},
    ], "missing": [{"key": "util_y1", "why": "لا يوجد رقم منشور"}]}
    ov, warns, _ = validate_assumptions(data, F, 1_000_000)
    fo = ov["fixed_opex"]
    assert fo["base"] == 39_000 and fo["confidence"] == "High" and "لا يشمل" in fo["source"]
    assert fo["breakdown"][0]["evidence"]["quote"].startswith("مشغلو")
    assert any("صيانة" in w and "غير متوفر" in w for w in warns)
    assert any("الاستغلال" in w and "لا يوجد رقم منشور" in w for w in warns)
    out, notes, rep = verify_overrides(ov, F, gateway=SimpleNamespace(available_any=lambda: False))
    # المبلغ مشتق (5 × 650 × 12) فلا يطابق حرفياً؛ بلا نموذج لغوي يبقى «لم يُتحقق منه» لكنه يظهر في جدول التدقيق
    assert any(r["id"] == "fix:0" and r["status"] == "unchecked" for r in rep.rows)


# ---------------------------------------------------------------------------
# حد الجدوى للأرقام غير المتوفرة
# ---------------------------------------------------------------------------
def test_missing_values_get_breakeven_threshold():
    items = default_assumptions(500_000, "مدخل", {"price": {"base": 120, "source": "[1] x", "confidence": "High"}})
    assert all(not a.source.startswith("افتراض افتراضي") for a in items)
    th = missing_thresholds(items)
    by = {t["key"]: t for t in th}
    assert "util_y1" in by and "price" not in by
    p = params_for(items, "base")
    for t in th:
        if t["status"] == "threshold":
            from dataclasses import replace
            npv = run_model(replace(p, **{t["key"]: t["value"]}))["metrics"]["npv_tv"]
            assert abs(npv) < max(1.0, 1e-4 * p.capex)
    a = {x.key: x for x in items}["util_y1"]
    assert "حد الجدوى" in a.source and a.source.startswith("غير متوفر")
    res = FinancialModelingAgent().generate_financial_model("مشروع", "مسقط", "500 ألف دولار", None,
                                                            {"price": {"base": 120, "source": "[1] x", "confidence": "High"}})
    assert res.thresholds and any("حد الجدوى" in w for w in res.warnings)
    qs = build_questions(res.assumptions, {})
    txt = questions_text(1, "مشروع", qs)
    assert "غير متوفر (لا مصدر منشور" in txt and "حد الجدوى" in txt


def test_breakeven_statuses():
    items = default_assumptions(500_000, "x")
    p = params_for(items, "base")
    r = breakeven(p, "price")
    assert r["better"] == "higher" and r["status"] in ("threshold", "always", "never")


# ---------------------------------------------------------------------------
# وسائل التواصل
# ---------------------------------------------------------------------------
_T = "يباع لتر زيت السمسم بنحو 5 دولارات في مسقط.[[1]](https://x.com/a/status/1) وتعرفة الكهرباء 0.03 ريال.[[2]](https://apsr.om/t)"
_C1, _C2 = "[[1]](https://x.com/a/status/1)", "[[2]](https://apsr.om/t)"
GROK = {"output": [
    {"type": "custom_tool_call", "name": "x_keyword_search"},
    {"type": "message", "content": [{"type": "output_text", "text": _T, "annotations": [
        {"type": "url_citation", "url": "https://x.com/a/status/1", "start_index": _T.index(_C1),
         "end_index": _T.index(_C1) + len(_C1), "title": "1"},
        {"type": "url_citation", "url": "https://apsr.om/t", "start_index": _T.index(_C2),
         "end_index": _T.index(_C2) + len(_C2), "title": "2"}]}]}],
    "usage": {"input_tokens": 1000, "output_tokens": 200, "server_side_tool_usage_details": {"x_posts_fetched": 12}}}


def test_parse_grok_citations():
    got = social_search.parse_grok(GROK)
    assert [g["url"] for g in got] == ["https://x.com/a/status/1", "https://apsr.om/t"]
    assert "5 دولارات" in got[0]["claim"] and "[[" not in got[0]["claim"]
    assert got[1]["claim"].startswith("وتعرفة الكهرباء")


def test_grok_search_and_resolve_reads(monkeypatch):
    monkeypatch.setenv("CASTLIX_OFFLINE", "0")
    monkeypatch.setattr(config, "XAI_API_KEY", "k")
    sent = []

    def post(url, json=None, timeout=0, headers=None):
        sent.append(json)
        return Resp(GROK)

    monkeypatch.setattr(social_search.requests, "post", post)
    tracker = SimpleNamespace(calls=0, posts=0, toks=0,
                              add_xai_search=lambda c, p: (setattr(tracker, "calls", c), setattr(tracker, "posts", p)),
                              add_llm=lambda i, o, model="": setattr(tracker, "toks", i + o))
    got = social_search.grok_search("سعر زيت السمسم في مسقط", tracker)
    assert sent[0]["tools"][0]["type"] == "x_search" and sent[0]["model"] == config.XAI_SEARCH_MODEL
    assert tracker.posts == 12 and tracker.toks == 1200
    x = next(g for g in got if g["social"])
    assert "5 دولارات" in x["content"]
    web = next(g for g in got if g["needs_read"])
    # صفحة الويب التي استشهد بها Grok تُقرأ من مصدرها، وما لا يُقرأ يُحذف
    from agents.market import MarketResearchAgent
    agent = MarketResearchAgent.__new__(MarketResearchAgent)
    agent.tavily = None
    assert [f["url"] for f in agent._resolve_reads(got, "q")] == [x["url"]]
    agent.deep_read = lambda urls, q="", tracker=None: {web["url"]: "التعرفة الصناعية 0.03 ريال لكل كيلوواط ساعة"}
    res = agent._resolve_reads(got, "q")
    assert len(res) == 2 and res[1]["content"].startswith("التعرفة") and not res[1]["needs_read"]


def test_serp_social_marks_findings_social(monkeypatch):
    monkeypatch.setenv("CASTLIX_OFFLINE", "0")
    monkeypatch.setattr(config, "SERPAPI_API_KEY", "k")
    seen = []

    def get(url, params=None, timeout=0):
        seen.append(params)
        return Resp({"organic_results": [{"link": "https://www.tiktok.com/@s/1", "title": "t", "snippet": "سعر 3 ريال",
                                          "date": "Nov 2026"}, {"link": "https://x", "title": "y"}]})

    monkeypatch.setattr(social_search.requests, "get", get)
    got = social_search.serp_social("زيت سمسم مسقط", None)
    assert "site:tiktok.com" in seen[0]["q"] and len(got) == 1 and got[0]["social"]
    assert sourcing.is_social(got[0])


# ---------------------------------------------------------------------------
# أسعار المعدات من Google Shopping
# ---------------------------------------------------------------------------
def test_shopping_prices(monkeypatch):
    from agents import market
    monkeypatch.setenv("CASTLIX_OFFLINE", "0")
    monkeypatch.setattr(config, "SERPAPI_API_KEY", "k")
    monkeypatch.setattr(market.requests, "get", lambda url, params=None, timeout=0: Resp({"shopping_results": [
        {"title": "6YL-100 screw oil press", "price": "$2,350.00", "source": "Alibaba.com", "product_link": "https://g/p1"},
        {"title": "no price", "product_link": "https://g/p2"}]}))
    agent = market.MarketResearchAgent.__new__(market.MarketResearchAgent)
    got = agent.shopping_prices("screw oil press", None)
    assert len(got) == 1 and "$2,350.00" in got[0]["content"] and got[0]["published_date"]


# ---------------------------------------------------------------------------
# الأجور وبوابات البيانات الوطنية
# ---------------------------------------------------------------------------
ILO_CSV = """ref_area,source,indicator,sex,classif1,classif2,time,obs_value
OMN,BA,EAR,SEX_T,OCU_ISCO08_TOTAL,CUR_TYPE_USD,2022,1200
OMN,BA,EAR,SEX_T,OCU_ISCO08_8,CUR_TYPE_USD,2023,780
OMN,BA,EAR,SEX_T,OCU_ISCO08_TOTAL,CUR_TYPE_USD,2023,1250
OMN,BA,EAR,SEX_M,OCU_ISCO08_TOTAL,CUR_TYPE_USD,2023,1300
OMN,BA,EAR,SEX_T,OCU_ISCO08_TOTAL,CUR_TYPE_LCU,2023,480
"""


def test_parse_wages_and_findings(monkeypatch):
    got = opex_sources.parse_wages(ILO_CSV)
    assert got == {"year": 2023, "wages": {"OCU_ISCO08_8": 780.0, "OCU_ISCO08_TOTAL": 1250.0}}
    monkeypatch.setenv("CASTLIX_OFFLINE", "0")
    monkeypatch.setattr(opex_sources.requests, "get", lambda url, timeout=0: Resp(text=ILO_CSV))
    f = opex_sources.wage_findings("OMN", "سلطنة عُمان")[0]
    assert f["official"] and f["year"] == 2023 and "780" in f["content"] and "مشغلو الآلات" in f["content"]


def test_national_stats_portal(monkeypatch):
    monkeypatch.setenv("CASTLIX_OFFLINE", "0")

    def get(url, params=None, timeout=0):
        if url.endswith("/catalog/datasets"):
            return Resp({"results": [{"dataset_id": "imports-hs", "metas": {"default": {
                "title": "Imports by HS", "modified": "2026-06-01", "publisher": "PSA"}}}]})
        return Resp({"results": [{"year": 2025, "hs": "151550", "value_qar": 1200000}]})

    monkeypatch.setattr(opex_sources.requests, "get", get)
    got = opex_sources.national_stats_findings("QAT", ["sesame oil"], "قطر")
    assert got[0]["official"] and "151550" in got[0]["content"] and got[0]["published_date"] == "2026-06-01"
    assert opex_sources.national_stats_findings("TCD", ["x"]) == []
    from utils.sector_sources import is_official
    assert is_official(got[0]["url"]) and is_official("https://www.beac.int/x")


def test_opex_queries_target_regulators():
    qs = opex_sources.opex_queries("OMN", "Oman", "sesame oil", 2026)
    assert "apsr.om" in qs[0]["domains"] and qs[0]["fresh"]
    assert any(q["domains"] == ["unido.org"] for q in qs)


# ---------------------------------------------------------------------------
# جولة سد الفجوات والفائدة من البنك المركزي
# ---------------------------------------------------------------------------
class GapMarket:
    def __init__(self):
        self.searches, self.gaps = [], []

    def _execute_search(self, q, tracker=None, include_domains=None, fresh=False):
        self.searches.append((q, include_domains, fresh))
        if include_domains and "beac.int" in include_domains:
            return {"results": [{"url": "https://www.beac.int/taux", "title": "BEAC",
                                 "content": "Le taux débiteur moyen des banques est de 14.5% en 2026."}]}
        return {"results": []}

    def gap_search(self, missing, idea, location, existing, tracker=None):
        self.gaps.append(list(missing))
        return [{"url": "https://unido.org/u", "title": "UNIDO", "content": "Capacity utilization averaged 62% in 2025.",
                 "official": True, "topic": "gap:util_y1"}]


class SeqGateway:
    """يعيد استخراجاً أول بلا استغلال، ثم استخراجاً ثانياً يجده في مقتطف جولة الفجوات."""

    def __init__(self):
        self.n = 0

    def generate_with_failover(self, **kw):
        self.n += 1
        prompt = kw.get("prompt", "")
        refs = {line.split("]")[0].lstrip("["): line for line in prompt.splitlines() if line.startswith("[")}
        beac = next((k for k, v in refs.items() if "beac.int" in v), None)
        unido = next((k for k, v in refs.items() if "unido.org" in v), None)
        a = {"price": {"base": 4.2, "source_ref": 1}}
        if beac:
            a["interest"] = {"base": 0.145, "source_ref": int(beac)}
        if unido:
            a["util_y1"] = {"base": 0.62, "source_ref": int(unido)}
        return json.dumps({"unit": "لتر", "assumptions": a})


def test_build_overrides_central_bank_and_gap_search():
    findings = [dict(F[0])]
    m = GapMarket()
    gw = SeqGateway()
    ov, notes = build_overrides("مصنع زيت", "تشاد", 1_000_000, findings, extractor=AssumptionExtractor(gw), market=m)
    assert ov["interest"]["base"] == pytest.approx(0.145) and ov["interest"]["confidence"] == "High"
    assert any("البنك المركزي" in n for n in notes)
    assert "util_y1" in m.gaps[0] and ov["util_y1"]["base"] == pytest.approx(0.62)
    assert any("جولة سد الفجوات" in n and "الاستغلال" in n for n in notes)
    assert findings[-1]["url"] == "https://unido.org/u" and gw.n == 2   # المقتطفات أُلحقت بالقائمة نفسها
