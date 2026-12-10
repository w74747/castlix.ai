"""اختبار تشغيل المسار الكامل مع بوت وهمي: يتحقق من التسلسل وإرسال الملف وتقرير التكلفة وتحرير القفل."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("ALLOWED_USER_IDS", "7")
    monkeypatch.setenv("ADMIN_CHAT_ID", "7")
    import importlib, config, bot
    importlib.reload(config)
    monkeypatch.setattr(config, "COST_LOG_PATH", str(tmp_path / "costs.jsonl"))
    monkeypatch.setattr(config, "PERSISTENCE_PATH", str(tmp_path / "state.pkl"))   # ملف المشاريع المحفوظة
    monkeypatch.setattr(config, "TAVILY_API_KEY", "t")
    monkeypatch.setenv("CASTLIX_OFFLINE", "1")
    return importlib.reload(bot), config, tmp_path


def _app():
    sent = {"msgs": [], "docs": []}
    bot_obj = MagicMock()
    bot_obj.send_message = AsyncMock(side_effect=lambda **kw: sent["msgs"].append(kw["text"]))
    bot_obj.send_document = AsyncMock(side_effect=lambda **kw: sent["docs"].append(kw))
    return SimpleNamespace(bot=bot_obj), sent


def test_full_pipeline_with_fake_market(env, monkeypatch):
    bot, config, tmp = env

    class FakeMarket:
        def conduct_research(self, idea, loc, tracker=None):
            tracker.add_tavily(1)
            tracker.add_tavily(1)
            return {
                "claims": [{"category": "x"}], 
                "errors": [], 
                "report_html": "<b>سوق</b> <script>"
            }

    monkeypatch.setattr(bot, "MarketResearchAgent", FakeMarket)
    app, sent = _app()
    from redis_cache import cache
    assert cache.acquire_lock(7)
    asyncio.run(
        bot.run_new_project(
            app, 
            99, 
            7, 
            {
                "project_idea": "مصنع <تدوير>", 
                "location": "صحار", 
                "capital": "2 مليون دولار"
            }
        )
    )

    names = [d["document"].name for d in sent["docs"]]
    assert names == ["Castlix_Financial_Data.xlsx", "Castlix_Teaser.pdf",   # الإكسيل ثم التقرير المبدئي
                     "Castlix_Detailed_Report.pdf",                          # ثم التقرير المفصل
                     "Castlix_Presentation.pptx", "Castlix_Presentation.pdf"]   # ثم العرض بصيغتيه
    assert all(len(d["caption"]) < 200 for d in sent["docs"])    # التسمية اسم المشروع فقط، لا تفاصيل
    assert cache.acquire_lock(7)                                 # القفل حُرر للمستخدم
    cache.release_lock(7)
    assert (tmp / "costs.jsonl").exists()                        # التكلفة سُجلت فعلياً
    all_text = "\n".join(sent["msgs"])
    assert "تقرير استهلاك وتكلفة" in all_text                             # وصل تقرير التكلفة للإدارة
    assert "presentation" not in all_text                       # العرض يُبنى داخلياً بلا مفتاح خارجي ولا يفشل


def test_pipeline_survives_market_failure(env, monkeypatch):
    bot, config, tmp = env

    class Boom:
        def conduct_research(self, *a, **k):
            raise RuntimeError("api down")

    monkeypatch.setattr(bot, "MarketResearchAgent", Boom)
    app, sent = _app()
    from redis_cache import cache
    assert cache.acquire_lock(7)
    asyncio.run(
        bot.run_new_project(
            app, 
            99, 
            7, 
            {
                "project_idea": "x", 
                "location": "y", 
                "capital": "ابحث أنت"
            }
        )
    )
    assert len(sent["docs"]) == 5                                # النموذج المالي والملف والعرض يُسلَّمان رغم فشل السوق
    assert cache.acquire_lock(7)                                 # تحرير القفل
    cache.release_lock(7)
    assert any("failed" in m for m in sent["msgs"])              # الفشل يظهر في السجلات وتقرير الإدارة بشفافية


def test_pipeline_uses_client_files(env, monkeypatch):
    bot, config, tmp = env

    class FakeMarket:
        def conduct_research(self, idea, loc, tracker=None):
            return {"findings": [], "report_html": ""}

    monkeypatch.setattr(bot, "MarketResearchAgent", FakeMarket)
    seen = {}
    real_pdf = bot.build_project_pdf

    def spy(*a, **k):
        seen["findings"], seen["notes"] = a[8], a[10]
        return real_pdf(*a, **k)

    monkeypatch.setattr(bot, "build_project_pdf", spy)
    app, sent = _app()
    from redis_cache import cache
    assert cache.acquire_lock(7)
    asyncio.run(bot.run_new_project(app, 99, 7, {
        "project_idea": "مصنع زيت سمسم", "location": "تشاد", "capital": "",
        "client_docs": [{"name": "عرض.docx", "text": "عرض سعر خط العصر 480,000 دولار"}],
    }))
    names = [d["document"].name for d in sent["docs"]]
    assert "Castlix_Detailed_Report.pdf" in names
    assert any(f.get("client") and "480,000" in f["content"] for f in seen["findings"])
    assert any("عرض.docx" in n for n in seen["notes"])
    all_text = "\n".join(sent["msgs"])
    assert "أرسل ملفات إضافية" in all_text                       # دعوة لإرسال ملفات وإجابات بعد الصدور
    assert "مشروع #1" in all_text                               # حُفظ المشروع برقم ثابت


def test_upload_after_report_offers_update(env, monkeypatch):
    bot, config, tmp = env
    monkeypatch.setattr(bot, "_read_upload", AsyncMock(return_value=("عرض.docx", "عرض سعر 480,000")))
    started = []
    monkeypatch.setattr(bot, "run_new_project", lambda app, chat, uid, data: started.append(data) or asyncio.sleep(0))
    replies = []
    msg = SimpleNamespace(text="نعم", reply_text=AsyncMock(side_effect=lambda t, **k: replies.append(t)))
    upd = SimpleNamespace(message=msg, effective_user=SimpleNamespace(id=7), effective_chat=SimpleNamespace(id=99))
    ctx = SimpleNamespace(user_data={}, application=SimpleNamespace(create_task=lambda c: asyncio.ensure_future(c)))

    # بلا مشروع سابق: يطلب البدء بـ /start
    assert asyncio.run(bot.after_upload(upd, ctx)) == bot.ConversationHandler.END
    # بعد صدور ملف مشروع: يعرض إعادة الإصدار ثم يبدأ بالملفات الجديدة
    ctx.user_data["last_project"] = {"project_idea": "مصنع زيت سمسم", "location": "تشاد"}
    assert asyncio.run(bot.after_upload(upd, ctx)) == bot.UPDATE_CONFIRM

    async def confirm():
        state = await bot.update_confirm(upd, ctx)
        await asyncio.sleep(0)
        return state
    assert asyncio.run(confirm()) == bot.ConversationHandler.END
    assert started and started[0]["client_docs"][0]["name"] == "عرض.docx"
    assert ctx.user_data["last_project"]["client_docs"]
    from redis_cache import cache
    cache.release_lock(7)
