"""بوابة النماذج: الترتيب، تخطي المزودين بلا مفاتيح، والانتقال عند الفشل."""
import pytest

from utils import llm_gateway as gw


def _gateway(monkeypatch, available, behaviour):
    g = gw.LLMGateway()
    monkeypatch.setattr(g, "available", lambda p: p in available)
    calls = []

    def fake_call(p, prompt, system_prompt, **kw):
        calls.append(p)
        result = behaviour[p]
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(g, "_call_single", fake_call)
    return g, calls


def test_failover_skips_missing_and_failing(monkeypatch):
    g, calls = _gateway(
        monkeypatch,
        available={"claude", "xai"},
        behaviour={"claude": RuntimeError("down"), "xai": "ok"},
    )
    assert g.generate_with_failover("p", "s", preferred_order=["claude", "deepseek", "xai"]) == "ok"
    assert calls == ["claude", "xai"]  # deepseek تُخطي لعدم وجود مفتاح


def test_all_fail_raises(monkeypatch):
    g, _ = _gateway(monkeypatch, available={"claude"}, behaviour={"claude": RuntimeError("x")})
    with pytest.raises(RuntimeError):
        g.generate_with_failover("p", "s", preferred_order=["claude"])


def test_no_retired_default_models():
    retired = {"claude-3-5-sonnet-20241022", "deepseek-chat", "grok-2-latest"}
    assert not retired & set(gw.DEFAULT_MODELS.values())
