"""اختبارات متابعة الأرصدة وتنبيهات نفادها (بلا شبكة: الردود مُحاكاة)."""
from unittest import mock

import pytest

import config
from utils import balance


class FakeResp:
    def __init__(self, status, payload=None, text=""):
        self.status_code, self._p, self.text = status, payload, text or str(payload)

    def json(self):
        return self._p


@pytest.fixture(autouse=True)
def _reset():
    balance._last_alert.clear()
    balance._status.clear()
    yield
    balance._last_alert.clear()
    balance._status.clear()


@pytest.mark.parametrize("msg,code,expected", [
    ("Your credit balance is too low to access the Anthropic API.", 400, "الرصيد غير كافٍ"),
    ("Insufficient Balance", 402, "الرصيد غير كافٍ"),
    ("This request exceeds your plan's set usage limit.", 432, "انتهت الحصة أو الرصيد"),
    ("Your account has run out of searches.", None, "انتهت الحصة أو الرصيد"),
    ("Unauthorized: missing or invalid API key.", 401, "المفتاح غير صالح"),
    ("Google hasn't returned any results for this query.", None, None),
    ("Read timed out", None, None),
])
def test_classify(msg, code, expected):
    assert balance.classify(msg, code) == expected


def test_report_problem_alerts_once_per_hour():
    sent = []
    assert balance.report_problem("claude", "الرصيد غير كافٍ", "credit balance", sender=sent.append)
    assert not balance.report_problem("claude", "الرصيد غير كافٍ", "again", sender=sent.append)
    assert len(sent) == 1 and "Claude" in sent[0] and "billing" in sent[0]
    # خدمة أخرى تُنبَّه بشكل مستقل
    assert balance.report_problem("tavily", "انتهت الحصة أو الرصيد", sender=sent.append)
    assert len(sent) == 2


def test_check_error_ignores_transient_errors():
    with mock.patch.object(balance, "report_problem") as rp:
        assert balance.check_error("serpapi", "Google hasn't returned any results") is None
        rp.assert_not_called()
        assert balance.check_error("serpapi", "Your account has run out of searches.") == "انتهت الحصة أو الرصيد"
        rp.assert_called_once()


def test_gateway_failure_alerts_admin():
    from utils import llm_gateway
    llm_gateway._DOWN.clear()
    gw = llm_gateway.LLMGateway()
    with mock.patch.object(balance, "report_problem") as rp:
        gw._mark_failure("claude", RuntimeError("400 Your credit balance is too low"), None)
        rp.assert_called_once()
        assert rp.call_args[0][:2] == ("claude", "الرصيد غير كافٍ")
    llm_gateway._DOWN.clear()


def test_collect_and_report(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "a")
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "d")
    monkeypatch.setattr(config, "TAVILY_API_KEY", "t")
    monkeypatch.setattr(config, "SERPAPI_API_KEY", "s")

    def fake_get(url, **kw):
        if "deepseek" in url:
            return FakeResp(200, {"is_available": True, "balance_infos": [
                {"currency": "USD", "total_balance": "3.20"}]})
        if "tavily" in url:
            return FakeResp(200, {"account": {"current_plan": "Bootstrap", "plan_usage": 14900,
                                              "plan_limit": 15000, "paygo_usage": 0, "paygo_limit": None}})
        if "serpapi" in url:
            return FakeResp(200, {"plan_name": "Free", "total_searches_left": 180,
                                  "searches_per_month": 250, "this_month_usage": 70})
        raise AssertionError(url)

    def fake_post(url, **kw):
        assert kw["json"]["max_tokens"] == 1
        return FakeResp(400, text='{"error":{"message":"Your credit balance is too low"}}')

    monkeypatch.setattr(balance.requests, "get", fake_get)
    monkeypatch.setattr(balance.requests, "post", fake_post)
    data = balance.collect()
    assert data["tavily"]["left"] == 100
    html = balance.report_html(data, month_cost=12.5)
    assert "3.20 USD" in html and "180" in html and "$12.50" in html
    assert "❌ Claude" in html
    warns = balance.warnings_for(data)
    assert any("DeepSeek" in w for w in warns)       # 3.2 < 5
    assert any("Tavily" in w for w in warns)          # 100 < 200
    assert not any("SerpApi" in w for w in warns)     # 180 >= 20
    assert any("Claude" in w for w in warns)


def test_unconfigured_services(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "TAVILY_API_KEY", "SERPAPI_API_KEY"):
        monkeypatch.setattr(config, k, None)
    html = balance.report_html(balance.collect())
    assert html.count("المفتاح غير مضبوط") >= 4


def test_no_key_in_alert_text(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123:SECRET")
    sent = []
    balance.report_problem("deepseek", "الرصيد غير كافٍ", "Insufficient Balance", sender=sent.append)
    assert "SECRET" not in sent[0]
