"""توزيع المهام على مستويات النماذج، والتخزين المؤقت للسياق المشترك، وحساب التكلفة لكل نموذج."""
import json
from types import SimpleNamespace

import pytest

from agents.study_team import MISSING_PROMPT, PLANNER_PROMPT, RISK_PROMPT, WRITER_SYSTEM, StudyTeam
from utils import llm_gateway as gw
from utils.cost_tracker import CostTracker


class _Stream:
    def __init__(self, res):
        self.res = res

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.res


def _res(model, text="ok", **usage):
    u = {"input_tokens": 100, "output_tokens": 50, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    u.update(usage)
    return SimpleNamespace(model=model, stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)],
                           usage=SimpleNamespace(**u))


class FakeClaude:
    """يسجل معاملات كل طلب، ويميز بين المسار التجريبي (beta) والعادي."""

    def __init__(self):
        self.calls = []
        outer = self

        class _Api:
            def __init__(self, kind):
                self.kind = kind

            def stream(self, **kw):
                outer.calls.append((self.kind, "stream", kw))
                return _Stream(_res(kw["model"]))

            def create(self, **kw):
                outer.calls.append((self.kind, "create", kw))
                return _res(kw["model"], cache_creation_input_tokens=5000, input_tokens=3)

        self.messages = _Api("ga")
        self.beta = SimpleNamespace(messages=_Api("beta"))


@pytest.fixture
def claude_gw(monkeypatch):
    monkeypatch.setattr(gw, "_DOWN", {})
    monkeypatch.setattr(gw, "DEFAULT_ORDER", ["claude", "deepseek"])
    g = gw.LLMGateway()
    g.claude_client = FakeClaude()
    return g


def test_tiers_pick_model_effort_and_fallbacks(claude_gw):
    t = CostTracker("test", 1)
    for tier in ("heavy", "light", "fast"):
        claude_gw.generate_with_failover("p", "s", tracker=t, tier=tier)
    calls = claude_gw.claude_client.calls
    assert [c[2]["model"] for c in calls] == [gw.TIER_MODELS["heavy"], gw.TIER_MODELS["light"], gw.TIER_MODELS["fast"]]
    assert [c[2]["output_config"]["effort"] for c in calls] == [gw.TIER_EFFORT[k] for k in ("heavy", "light", "fast")]
    # Opus و Sonnet عبر المسار التجريبي مع fallbacks؛ Haiku لا يقبلها فيذهب للمسار العادي بدونها
    assert calls[0][0] == calls[1][0] == "beta" and calls[0][2]["fallbacks"] == "default"
    assert calls[2][0] == "ga" and "fallbacks" not in calls[2][2] and "betas" not in calls[2][2]
    assert set(t.llm_models) == set(gw.TIER_MODELS.values())


def test_default_tiers_are_opus_sonnet_haiku():
    assert gw.TIER_MODELS["heavy"].startswith("claude-opus")
    assert gw.TIER_MODELS["light"].startswith("claude-sonnet")
    assert gw.TIER_MODELS["fast"].startswith("claude-haiku")


def test_shared_context_is_cached_block_first(claude_gw):
    claude_gw.generate_with_failover("المهمة", "s", shared_context="سياق طويل")
    content = claude_gw.claude_client.calls[0][2]["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "سياق طويل", "cache_control": {"type": "ephemeral"}}
    assert content[1]["text"] == "المهمة"


def test_shared_context_prepended_for_other_providers(monkeypatch):
    g = gw.LLMGateway()
    monkeypatch.setattr(g, "available", lambda p: p == "deepseek")
    seen = {}

    def fake(provider, prompt, system_prompt, model, temperature, mt, tracker, json_mode=False):
        seen["prompt"] = prompt
        return "ok"

    monkeypatch.setattr(g, "_call_openai_compatible", fake)
    g._call_single("deepseek", "المهمة", "s", shared_context="سياق")
    assert seen["prompt"] == "سياق\n\nالمهمة"


def test_prewarm_writes_cache_without_output(claude_gw):
    t = CostTracker("test", 1)
    assert claude_gw.prewarm("نظام", "سياق", tracker=t)
    kind, method, kw = claude_gw.claude_client.calls[0]
    assert method == "create" and kw["max_tokens"] == 0
    assert kw["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert t.llm_models[gw.TIER_MODELS["heavy"]][2] == 5000   # كتابة الذاكرة المؤقتة مسجلة


def test_prewarm_skipped_when_claude_not_first(claude_gw, monkeypatch):
    monkeypatch.setattr(gw, "DEFAULT_ORDER", ["deepseek", "claude"])
    assert not claude_gw.prewarm("نظام", "سياق")
    assert claude_gw.claude_client.calls == []


def test_cost_per_model_with_cache():
    t = CostTracker("test", 1)
    t.add_llm(1_000_000, 1_000_000, model="claude-opus-5-5")
    t.add_llm(1_000_000, 1_000_000, model="claude-haiku-5-5")
    t.add_llm(0, 0, model="claude-opus-5-5", cache_write=1_000_000, cache_read=1_000_000)
    by = t.llm_cost_by_model()
    assert by["claude-opus-5-5"] == pytest.approx(4 + 20 + 5 + 0.2)
    assert by["claude-haiku-5-5"] == pytest.approx(0.6)
    assert t.breakdown_usd()["llm"] == pytest.approx(29.8)
    assert "claude-haiku-5-5" in t.report_html()


class RecordingGateway:
    def __init__(self):
        self.calls = []
        self.warm = []

    def available_any(self):
        return True

    def prewarm(self, system, shared, tier="heavy", tracker=None):
        self.warm.append((system, shared))
        return True

    def generate_with_failover(self, prompt, system_prompt, tracker=None, max_tokens=None, **kw):
        self.calls.append((system_prompt, kw))
        if system_prompt.startswith(PLANNER_PROMPT):
            return json.dumps({"sector": "أغذية", "key_questions": {}, "search_queries": []})
        if system_prompt.startswith(RISK_PROMPT):
            return json.dumps({"risks": []})
        if system_prompt.startswith(MISSING_PROMPT):
            return json.dumps({"items": []})
        if system_prompt == WRITER_SYSTEM:
            return "الطلب 1000 طن [1]."
        return json.dumps({"issues": []})


def test_study_team_routes_tiers_and_shares_writer_prefix():
    from agents.finance import FinancialModelingAgent
    fin = FinancialModelingAgent().generate_financial_model("مصنع", "صحار", "1 مليون دولار")
    g = RecordingGateway()
    StudyTeam(gateway=g, max_workers=2).run(
        "مصنع", "صحار", "1 مليون دولار", [{"url": "u", "title": "t", "content": "الطلب 1000 طن"}],
        fin.metrics, fin.scenarios, fin.tornado, fin.undocumented, fin.total_assumptions, 0.10)
    writers = [kw for sys_p, kw in g.calls if sys_p == WRITER_SYSTEM]
    assert len(writers) >= 5
    # كل الكتّاب يرسلون السياق المشترك نفسه حرفياً، وهو ما سُخِّن قبلهم
    assert len({w["shared_context"] for w in writers}) == 1
    assert g.warm == [(WRITER_SYSTEM, writers[0]["shared_context"])]
    light = {sys_p.split("\n")[0] for sys_p, kw in g.calls if kw.get("tier") == "light"}
    assert {p.split("\n")[0] for p in (PLANNER_PROMPT, RISK_PROMPT, MISSING_PROMPT)} <= light


def test_tier_order_routes_heavy_to_gemini(monkeypatch):
    monkeypatch.setattr(gw, "_DOWN", {})
    monkeypatch.setattr(gw, "TIER_ORDER", {"heavy": ["gemini", "claude"], "light": [], "fast": []})
    monkeypatch.setattr(gw, "DEFAULT_ORDER", ["claude"])
    g = gw.LLMGateway()
    monkeypatch.setattr(g, "available", lambda p: p in ("gemini", "claude"))
    calls = []
    monkeypatch.setattr(g, "_call_single", lambda p, *a, **kw: calls.append((p, kw.get("tier"))) or "ok")
    g.generate_with_failover("p", "s")                 # heavy → Gemini أولاً
    g.generate_with_failover("p", "s", tier="light")   # light → الترتيب العام
    assert calls == [("gemini", "heavy"), ("claude", "light")]
    assert not g.prewarm("s", "ctx")                    # لا تسخين لذاكرة Claude إن لم يكن هو الأول


def test_gemini_call_uses_effort_not_temperature(monkeypatch):
    monkeypatch.setattr(gw, "GEMINI_EFFORT", "medium")
    seen = {}

    class _Completions:
        def create(self, **kw):
            seen.update(kw)
            return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
                                   choices=[SimpleNamespace(message=SimpleNamespace(content="نص"), finish_reason="stop")])

    g = gw.LLMGateway()
    g._openai_clients["gemini"] = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    t = CostTracker("test", 1)
    assert g._call_openai_compatible("gemini", "p", "s", "gemini-4-neon", 0.2, 32000, t) == "نص"
    assert seen["reasoning_effort"] == "medium" and "temperature" not in seen
    assert t.llm_cost_by_model()["gemini-4-neon"] == pytest.approx((10 * 3 + 5 * 15) / 1e6)
