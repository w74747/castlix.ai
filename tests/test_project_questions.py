"""حفظ المشروع، الأسئلة الحاسمة، الإجابات، والإصدار المحدّث من لقطة البحث نفسها."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from agents.assumptions_agent import merge_client_file_overrides, validate_assumptions
from agents.questions import apply_answers, build_questions, parse_answers, parse_value
from tests.test_investor_focus import FINDINGS, _data
from tests.test_pipeline import _app, env  # noqa: F401  (fixture)
from utils.project_store import FileBackend, ProjectStore


def _ov():
    raw = {"name": "بذور السمسم", "price": 1598, "source_ref": 1, "input_per_unit": 1.12, "other_var_cost": 160}
    ov, _w, _u = validate_assumptions(_data(raw), FINDINGS, None)
    return ov


def _assumptions(ov):
    from agents.finance import default_assumptions
    return [{"key": a.key, "label": a.label, "unit": a.unit, "base": a.base, "confidence": a.confidence,
             "source": a.source} for a in default_assumptions(None, "x", ov)]


def test_questions_cover_mix_prices_and_raw_material():
    ov = _ov()
    qs = build_questions(_assumptions(ov), ov)
    keys = [q["key"] for q in qs]
    assert keys[:2] == ["mix:0", "mix:1"]                       # أسعار المنتجات الرئيسية أولاً
    assert "raw:price" in keys and "raw:other" in keys and "price" not in keys and "var_cost" not in keys
    assert [q["n"] for q in qs] == list(range(1, len(qs) + 1)) and len(qs) <= 8
    assert not any(k in keys for k in ("debt_share", "tenor", "terminal_g"))   # الافتراضات الهيكلية لا تُسأل


def test_parse_answers_formats():
    qs = [{"n": 1, "key": "raw:price", "kind": "money", "text": "q1"}, {"n": 2, "key": "util_y1", "kind": "pct", "text": "q2"},
          {"n": 3, "key": "capex", "kind": "money", "text": "q3"}, {"n": 4, "key": "nwc_pct", "kind": "months", "text": "q4"}]
    got, errors = parse_answers("١: ١٬٢٠٠ دولار\n2) 60%\n3- 1.5 مليون\n4: 6\n9: 5", qs)
    assert got["raw:price"]["value"] == 1200 and abs(got["util_y1"]["value"] - 0.6) < 1e-9
    assert got["capex"]["value"] == 1.5e6 and abs(got["nwc_pct"]["value"] - 0.5) < 1e-9
    assert errors and "9" in errors[0]
    assert parse_value("0.35", "pct") == 0.35


def test_answers_override_numbers_both_directions():
    ov = _ov()
    floor = 1598 * 1.12 + 160
    assert abs(ov["var_cost"]["base"] - floor) < 1e-6
    ans = {"raw:price": {"value": 1100, "text": "1100", "question": "q", "kind": "money"},
           "mix:0": {"value": 5000, "text": "5000", "question": "q", "kind": "money"},
           "capex": {"value": 900000, "text": "900 ألف", "question": "q", "kind": "money"}}
    new, notes, capital = apply_answers(ov, ans)
    assert abs(new["var_cost"]["base"] - (1100 * 1.12 + 160)) < 1e-6    # ينخفض أيضاً لا يرتفع فقط
    assert new["price"]["mix"][0]["price"] == 5000
    assert abs(new["price"]["base"] - (0.3 * 5000 + 0.35 * 3100 + 0.35 * 280)) < 1e-6
    assert capital == "900,000 دولار" and new["capex"]["confidence"] == "High"
    assert ov["price"]["mix"][0]["price"] == 4200                       # الأصل لم يُعدّل
    qs = build_questions(_assumptions(new), new, ans)
    assert not any(q["key"] in ans for q in qs)                         # ما أُجيب عنه لا يُسأل ثانية


def test_merge_takes_only_client_file_numbers():
    findings = [{"title": "a"}, {"title": "عرض", "client": True}]
    old = {"price": {"base": 1, "source": "[1] a"}, "capex": {"base": 5, "source": "تقدير"}}
    new = {"price": {"base": 2, "source": "[1] a"}, "capex": {"base": 9, "source": "[2] عرض"}}
    out = merge_client_file_overrides(old, new, findings)
    assert out["price"]["base"] == 1 and out["capex"]["base"] == 9


def test_store_isolates_users(tmp_path):
    st = ProjectStore(FileBackend(str(tmp_path / "p.json")))
    pid = st.create(7, "مشروع", {"project_idea": "x"}, {"findings": []}, [{"n": 1, "key": "capex"}])
    assert st.get(7, pid)["title"] == "مشروع" and st.get(8, pid) is None
    st.update(pid, answers={"capex": {"value": 1}}, version=2)
    assert st.get(7, pid)["answers"]["capex"]["value"] == 1 and [p["id"] for p in st.list(7)] == [pid]


def test_answer_then_update_reuses_snapshot(env, monkeypatch):
    bot, config, tmp = env
    calls = {"market": 0}

    class FakeMarket:
        def conduct_research(self, idea, loc, tracker=None):
            calls["market"] += 1
            return {"findings": [], "report_html": ""}

    monkeypatch.setattr(bot, "MarketResearchAgent", FakeMarket)
    app, sent = _app()
    app.user_data = {7: {}}
    from redis_cache import cache
    assert cache.acquire_lock(7)
    asyncio.run(bot.run_new_project(app, 99, 7, {"project_idea": "مصنع زيت سمسم", "location": "تشاد", "capital": ""}))
    pid = app.user_data[7]["active_project"]
    p = bot.ProjectStore().get(7, pid)
    assert p["questions"] and p["snapshot"]["overrides"] is not None
    q = next(q for q in p["questions"] if q["key"] == "fixed_opex")

    replies = []
    msg = SimpleNamespace(text=f"{q['n']}: 250000", reply_text=AsyncMock(side_effect=lambda t, **k: replies.append(t)))
    upd = SimpleNamespace(message=msg, effective_user=SimpleNamespace(id=7), effective_chat=SimpleNamespace(id=99))
    started = []
    ctx = SimpleNamespace(user_data={"active_project": pid}, bot=app.bot, args=[],
                          application=SimpleNamespace(create_task=lambda c: started.append(c), bot=app.bot,
                                                      user_data=app.user_data))
    asyncio.run(bot.project_text(upd, ctx))
    assert bot.ProjectStore().get(7, pid)["answers"]["fixed_opex"]["value"] == 250000

    msg.text = "تحديث"
    asyncio.run(bot.project_text(upd, ctx))
    assert started and cache.acquire_lock(7) is False                # «تحديث» حجز القفل قبل البدء
    sent["docs"].clear()
    asyncio.run(started[0])
    assert calls["market"] == 1                                  # لا بحث جديد: لقطة البحث نفسها
    p2 = bot.ProjectStore().get(7, pid)
    assert p2["version"] == 2 and not any(x["key"] == "fixed_opex" for x in p2["questions"])
    assert any(d["document"].name == "Castlix_Detailed_Report.pdf" for d in sent["docs"])
