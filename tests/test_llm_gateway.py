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


def test_parse_json_loose_handles_fences_and_trailing_commas():
    assert gw.parse_json_loose('```json\n{"a": [1, 2,],}\n```') == {"a": [1, 2]}
    assert gw.parse_json_loose('النتيجة: {"x": 1} انتهى') == {"x": 1}
    with pytest.raises(ValueError):
        gw.parse_json_loose("")


def test_generate_json_retries_then_switches_provider(monkeypatch):
    g, calls = _gateway(monkeypatch, available={"deepseek", "xai"},
                        behaviour={"deepseek": "ليس JSON", "xai": '{"ok": true}'})
    assert g.generate_json("p", "s", preferred_order=["deepseek", "xai"]) == {"ok": True}
    assert calls == ["deepseek", "deepseek", "xai"]   # محاولتان على المزود ثم التالي


def test_account_error_trips_circuit_breaker(monkeypatch):
    monkeypatch.setattr(gw, "_DOWN", {})
    err = RuntimeError("400 Your credit balance is too low to access the Anthropic API")
    g, calls = _gateway(monkeypatch, available={"claude", "deepseek"},
                        behaviour={"claude": err, "deepseek": "ok"})
    stages = {}
    tracker = type("T", (), {"stage": lambda self, k, v: stages.__setitem__(k, v)})()
    assert g.generate_with_failover("p", "s", preferred_order=["claude", "deepseek"], tracker=tracker) == "ok"
    assert g.generate_with_failover("p", "s", preferred_order=["claude", "deepseek"]) == "ok"
    assert calls == ["claude", "deepseek", "deepseek"]   # Claude لا يُستدعى ثانية بعد خطأ الرصيد
    assert gw.provider_problems() == {"claude": "الرصيد غير كافٍ"}
    assert "الرصيد" in stages["llm_claude"]
    gw._DOWN.clear()


def test_ask_json_with_plain_gateway():
    class Plain:
        def generate_with_failover(self, **kw):
            return '```json\n{"items": []}\n```'
    assert gw.ask_json(Plain(), "p", "s") == {"items": []}
