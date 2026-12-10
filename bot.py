"""
bot.py — بوت Castlix (القلعة الرقمية) على تليجرام لجمع معلومات وبيانات السوق وترتيبها في ملفات.

الميزات المدمجة:
  * واجهة ترحيبية رصينة.
  * منسق حوار ذكي (ChatOrchestrator) يفهم اللهجات ويدعم التبديل التلقائي بين النماذج (Auto-Failover).
  * تكامل دائم مع PostgreSQL لحفظ المشاريع، الفواتير، وسجلات التكاليف.
  * إدارة الجلسات والأقفال التشغيلية اللحظية عبر Redis.
  * توليد عروض أسعار وفواتير رسمية بصيغة PDF بالهوية المعتمدة عبر أمر /invoice.
  * أمان صارم (Fail-Closed) ومعالجة غير حاجبة (Non-blocking Tasks).
  * تصفية ذكية لأخطاء النشر (Conflict Error Filter) لمنع الرسائل المزعجة أثناء التحديث.
"""
import asyncio
import datetime
import logging
import os
import uuid
from io import BytesIO
from typing import Any, Dict, List

from telegram import ReplyKeyboardMarkup, ReplyKeyboardRemove, Update
from telegram.error import Conflict, NetworkError, TimedOut
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    PersistenceInput,
    PicklePersistence,
    filters,
)

import config
from agents.assumptions_agent import build_overrides
from agents.capex_agent import apply_rent_to_opex, estimate_capex
from agents.chat_orchestrator import ChatOrchestrator
from agents.finance import FinancialModelingAgent, parse_capital
from agents.market import MarketResearchAgent
from agents.presentation import build_deck
from agents.study_team import StudyTeam, recommend
from database import CostLog, Project, InvoiceRecord, SessionLocal, init_db
from redis_cache import cache
from utils.client_files import SUPPORTED_HINT, add_client_doc, client_findings, extract_client_file
from utils import balance
from utils.cost_tracker import CostTracker
from utils.doc_parser import DocParseError, parse_financial_document
from utils.invoice_generator import InvoiceGenerator
from utils.country_data import resolve_country
from utils.report_pdf import build_project_pdf, short_title
from utils.teaser_pdf import build_teaser_pdf
from utils.fao_data import crop_findings, enabled as fao_enabled, resolve_items as resolve_fao_items
from utils.imf_data import imf_findings
from utils.commodity_prices import price_findings, select as select_commodities
from utils.country_data import COUNTRY_EN
from utils.data_age import mark_stale, stale_note
from utils.sector_sources import classify as classify_sectors, sector_queries, source_plan
from utils.usda_psd import psd_findings, select as select_psd
from utils.wb_sector import wb_sector_findings
from utils.tariff_data import tariff_findings
from utils.opex_sources import national_stats_findings, opex_queries, wage_findings
from utils.trade_data import M49, normalize_hs, trade_findings
from agents.verifier import verify_overrides
from agents.opportunity_scan import OpportunityScanAgent, collect_official as scan_official, research_queries
from utils.country_data import country_name_en
from utils.opportunity_pdf import build_scan_pdf
from agents.questions import apply_answers, build_questions, parse_answers, questions_text
from agents.assumptions_agent import merge_client_file_overrides
from utils.project_store import ProjectStore
from utils.telegram_text import esc, safe_send

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", 
    level=logging.INFO
)
# httpx يسجّل رابط كل طلب كاملاً، ورابط تليجرام يحتوي التوكن: نرفع مستواه حتى لا يظهر التوكن في السجلات
for _noisy in ("httpx", "httpcore", "telegram.request"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

TEASER_FILE = "Castlix_Teaser.pdf"             # التقرير المبدئي: ورقتان للمستثمر
DETAILED_FILE = "Castlix_Detailed_Report.pdf"  # التقرير المفصل بأرقامه ومصادره

logger = logging.getLogger("CastlixEngine")

# مهلة قفل الدراسة: يجب أن تتجاوز أطول مسار متوقع (بحث + فريق الوكلاء + بناء الملفات)
PIPELINE_LOCK_SECONDS = 1800

(
    CHOOSE_TRACK,
    NEW_CONSULTATIVE_CHAT,
    NEW_CONFIRM,
    EXISTING_COMPANY_NAME,
    EXISTING_SECTOR,
    EXISTING_CHALLENGE,
    EXISTING_DOCS,
    EXISTING_CONFIRM,
    INVOICE_DETAILS,
    UPDATE_CONFIRM,
    SCAN_COUNTRY,
    SCAN_CONFIRM,
) = range(12)

# حماية مشددة: النظام يفشل مغلقاً تلقائياً
AUTH = filters.User(user_id=list(config.ALLOWED_USER_IDS))
TEXT = filters.TEXT & ~filters.COMMAND & AUTH
UPLOAD = (filters.Document.ALL | filters.PHOTO) & AUTH
YES = ("نعم", "yes", "y", "ok", "تأكيد", "ابدأ", "توكل على الله", "تمام")

DOCS: Dict[int, str] = {}
orchestrator = ChatOrchestrator()
invoice_gen = InvoiceGenerator()


def is_yes(text: str) -> bool:
    t = (text or "").strip().lower()
    return any(w in t for w in YES)


async def admin_notify(app: Application, text: str) -> None:
    target = config.ADMIN_CHAT_ID or next(iter(config.ALLOWED_USER_IDS), None)
    if target:
        await safe_send(app.bot, target, text)


async def finish_tracker(app: Application, tracker: CostTracker) -> None:
    logger.info("cost=%s stages=%s", tracker.total_usd(), tracker.stages)
    tracker.persist()
    await admin_notify(app, tracker.report_html())
    try:  # تنبيه مسبق إذا اقترب رصيد خدمة من النفاد
        warns = await asyncio.to_thread(balance.low_balance_warnings)
        if warns:
            await admin_notify(app, "⚠️ <b>تنبيه رصيد منخفض</b>\n" + "\n".join(f"• {esc(w)}" for w in warns)
                               + "\nللتفاصيل: /balance")
    except Exception:  # noqa: BLE001 — فحص الرصيد لا يوقف التسليم
        logger.warning("تعذر فحص الأرصدة بعد العملية", exc_info=True)


# -----------------------------------------------------------------------------
# بوابات التحقق وإدارة الجلسات
# -----------------------------------------------------------------------------
async def deny(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id if update.effective_user else "?"
    if update.effective_message:
        await update.effective_message.reply_text(
            f"🔒 Castlix في وضع التجربة المغلقة.\nمعرّف حسابك: {uid}\n"
            "أضف هذا الرقم إلى ALLOWED_USER_IDS في إعدادات الخادم لتفعيل الوصول."
        )


async def whoami(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(f"معرّفك: {update.effective_user.id}")


def _month_cost() -> float | None:
    """إجمالي تكلفة العمليات آخر 30 يوماً من جدول cost_logs (تقدير عدّاد البوت)."""
    import datetime
    from sqlalchemy import func
    db = SessionLocal()
    try:
        since = datetime.datetime.utcnow() - datetime.timedelta(days=30)
        return float(db.query(func.coalesce(func.sum(CostLog.total_cost_usd), 0.0))
                     .filter(CostLog.created_at >= since).scalar() or 0.0)
    except Exception:  # noqa: BLE001
        logger.warning("تعذر حساب تكلفة الشهر", exc_info=True)
        return None
    finally:
        db.close()


async def balance_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """أمر المشرف: الأرصدة المتبقية وحالة كل خدمة مدفوعة."""
    uid = update.effective_user.id if update.effective_user else None
    if config.ADMIN_CHAT_ID and uid != config.ADMIN_CHAT_ID:
        await update.message.reply_text("هذا الأمر للمشرف فقط.")
        return
    await update.message.reply_text("⏳ جاري فحص الأرصدة...")
    data = await asyncio.to_thread(balance.collect)
    cost = await asyncio.to_thread(_month_cost)
    await safe_send(context.bot, update.effective_chat.id, balance.report_html(data, cost))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    last = context.user_data.get("last_project")   # آخر مشروع صدر ملفه: يبقى لاستقبال ملفات إضافية لاحقاً
    active = context.user_data.get("active_project")
    last_scan = context.user_data.get("last_scan")   # آخر استكشاف فرص: يبقى لأمر /study
    context.user_data.clear()
    if last:
        context.user_data["last_project"] = last
    if active:
        context.user_data["active_project"] = active
    if last_scan:
        context.user_data["last_scan"] = last_scan
    keyboard = [
        ["1️⃣ جمع بيانات مشروع جديد", "2️⃣ جمع بيانات شركة قائمة"],
        ["🌍 استكشاف الفرص في دولة"],
        ["📄 طلب عرض سعر / فاتورة"]
    ]
    await update.message.reply_text(
        "🏛 <b>Castlix — القلعة الرقمية</b>\n"
        "أهلاً بك. أجمع لك معلومات وبيانات السوق وأرتبها في ملفات جاهزة لاستخدامها في دراستك. اختر المسار المطلوب:\n"
        "🗂 للرجوع إلى مشروع محفوظ وإكمال معلوماته: /projects",
        reply_markup=ReplyKeyboardMarkup(keyboard, one_time_keyboard=True, resize_keyboard=True),
        parse_mode="HTML"
    )
    return CHOOSE_TRACK


async def choose_track(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    choice = update.message.text
    if "مشروع جديد" in choice:
        context.user_data["service_type"] = "NEW_PROJECT"
        await update.message.reply_text(
            "🚀 <b>جمع بيانات مشروع جديد</b>\n\n"
            "يرجى تزويدي بفكرة المشروع، والنطاق الجغرافي المستهدف، "
            "ورأس المال المبدئي إن وُجد (أو اطلب تقديره آلياً من بيانات السوق).\n"
            f"📎 إن كانت لديك ملفات عن المشروع ({SUPPORTED_HINT}) أرسلها في أي وقت قبل البدء لتُعتمد مصدراً للمعلومات.\n\n"
            "👈 <i>ما هو المشروع؟</i>",
            reply_markup=ReplyKeyboardRemove(),
            parse_mode="HTML"
        )
        return NEW_CONSULTATIVE_CHAT

    if "شركة قائمة" in choice:
        context.user_data["service_type"] = "EXISTING_BUSINESS"
        await update.message.reply_text(
            "📈 <b>جمع وترتيب بيانات منشأة قائمة</b>\n\n"
            "⚠️ هذا المسار قيد التطوير: نقوم باستلام بياناتك وقوائمك المالية بأمان لحفظ الطلب وفحصه.\n\n"
            "👈 <b>ما اسم الشركة وفي أي قطاع ودولة تعمل؟</b>",
            reply_markup=ReplyKeyboardRemove(),
            parse_mode="HTML"
        )
        return EXISTING_COMPANY_NAME

    if "عرض سعر" in choice or "فاتورة" in choice:
        return await start_invoice_flow(update, context)

    if "استكشاف" in choice or "فرص" in choice:
        context.user_data["service_type"] = "COUNTRY_SCAN"
        await update.message.reply_text(
            "🌍 <b>استكشاف الفرص في دولة</b>\n\n"
            "أحدد لك فرص المشاريع في أي دولة انطلاقاً من ثرواتها ومواردها الطبيعية وموادها الخام المتاحة "
            "ومؤشراتها الاقتصادية وهيكل تجارتها، من مصادر رسمية ودولية (البنك الدولي، UN Comtrade، FAOSTAT، IMF، USGS...).\n\n"
            "👈 <i>ما الدولة؟</i> ويمكنك إضافة قطاع تفضّله أو نوع مستثمر في الرسالة نفسها "
            "(مثل: «تشاد، التركيز على الزراعة والتصنيع الغذائي»).",
            reply_markup=ReplyKeyboardRemove(),
            parse_mode="HTML"
        )
        return SCAN_COUNTRY

    await update.message.reply_text("يرجى اختيار أحد الخيارات من القائمة.")
    return CHOOSE_TRACK


# -----------------------------------------------------------------------------
# طبقة الحوار الذكي لاستيعاب المشروع
# -----------------------------------------------------------------------------
async def consultative_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_msg = update.message.text.strip()
    tracker = CostTracker("AI_INTAKE", update.effective_user.id)
    
    intake = await asyncio.to_thread(
        orchestrator.process_user_input,
        user_msg,
        context.user_data,
        tracker
    )

    if intake.project_idea:
        context.user_data["project_idea"] = intake.project_idea
    if intake.location:
        context.user_data["location"] = intake.location
    if intake.capital:
        context.user_data["capital"] = intake.capital
    if intake.known_figures:
        context.user_data["known_figures"] = intake.known_figures[:600]

    cache.set_session(update.effective_user.id, context.user_data)

    if intake.is_ready_for_pipeline and context.user_data.get("project_idea") and context.user_data.get("location"):
        d = context.user_data
        capital_disp = d.get("capital") or "تقدير آلي حسب معايير السوق"
        await update.message.reply_text(
            f"{esc(intake.conversational_reply)}\n\n"
            "🏛 <b>نطاق جمع البيانات:</b>\n"
            f"• <b>المشروع:</b> {esc(d['project_idea'])}\n"
            f"• <b>الموقع الجغرافي:</b> {esc(d['location'])}\n"
            f"• <b>رأس المال:</b> {esc(capital_disp)}\n"
            + (f"• <b>أرقام مؤكدة منك:</b> {esc(d['known_figures'])}\n" if d.get("known_figures") else "")
            + (f"• <b>ملفاتك المرفقة:</b> {esc('، '.join(x['name'] for x in d['client_docs']))}\n" if d.get("client_docs") else "")
            + "\n"
            "💡 إن كانت لديك أرقام مؤكدة (الطاقة، أسعار الخام، عروض أسعار المعدات) أضفها الآن أو أرسل ملفاتها لتُعتمد بثقة مرتفعة.\n"
            "هل نبدأ جمع البيانات الآن؟ (نعم / تعديل)",
            parse_mode="HTML"
        )
        return NEW_CONFIRM

    await update.message.reply_text(esc(intake.conversational_reply), parse_mode="HTML")
    return NEW_CONSULTATIVE_CHAT


async def new_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.message.text or "").strip()
    if not is_yes(text) and len(text) > 12:
        # رسالة فيها تفاصيل أو أرقام جديدة: تُعالج مباشرة بدل طلب إعادة كتابتها
        return await consultative_chat(update, context)
    if not is_yes(text):
        await update.message.reply_text(
            "حسناً، تفضل بتوضيح التعديلات أو أي تفاصيل إضافية ترغب في تعديلها:",
            reply_markup=ReplyKeyboardRemove()
        )
        return NEW_CONSULTATIVE_CHAT

    uid = update.effective_user.id
    
    if not cache.acquire_lock(uid, timeout_seconds=PIPELINE_LOCK_SECONDS):
        await update.message.reply_text("⏳ لديك طلب جمع بيانات قيد المعالجة بالفعل. يرجى الانتظار حتى اكتماله.")
        return ConversationHandler.END

    await update.message.reply_text("⏳ بدأ Castlix جمع البيانات وترتيبها. ستصلك الملفات فور جاهزيتها.")
    data = {k: v for k, v in context.user_data.items() if k not in ("last_project", "pending_update")}
    context.user_data["last_project"] = data
    context.application.create_task(run_new_project(context.application, update.effective_chat.id, uid, data))
    return ConversationHandler.END


# -----------------------------------------------------------------------------
# ملفات العميل: تُرفع أثناء وصف المشروع، أو بعد صدور الملف لإصدار نسخة محدّثة
# -----------------------------------------------------------------------------
async def _read_upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """يقرأ الملف أو الصورة المرسلة ويعيد (الاسم، النص) أو None بعد إبلاغ المستخدم بالسبب."""
    msg = update.message
    if msg.photo:
        item, name = msg.photo[-1], f"صورة_{msg.message_id}.jpg"
    else:
        item, name = msg.document, msg.document.file_name or "ملف"
    if (item.file_size or 0) > config.MAX_UPLOAD_MB * 1024 * 1024:
        await msg.reply_text(f"⚠️ حجم الملف يتجاوز الحد المسموح به ({config.MAX_UPLOAD_MB:g} ميغابايت).")
        return None
    await msg.reply_text(f"⏳ جاري قراءة «{name}»...")
    tracker = CostTracker("CLIENT_FILE", update.effective_user.id)
    try:
        tg_file = await context.bot.get_file(item.file_id)
        raw = bytes(await tg_file.download_as_bytearray())
        text, pages = await extract_client_file(raw, name, tracker)
        tracker.add_llama_pages(pages if name.lower().endswith(".pdf") and config.LLAMA_CLOUD_API_KEY else 0)
    except DocParseError as exc:
        await msg.reply_text(f"⚠️ {esc(exc)}", parse_mode="HTML")
        return None
    except Exception:
        logger.exception("client file error")
        await msg.reply_text("⚠️ تعذّرت قراءة الملف. جرّب إرساله بصيغة PDF أو Word.")
        return None
    finally:
        await finish_tracker(context.application, tracker)
    await msg.reply_text(
        f"✅ أضفت «{esc(name)}» إلى معلومات المشروع ({pages} صفحة/ورقة، {len(text):,} حرف). "
        "ستُعتمد بياناته بثقة مرتفعة ويُستشهد بها في الملف باسم «ملف العميل».",
        parse_mode="HTML",
    )
    return name, text


async def new_upload_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    got = await _read_upload(update, context)
    if got:
        context.user_data["client_docs"] = add_client_doc(context.user_data.get("client_docs"), *got)
        cache.set_session(update.effective_user.id, context.user_data)
        if not context.user_data.get("project_idea"):
            await update.message.reply_text("👈 صف لي الآن فكرة المشروع وموقعه، أو أرسل ملفات أخرى.")
    return NEW_CONSULTATIVE_CHAT


async def new_upload_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    got = await _read_upload(update, context)
    if got:
        context.user_data["client_docs"] = add_client_doc(context.user_data.get("client_docs"), *got)
        cache.set_session(update.effective_user.id, context.user_data)
    await update.message.reply_text("هل نبدأ جمع البيانات الآن؟ (نعم / تعديل)")
    return NEW_CONFIRM


async def after_upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """ملف يصل بعد صدور ملف البيانات: يُضاف للمشروع المحفوظ النشط (ويصدر بكلمة «تحديث»)،
    أو لآخر مشروع بالطريقة القديمة إن لم يكن هناك مشروع محفوظ."""
    pid = context.user_data.get("active_project")
    if pid and not context.user_data.get("pending_update"):
        store = ProjectStore()
        p = await asyncio.to_thread(store.get, update.effective_user.id, pid)
        if p:
            got = await _read_upload(update, context)
            if got:
                data = dict(p.get("data") or {})
                data["client_docs"] = add_client_doc(data.get("client_docs"), *got)
                await asyncio.to_thread(store.update, pid, data=data)
                await update.message.reply_text(
                    f"📎 أضفت الملف إلى مشروع #{pid}. أرسل ملفات أو إجابات أخرى، أو اكتب «تحديث» لإصدار نسخة جديدة.")
            return ConversationHandler.END
    base = context.user_data.get("pending_update") or context.user_data.get("last_project")
    if not base:
        await update.message.reply_text(
            "لا يوجد مشروع سابق أضيف إليه هذا الملف. أرسل /start واختر «جمع بيانات مشروع جديد»، "
            "ثم أرسل الملف أثناء وصف المشروع."
        )
        return ConversationHandler.END
    got = await _read_upload(update, context)
    if not got:
        return UPDATE_CONFIRM if context.user_data.get("pending_update") else ConversationHandler.END
    pending = dict(base)
    pending["client_docs"] = add_client_doc(base.get("client_docs"), *got)
    context.user_data["pending_update"] = pending
    title = short_title(pending.get("project_idea", ""))
    await update.message.reply_text(
        f"📘 هل أعيد إصدار ملف <b>{esc(title)}</b> محدّثاً بمعلومات الملفات المرفقة؟ (نعم / لا)\n"
        "يمكنك إرسال ملفات أخرى قبل الموافقة. إعادة الإصدار تعيد جمع البيانات كاملة وتستغرق عدة دقائق.",
        parse_mode="HTML",
    )
    return UPDATE_CONFIRM


async def update_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    pending = context.user_data.pop("pending_update", None)
    if not pending or not is_yes(update.message.text):
        await update.message.reply_text("حسناً، لم أُعد إصدار الملف. الملفات التي أرسلتها لم تُحفظ.")
        return ConversationHandler.END
    uid = update.effective_user.id
    if not cache.acquire_lock(uid, timeout_seconds=PIPELINE_LOCK_SECONDS):
        context.user_data["pending_update"] = pending
        await update.message.reply_text("⏳ لديك طلب جمع بيانات قيد المعالجة بالفعل. أعد المحاولة بعد اكتماله.")
        return UPDATE_CONFIRM
    context.user_data["last_project"] = pending
    await update.message.reply_text("⏳ بدأت إعادة جمع البيانات مع ملفاتك. ستصلك النسخة المحدّثة فور جاهزيتها.")
    context.application.create_task(run_new_project(context.application, update.effective_chat.id, uid, pending))
    return ConversationHandler.END


def official_findings(project: str, location: str, plan: Dict[str, Any], tracker) -> List[Dict[str, Any]]:
    """مقتطفات رسمية من الواجهات المجانية؛ فشل أي مصدر لا يوقف الباقي."""
    c = resolve_country(location) or {}
    iso3, name_ar = c.get("iso3"), c.get("name_ar", "")
    hs = normalize_hs(plan.get("hs_codes"))
    out: List[Dict[str, Any]] = []

    def step(name: str, fn, *args):
        try:
            got = fn(*args) or []
            tracker.stage(name, f"ok: {len(got)} مقتطف" if got else "skipped: لا بيانات")
            return got
        except Exception as exc:  # noqa: BLE001
            logger.exception("%s error", name)
            tracker.stage(name, f"failed: {type(exc).__name__}")
            return []

    out += step("imf", imf_findings, iso3, name_ar)
    # الأجور حسب المهنة (ILOSTAT) وبوابة البيانات الوطنية المفتوحة إن وُجدت للدولة
    out += step("ilostat", wage_findings, iso3, name_ar)
    kws = [str(plan.get("product_en") or "")] + [str(x) for x in (plan.get("raw_materials") or [])[:1]]
    out += step("national_stats", national_stats_findings, iso3, [k for k in kws if k], name_ar)
    # مصادر حسب قطاع المشروع (utils/sector_sources): مؤشرات البنك الدولي، أسعار السلع، USDA PSD
    keys = classify_sectors(project, plan)
    sp = source_plan(keys)
    tracker.stage("sectors", f"ok: {', '.join(keys) or 'عام'}")
    out += step("wb_sector", wb_sector_findings, iso3, c.get("iso2"), name_ar, sp["wb"], sp["labels"])
    hint = " ".join([project] + [str(x) for x in plan.get("raw_materials") or []])
    commodities = select_commodities(hint, sp["pink"])
    if commodities:
        out += step("pinksheet", price_findings, commodities)
    psd_keys = select_psd(project)
    if psd_keys and (sp["psd"] or keys == []):
        out += step("usda_psd", psd_findings, iso3, name_ar, psd_keys)
    trade = step("trade", trade_findings, hs, iso3, name_ar) if hs else []
    out += trade
    if hs:
        markets = [m for f in trade for m in (f.get("importers") or [])]
        home = (M49[iso3], name_ar) if iso3 in M49 else None
        out += step("tariffs", tariff_findings, hs, markets, home)
    if fao_enabled():
        items = resolve_fao_items(project, plan.get("fao_items"))
        if items:
            out += step("faostat", crop_findings, iso3, name_ar, items)
    else:
        tracker.stage("faostat", "skipped: FAOSTAT_BULK=0")
    return out


async def run_new_project(app: Application, chat_id: int, user_id: int, data: Dict[str, Any],
                          project: Dict[str, Any] | None = None) -> None:
    """معالجة غير حاجبة لمسح السوق والنمذجة المالية وحفظ السجلات في PostgreSQL."""
    tracker = CostTracker("NEW_FEASIBILITY", user_id)
    bot = app.bot
    market_html = ""
    market: Dict[str, Any] = {}
    fin = None
    deck_url = None
    project_status = "completed"
    data_notes: List[str] = []
    # رسائل تلجرام تحمل اسم المشروع فقط؛ التفاصيل كلها داخل ملف PDF
    title = short_title(data["project_idea"])

    try:
        team = StudyTeam()
        snapshot = (project or {}).get("snapshot") or None
        answers = (project or {}).get("answers") or {}
        if snapshot:
            # إصدار محدّث لمشروع محفوظ: لقطة البحث نفسها، فلا تتغير الأرقام إلا بإجابات العميل وملفاته
            await safe_send(bot, chat_id, f"🔁 <b>{esc(title)}</b>\nجاري إصدار نسخة محدّثة بإجاباتك وملفاتك...")
            market_html = snapshot.get("market_html") or ""
            market = {"findings": list(snapshot.get("findings") or [])}
            plan = snapshot.get("plan") or {}
            title = snapshot.get("title") or short_title(data["project_idea"], plan)
            capex_bd = snapshot.get("capex_bd")
            overrides = snapshot.get("overrides") or {}
            verification = snapshot.get("verification")
            data_notes.extend(snapshot.get("notes") or [])
            new_docs = [d for d in (data.get("client_docs") or []) if d.get("name") not in (snapshot.get("client_doc_names") or [])]
            if new_docs:
                cf = client_findings(new_docs)
                market["findings"] += cf
                data_notes.append("اعتُمدت ملفاتك الجديدة مصدراً للمعلومات: " + "، ".join(d["name"] for d in new_docs) + ".")
                try:
                    ov_new, _n = await asyncio.to_thread(
                        build_overrides, data["project_idea"], data["location"], None, market["findings"], tracker,
                        None, data.get("known_figures") or "", plan.get("industry"), "")
                    overrides = merge_client_file_overrides(overrides, ov_new, market["findings"])
                    tracker.stage("client_files", f"ok: {len(new_docs)} ملف جديد")
                except Exception as exc:
                    logger.exception("client file assumptions error")
                    tracker.stage("client_files", f"failed: {type(exc).__name__}")
        else:
            # 1. أبحاث ومسح السوق
            if config.TAVILY_API_KEY or config.EXA_API_KEY:
                await safe_send(bot, chat_id, f"🔎 <b>{esc(title)}</b>\nجاري جمع بيانات السوق والمنافسين...")
                try:
                    agent = MarketResearchAgent()
                    market = await asyncio.to_thread(agent.conduct_research, data["project_idea"], data["location"], tracker) or {}
                    market_html = market.get("report_html", "")
                    tracker.stage("market", "ok")
                except Exception as exc:
                    logger.exception("market failure")
                    tracker.stage("market", f"failed: {type(exc).__name__}")
                    data_notes.append("تعذّر استكمال مسح السوق آلياً؛ رُتّبت البيانات المالية على الفرضيات الافتراضية.")
            else:
                tracker.stage("market", "skipped: TAVILY_API_KEY / EXA_API_KEY")

            # 1-ب. وكيل التخطيط + جولة بحث تكميلية بالاستعلامات التي يحددها
            plan: Dict[str, Any] = {}
            if team.gateway.available_any():
                plan = await asyncio.to_thread(team.plan, data["project_idea"], data["location"], data.get("capital", ""), tracker)
                title = short_title(data["project_idea"], plan)
                extra_q = [q for q in (plan.get("search_queries") or []) if isinstance(q, str)][:6]
                if extra_q and (config.TAVILY_API_KEY or config.EXA_API_KEY):
                    try:
                        extra = await asyncio.to_thread(MarketResearchAgent().supplementary_search, extra_q, market.get("findings") or [], tracker)
                        market["findings"] = (market.get("findings") or []) + extra
                        tracker.stage("planner", f"ok: +{len(extra)} مصدر")
                    except Exception as exc:
                        logger.exception("supplementary search error")
                        tracker.stage("planner", f"failed: {type(exc).__name__}")

                # بحث موجّه في مواقع الجهات المتخصصة بقطاع المشروع (OECD-FAO، EIA، USGS، ITU، UNCTAD...)
                if config.TAVILY_API_KEY or config.EXA_API_KEY:
                    try:
                        ctry = resolve_country(data["location"]) or {}
                        product_en = str(plan.get("product_en") or data["project_idea"])[:80]
                        country_en = COUNTRY_EN.get(ctry.get("iso3", ""), data["location"])
                        items = sector_queries(classify_sectors(data["project_idea"], plan), product_en, country_en)
                        # المصروفات الثابتة: تعرفة الكهرباء والمياه من جهات التنظيم، والإيجارات، ومرجع UNIDO
                        items += opex_queries(ctry.get("iso3"), country_en, product_en, datetime.date.today().year)
                        extra = await asyncio.to_thread(MarketResearchAgent().sector_search, items,
                                                        market.get("findings") or [], tracker)
                        market["findings"] = (market.get("findings") or []) + extra
                        tracker.stage("sector_search", f"ok: +{len(extra)} مصدر")
                    except Exception as exc:
                        logger.exception("sector search error")
                        tracker.stage("sector_search", f"failed: {type(exc).__name__}")

            # 1-ب-2. البيانات الرسمية المجانية: IMF وComtrade وWITS وFAOSTAT والبنك الدولي وPink Sheet وUSDA (مخزنة مؤقتاً)
            await safe_send(bot, chat_id, f"🏛 <b>{esc(title)}</b>\nجاري جمع البيانات الرسمية حسب قطاع المشروع (البنك الدولي، IMF، Comtrade، FAOSTAT، USDA)...")
            official = await asyncio.to_thread(official_findings, data["project_idea"], data["location"], plan, tracker)
            market["findings"] = (market.get("findings") or []) + official

            # 1-ج. ملفات العميل: مقتطفات قابلة للاستشهاد («ملف العميل») تُضاف بعد نتائج البحث
            cdocs = data.get("client_docs") or []
            if cdocs:
                cf = client_findings(cdocs)
                market["findings"] = (market.get("findings") or []) + cf
                tracker.stage("client_files", f"ok: {len(cdocs)} ملف، {len(cf)} مقتطف")
                data_notes.append("اعتُمدت ملفات العميل مصدراً للمعلومات: " + "، ".join(d["name"] for d in cdocs) + ".")

            # تنبيه قِدم البيانات: ما عمره أكثر من سنتين يوسم ⚠ في الإحالات ويُذكر في الملاحظات
            n_old = mark_stale(market.get("findings") or [])
            if n_old:
                data_notes.append(stale_note(market["findings"]))
                tracker.stage("data_age", f"ok: {n_old} مصدر قديم")

            # 1-د. رأس المال بنداً بنداً: تسعير المعدات والإنشاء والإيجار والرسوم من بحث ويب مخصص لكل بند
            capex_bd = None
            if (config.TAVILY_API_KEY or config.EXA_API_KEY) and team.gateway.available_any():
                await safe_send(bot, chat_id, f"💰 <b>{esc(title)}</b>\nجاري تسعير المعدات والإنشاء والإيجارات من السوق...")
                try:
                    capex_bd = await asyncio.to_thread(
                        estimate_capex, data["project_idea"], data["location"], data.get("capital", ""),
                        market.get("findings") or [], tracker, data.get("known_figures") or "", plan)
                    if capex_bd:
                        market["findings"] = (market.get("findings") or []) + capex_bd.findings
                        data_notes.extend(capex_bd.notes)
                        tracker.stage("capex", f"ok: {len(capex_bd.items)} بند، {capex_bd.totals()['base']:,.0f} دولار، "
                                               f"{capex_bd.sourced_share():.0%} بأسعار منشورة")
                    else:
                        tracker.stage("capex", "empty")
                except Exception as exc:
                    logger.exception("capex error")
                    tracker.stage("capex", f"failed: {type(exc).__name__}")

            # 2. استخراج الفرضيات من البحث وبيانات الدولة الرسمية (لا رقم بلا مصدر)
            overrides: Dict[str, Dict[str, Any]] = {}
            try:
                capex_usd, _ = parse_capital(data.get("capital"))
                overrides, notes = await asyncio.to_thread(
                    build_overrides,
                    data["project_idea"],
                    data["location"],
                    capex_usd,
                    market.get("findings") or [],
                    tracker,
                    None,
                    data.get("known_figures") or "",
                    plan.get("industry"),
                    capex_bd.context_for_assumptions() if capex_bd else "",
                    MarketResearchAgent() if (config.TAVILY_API_KEY or config.EXA_API_KEY) else None,
                )
                data_notes.extend(apply_rent_to_opex(overrides, capex_bd))
                tracker.stage("assumptions", f"ok: {len(overrides)} فرضية من البحث/البيانات الرسمية")
                data_notes.extend(notes)
            except Exception as exc:
                logger.exception("assumptions error")
                tracker.stage("assumptions", f"failed: {type(exc).__name__}")

            # 2-ب. وكيل التدقيق: يطابق كل رقم بمصدره ويخفض ثقة ما لا يدعمه مصدره
            verification = None
            if overrides:
                try:
                    overrides, vnotes, vreport = await asyncio.to_thread(
                        verify_overrides, overrides, market.get("findings") or [], tracker)
                    verification = vreport.to_dict()
                    if capex_bd and capex_bd.verify_rows:
                        verification["rows"] += capex_bd.verify_rows
                    data_notes.extend(vnotes)
                    tracker.stage("verifier", f"ok: {vreport.checked} مُدقق، {vreport.count('unsupported')} غير مدعوم")
                except Exception as exc:
                    logger.exception("verifier error")
                    tracker.stage("verifier", f"failed: {type(exc).__name__}")

            snapshot = {
                "title": title, "market_html": market_html, "plan": plan,
                "findings": [{**f, "content": (f.get("content") or "")[:1500]} for f in (market.get("findings") or [])],
                "capex_bd": capex_bd.to_dict() if hasattr(capex_bd, "to_dict") else capex_bd,
                "overrides": overrides, "verification": verification, "notes": list(data_notes),
                "client_doc_names": [d.get("name") for d in (data.get("client_docs") or [])],
            }

        # 2-ج. إجابات العميل على الأسئلة الحاسمة: تُعتمد كما هي بثقة مرتفعة
        overrides, ans_notes, ans_capital = apply_answers(overrides, answers)
        data_notes.extend(ans_notes)
        capital = ans_capital or data.get("capital", "")

        # 3. بناء النموذج المالي التفاعلي
        await safe_send(bot, chat_id, f"📐 <b>{esc(title)}</b>\nجاري ترتيب البيانات المالية...")
        try:
            fin = await asyncio.to_thread(
                FinancialModelingAgent().generate_financial_model,
                data["project_idea"],
                data["location"],
                capital or "ابحث أنت",
                market or None,
                overrides or None,
                tracker,
                capex_bd,
            )
            tracker.stage("finance", "ok")
            buf = BytesIO(fin.file_bytes)
            buf.name = "Castlix_Financial_Data.xlsx"
            await bot.send_document(chat_id=chat_id, document=buf, caption=f"📊 البيانات المالية: {title}"[:1000])
            data_notes.extend(fin.warnings)
        except Exception as exc:
            logger.exception("finance error")
            tracker.stage("finance", f"failed: {type(exc).__name__}")
            project_status = "failed"
            await safe_send(bot, chat_id, f"❌ <b>{esc(title)}</b>\nتعذّر ترتيب البيانات المالية. تم إشعار الإدارة الفنية.")

        # 3-ب. فريق الوكلاء يكتب الدراسة ويدققها، ثم تُجمع كلها في ملف PDF واحد
        if fin:
            findings = market.get("findings") or []
            wacc = next((a["base"] for a in fin.assumptions if a["key"] == "wacc"), None)
            draft = None
            if team.gateway.available_any():
                await safe_send(bot, chat_id, f"📚 <b>{esc(title)}</b>\nجاري ترتيب البيانات في ملف وتدقيقها (عدة دقائق)...")
                try:
                    draft = await asyncio.to_thread(
                        team.run, data["project_idea"], data["location"], capital, findings,
                        fin.metrics, fin.scenarios, fin.tornado, fin.undocumented, fin.total_assumptions, wacc,
                        tracker, plan or None, None, reverse=fin.reverse, assumptions=fin.assumptions,
                        failure=fin.failure,
                    )
                    tracker.stage("report", f"ok: {draft.recommendation['code']}, {len(draft.qa_notes)} ملاحظة تدقيق")
                except Exception as exc:
                    logger.exception("report error")
                    tracker.stage("report", f"failed: {type(exc).__name__}")
                    data_notes.append("تعذّر إكمال كتابة الأقسام التفصيلية آلياً؛ يحتوي الملف على المؤشرات المالية فقط.")
            else:
                tracker.stage("report", "skipped: لا يوجد مفتاح نموذج لغوي")
            try:
                reco = draft.recommendation if draft else recommend(
                    fin.metrics, wacc, fin.undocumented, fin.total_assumptions)
                pdf_bytes = await asyncio.to_thread(
                    build_project_pdf, data["project_idea"], data["location"], capital,
                    draft, fin.metrics, fin.scenarios, fin.tornado, fin.assumptions, findings, market_html,
                    data_notes, reco, verification, fin.reverse, fin.failure,
                )
                # التقرير المبدئي أولاً (ورقتان للمستثمر)، ثم التقرير المفصل
                try:
                    teaser_bytes = await asyncio.to_thread(
                        build_teaser_pdf, data["project_idea"], data["location"], capital, draft, fin.metrics,
                        fin.scenarios, findings, reco, market_html)
                    tbuf = BytesIO(teaser_bytes)
                    tbuf.name = TEASER_FILE
                    await bot.send_document(chat_id=chat_id, document=tbuf,
                                            caption=f"📄 التقرير المبدئي للمستثمر: {title}"[:1000])
                    n_fig = len(((getattr(draft, "teaser", None) or {}) if draft else {}).get("market") or [])
                    tracker.stage("teaser", f"ok: {n_fig} رقم لحجم السوق")
                except Exception as exc:
                    logger.exception("teaser error")
                    tracker.stage("teaser", f"failed: {type(exc).__name__}")
                pbuf = BytesIO(pdf_bytes)
                pbuf.name = DETAILED_FILE
                await bot.send_document(chat_id=chat_id, document=pbuf, caption=f"📘 التقرير المفصل: {title}"[:1000])
                tracker.stage("pdf", "ok")
            except Exception as exc:
                logger.exception("pdf error")
                tracker.stage("pdf", f"failed: {type(exc).__name__}")
                await safe_send(bot, chat_id, f"⚠️ <b>{esc(title)}</b>\nتعذّر إصدار ملف البيانات؛ البيانات المالية مرفقة أعلاه.")

            # 4. العرض التقديمي: يبنيه البوت من الأرقام نفسها بقالب Castlix (PPTX قابل للتعديل + PDF)
            try:
                deck = await asyncio.to_thread(
                    build_deck, data["project_idea"], data["location"], capital, draft,
                    metrics=fin.metrics, scenarios=fin.scenarios, tornado=fin.tornado, findings=findings,
                    recommendation=reco, failure=fin.failure, assumptions=fin.assumptions, reverse=fin.reverse,
                    market_summary=market_html,
                )
                for raw, name in ((deck.pptx, "Castlix_Presentation.pptx"), (deck.pdf, "Castlix_Presentation.pdf")):
                    dbuf = BytesIO(raw)
                    dbuf.name = name
                    await bot.send_document(chat_id=chat_id, document=dbuf, caption=f"🎯 العرض التقديمي: {title}"[:1000])
                tracker.stage("presentation", f"ok: {deck.slides} شريحة")
            except Exception as exc:
                logger.exception("presentation error")
                tracker.stage("presentation", f"failed: {type(exc).__name__}")

        # 4-ب. حفظ المشروع برقم ثابت، وإرسال الأسئلة الحاسمة التي تحتاج إجابة من العميل
        pid = (project or {}).get("id")
        if fin:
            try:
                questions = build_questions(fin.assumptions, overrides, answers)
                store = ProjectStore()
                if pid:
                    store.update(pid, title=title, data=data, snapshot=snapshot, questions=questions, answers=answers,
                                 version=int((project or {}).get("version") or 1) + 1)
                else:
                    pid = await asyncio.to_thread(store.create, user_id, title, data, snapshot, questions, answers)
                ud = getattr(app, "user_data", None)
                if ud is not None:
                    ud[user_id]["active_project"] = pid
                await safe_send(bot, chat_id, questions_text(pid, title, questions, len(answers)))
                tracker.stage("project_file", f"ok: #{pid}, {len(questions)} سؤال")
            except Exception as exc:
                logger.exception("project store error")
                tracker.stage("project_file", f"failed: {type(exc).__name__}")

        # 5. توثيق وحفظ سجل المشروع في PostgreSQL
        if SessionLocal:
            db = None
            try:
                db = SessionLocal()
                p_record = Project(
                    user_id=user_id,
                    project_idea=data.get("project_idea", ""),
                    location=data.get("location", ""),
                    capital_text=data.get("capital", ""),
                    capital_usd=fin.capital_usd if fin else None,
                    status=project_status,
                    market_summary=market_html[:2000] if market_html else None,
                    finance_metrics=fin.metrics if fin else None,
                    deck_url=deck_url
                )
                db.add(p_record)
                db.commit()
                logger.info("تم حفظ المشروع ومؤشراته في جدول projects بـ PostgreSQL.")
            except Exception as exc:
                logger.error(f"فشل حفظ المشروع في قاعدة البيانات: {exc}")
                if db:
                    db.rollback()
            finally:
                if db:
                    db.close()

        await safe_send(bot, chat_id, f"✅ اكتمل جمع بيانات: <b>{esc(title)}</b>"
                        + (f" (مشروع #{pid})" if pid else "") + "\n"
                        "📎 أجب عن الأسئلة أعلاه أو أرسل ملفات إضافية، ثم اكتب «تحديث» لإصدار نسخة محدّثة.")
    finally:
        cache.release_lock(user_id)
        await finish_tracker(app, tracker)


# -----------------------------------------------------------------------------
# استكشاف الفرص في دولة: الثروات والموارد والمؤشرات ← فرص مرتبة بمصفوفة تقييم ثابتة
# -----------------------------------------------------------------------------
async def scan_country(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.message.text or "").strip()
    country = resolve_country(text)
    if not country:
        await update.message.reply_text("لم أتعرف على الدولة. اكتب اسمها بالعربية أو الإنجليزية (مثل: تشاد، Brazil).")
        return SCAN_COUNTRY
    # ما بعد اسم الدولة تركيز اختياري يحدده المستخدم
    focus = text if len(text) > len(country["name_ar"]) + 3 else ""
    context.user_data["scan"] = {"country": country, "focus": focus[:300]}
    await update.message.reply_text(
        "🌍 <b>نطاق الاستكشاف:</b>\n"
        f"• <b>الدولة:</b> {esc(country['name_ar'])}\n"
        + (f"• <b>التركيز:</b> {esc(focus[:300])}\n" if focus else "• <b>التركيز:</b> كل القطاعات\n")
        + "\nيستغرق الإعداد عدة دقائق ويصلك ملف PDF بالفرص المرتبة. هل نبدأ؟ (نعم / تعديل)",
        parse_mode="HTML",
    )
    return SCAN_CONFIRM


async def scan_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.message.text or "").strip()
    if not is_yes(text):
        if len(text) > 3:   # رسالة فيها دولة أو تركيز جديد
            return await scan_country(update, context)
        await update.message.reply_text("حسناً، اكتب الدولة والتركيز المطلوب:")
        return SCAN_COUNTRY
    uid = update.effective_user.id
    if not cache.acquire_lock(uid, timeout_seconds=PIPELINE_LOCK_SECONDS):
        await update.message.reply_text("⏳ لديك طلب قيد المعالجة بالفعل. يرجى الانتظار حتى اكتماله.")
        return ConversationHandler.END
    scan = dict(context.user_data.get("scan") or {})
    await update.message.reply_text("⏳ بدأ Castlix استكشاف الفرص. ستصلك الملفات فور جاهزيتها.")
    context.application.create_task(run_country_scan(context.application, update.effective_chat.id, uid, scan))
    return ConversationHandler.END


async def run_country_scan(app: Application, chat_id: int, user_id: int, scan: Dict[str, Any]) -> None:
    """بيانات الدولة الرسمية + بحث موجّه + وكيل الفرص + ملف PDF."""
    tracker = CostTracker("COUNTRY_SCAN", user_id)
    bot = app.bot
    country, focus = scan["country"], scan.get("focus") or ""
    name = country["name_ar"]
    notes: List[str] = []
    try:
        await safe_send(bot, chat_id, f"🏛 <b>فرص {esc(name)}</b>\nجاري جمع بيانات الدولة الرسمية "
                                      "(البنك الدولي، Comtrade، FAOSTAT، IMF)...")
        findings, profile, signals = await asyncio.to_thread(scan_official, country, tracker)
        if not signals.get("top_exports"):
            notes.append(f"لم تتوفر بيانات تجارة مفصلة لـ {name} في UN Comtrade لآخر أربع سنوات؛ "
                         "فجوات القيمة المضافة لم تُحسب آلياً.")

        if config.TAVILY_API_KEY or config.EXA_API_KEY:
            await safe_send(bot, chat_id, f"🔎 <b>فرص {esc(name)}</b>\nجاري البحث في مصادر الثروات والاستثمار "
                                          "(USGS، EITI، IFC، UNCTAD، IRENA، جهة الاستثمار الوطنية)...")
            try:
                items = research_queries(name, country_name_en(country["iso3"]), country["iso3"], focus)
                extra = await asyncio.to_thread(MarketResearchAgent().sector_search, items, findings, tracker)
                findings += extra
                tracker.stage("scan_search", f"ok: +{len(extra)} مصدر")
            except Exception as exc:
                logger.exception("scan search error")
                tracker.stage("scan_search", f"failed: {type(exc).__name__}")
        else:
            tracker.stage("scan_search", "skipped: TAVILY_API_KEY / EXA_API_KEY")
            notes.append("البحث الموجّه غير مفعّل؛ اعتمد الملف على البيانات الرسمية المفتوحة فقط.")

        n_old = mark_stale(findings)
        if n_old:
            notes.append(stale_note(findings))

        agent = OpportunityScanAgent()
        if not agent.gateway.available_any():
            await safe_send(bot, chat_id, "❌ لا يوجد نموذج لغوي متاح لتحليل الفرص. تم إشعار الإدارة الفنية.")
            tracker.stage("scan_agent", "skipped: لا يوجد مفتاح نموذج لغوي")
            return
        await safe_send(bot, chat_id, f"🧭 <b>فرص {esc(name)}</b>\nجاري تحديد الفرص وتقييمها (عدة دقائق)...")
        draft = await asyncio.to_thread(agent.run, country, focus, findings, signals, tracker)
        tracker.stage("scan_agent", f"ok: {len(draft.opportunities)} فرصة")

        pdf = await asyncio.to_thread(build_scan_pdf, draft, findings, profile, notes)
        buf = BytesIO(pdf)
        buf.name = "Castlix_Opportunity_Scan.pdf"
        await bot.send_document(chat_id=chat_id, document=buf, caption=f"🌍 استكشاف الفرص: {name}"[:1000])
        tracker.stage("scan_pdf", "ok")

        ops = draft.opportunities
        ud = getattr(app, "user_data", None)
        if ud is not None:
            ud[user_id]["last_scan"] = {"country": country, "opportunities": [
                {"rank": o["rank"], "title": o["title"], "thesis": o.get("thesis", "")[:500],
                 "sector": o.get("sector", "")} for o in ops]}
        if ops:
            lines = "\n".join(f"{o['rank']}. {esc(o['title'])} — <b>{o['total']:.0f}</b>/100" for o in ops[:5])
            await safe_send(bot, chat_id, f"✅ اكتمل استكشاف الفرص في <b>{esc(name)}</b>\n\n<b>أعلى الفرص ترتيباً:</b>\n{lines}\n\n"
                                          "📎 لجمع بيانات مشروع لأي فرصة أرسل /study ثم رقمها، مثل: /study 1")
        else:
            await safe_send(bot, chat_id, f"⚠️ اكتمل ملف بيانات {esc(name)} دون قائمة فرص؛ التفاصيل في الملف.")
    except Exception as exc:
        logger.exception("country scan error")
        tracker.stage("scan", f"failed: {type(exc).__name__}")
        await safe_send(bot, chat_id, f"❌ تعذّر إكمال استكشاف الفرص في {esc(name)}. تم إشعار الإدارة الفنية.")
    finally:
        cache.release_lock(user_id)
        await finish_tracker(app, tracker)


async def study_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """/study N: ينقل فرصة من آخر استكشاف إلى مسار جمع بيانات مشروع جديد."""
    scan = context.user_data.get("last_scan") or {}
    ops = scan.get("opportunities") or []
    arg = (context.args or [""])[0] if getattr(context, "args", None) else ""
    op = next((o for o in ops if str(o["rank"]) == str(arg).strip()), None)
    if not op:
        await update.message.reply_text("أرسل /study ثم رقم الفرصة من آخر استكشاف (مثل: /study 1)."
                                        if ops else "لا يوجد استكشاف فرص سابق. ابدأ من /start ثم «استكشاف الفرص في دولة».")
        return ConversationHandler.END
    context.user_data.update({
        "service_type": "NEW_PROJECT",
        "project_idea": f"{op['title']}. {op.get('thesis', '')}"[:600],
        "location": scan["country"]["name_ar"],
    })
    context.user_data.pop("capital", None)
    context.user_data.pop("known_figures", None)
    context.user_data.pop("client_docs", None)
    await update.message.reply_text(
        "🏛 <b>نطاق جمع البيانات:</b>\n"
        f"• <b>المشروع:</b> {esc(op['title'])}\n"
        f"• <b>الموقع الجغرافي:</b> {esc(scan['country']['name_ar'])}\n"
        "• <b>رأس المال:</b> تقدير آلي حسب معايير السوق\n\n"
        "يمكنك تحديد المدينة أو رأس المال أو أي أرقام مؤكدة الآن، أو أرسل «نعم» للبدء.",
        parse_mode="HTML",
    )
    return NEW_CONFIRM


# -----------------------------------------------------------------------------
# المشاريع المحفوظة: الرجوع إليها، والإجابة عن الأسئلة الحاسمة، وإصدار نسخة محدّثة
# -----------------------------------------------------------------------------
UPDATE_WORDS = ("تحديث", "حدث", "حدّث", "update", "إصدار", "اصدار")


async def projects_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    items = await asyncio.to_thread(ProjectStore().list, uid)
    if not items:
        await update.message.reply_text("لا توجد مشاريع محفوظة بعد. أرسل /start لجمع بيانات مشروع جديد.")
        return
    lines = ["🗂 <b>مشاريعك المحفوظة</b>", ""]
    for p in items:
        open_q = len(p.get("questions") or [])
        lines.append(f"<b>#{p['id']}</b> — {esc(p['title'])} (نسخة {p.get('version') or 1}، "
                     f"{open_q} سؤال مفتوح، {len(p.get('answers') or {})} إجابة)")
    lines += ["", "لفتح مشروع: /project ورقمه، مثل <code>/project " + str(items[0]["id"]) + "</code>"]
    await safe_send(context.bot, update.effective_chat.id, "\n".join(lines))


async def project_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    arg = "".join(context.args or []).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")).lstrip("#")
    if not arg.isdigit():
        await update.message.reply_text("اكتب رقم المشروع بعد الأمر، مثل: /project 12 (القائمة في /projects).")
        return
    p = await asyncio.to_thread(ProjectStore().get, uid, int(arg))
    if not p:
        await update.message.reply_text("لم أجد مشروعاً بهذا الرقم في مشاريعك. راجع /projects.")
        return
    context.user_data["active_project"] = p["id"]
    await safe_send(context.bot, update.effective_chat.id,
                    questions_text(p["id"], p["title"], p.get("questions") or [], len(p.get("answers") or {})))


async def project_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """رسالة نصية خارج الحوار: إجابات عن أسئلة المشروع النشط، أو «تحديث» لإصدار نسخة جديدة."""
    uid = update.effective_user.id
    pid = context.user_data.get("active_project")
    if not pid:
        await update.message.reply_text("أرسل /start لمشروع جديد، أو /projects للرجوع إلى مشروع محفوظ.")
        return
    store = ProjectStore()
    p = await asyncio.to_thread(store.get, uid, pid)
    if not p:
        context.user_data.pop("active_project", None)
        await update.message.reply_text("لم أعد أجد هذا المشروع. راجع /projects.")
        return
    text = (update.message.text or "").strip()
    if any(w == text or text.startswith(w) for w in UPDATE_WORDS):
        if not cache.acquire_lock(uid, timeout_seconds=PIPELINE_LOCK_SECONDS):
            await update.message.reply_text("⏳ لديك طلب قيد المعالجة بالفعل. أعد المحاولة بعد اكتماله.")
            return
        await update.message.reply_text(f"⏳ أُصدر الآن نسخة محدّثة من مشروع #{pid} بإجاباتك ({len(p.get('answers') or {})}).")
        context.application.create_task(run_new_project(context.application, update.effective_chat.id, uid,
                                                        p.get("data") or {}, project=p))
        return
    got, errors = parse_answers(text, p.get("questions") or [])
    if not got:
        await safe_send(context.bot, update.effective_chat.id,
                        ("⚠️ " + " ".join(esc(e) for e in errors) + "\n" if errors else "")
                        + f"لم أجد إجابة بالشكل المطلوب لمشروع #{pid}. اكتب رقم السؤال ثم القيمة، مثل "
                          "<code>1: 1200</code>، أو اكتب <b>تحديث</b> لإصدار نسخة جديدة. الأسئلة: /project " + str(pid))
        return
    answers = {**(p.get("answers") or {}), **got}
    remaining = [q for q in (p.get("questions") or []) if q["key"] not in answers]
    await asyncio.to_thread(store.update, pid, answers=answers)
    by_key = {q["key"]: q for q in p.get("questions") or []}
    lines = [f"✅ حفظت {len(got)} إجابة لمشروع #{pid}:"]
    for k, a in got.items():
        lines.append(f"• {by_key[k]['n']}) {esc(a['text'])}")
    lines += [f"⚠️ {esc(e)}" for e in errors]
    lines.append(f"بقي {len(remaining)} سؤال مفتوح. أرسل المزيد، أو اكتب <b>تحديث</b> لإصدار نسخة جديدة الآن.")
    await safe_send(context.bot, update.effective_chat.id, "\n".join(lines))


# -----------------------------------------------------------------------------
# مسار الفواتير وعروض الأسعار الرسمية (PDF)
# -----------------------------------------------------------------------------
async def start_invoice_flow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text(
        "📄 <b>إصدار عرض سعر أو فاتورة رسمية (PDF)</b>\n\n"
        "يرجى إرسال تفاصيل الوثيقة بصيغة مفصولة بعلامة (|) كالتالي:\n"
        "<code>نوع الوثيقة (فاتورة / عرض سعر) | اسم العميل | المؤسسة أو الشركة | القيمة | العملة</code>\n\n"
        "<i>مثال تطبيقي:</i>\n"
        "<code>عرض سعر | سالم الحارثي | الخليج للتطوير | 1200 | OMR</code>",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode="HTML"
    )
    return INVOICE_DETAILS


async def handle_invoice_details(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    parts = [p.strip() for p in text.split("|")]
    
    if len(parts) < 4:
        await update.message.reply_text(
            "⚠️ التنسيق غير مكتمل. يرجى إرسال الحقول مفصولة بعلامة (|).\nمثال: عرض سعر | سالم الحارثي | الخليج للتطوير | 1200 | OMR"
        )
        return INVOICE_DETAILS

    doc_type = "INVOICE" if "فاتورة" in parts[0] else "QUOTATION"
    client_name = parts[1]
    client_org = parts[2]
    
    try:
        rate = float(parts[3].replace(",", ""))
    except ValueError:
        rate = 500.0

    currency = parts[4].upper() if len(parts) > 4 else "USD"
    doc_number = f"CAS-{uuid.uuid4().hex[:6].upper()}"

    await update.message.reply_text("⏳ جاري توليد وثيقة PDF الرسمية بالهوية المعتمدة...")

    items = [{
        "desc": "خدمة جمع وترتيب بيانات السوق للمشروع (Castlix)",
        "qty": 1,
        "rate": rate
    }]

    pdf_bytes = await asyncio.to_thread(
        invoice_gen.generate_document,
        doc_type=doc_type,
        doc_number=doc_number,
        client_name=client_name,
        client_org=client_org,
        items=items,
        currency=currency,
        notes="الدفع مستحق خلال 14 يوماً من تاريخ الإصدار عبر التحويل البنكي المعتمد."
    )

    if SessionLocal:
        db = None
        try:
            db = SessionLocal()
            inv_record = InvoiceRecord(
                doc_number=doc_number,
                doc_type=doc_type,
                client_name=client_name,
                client_org=client_org,
                amount=rate,
                currency=currency,
                status="issued"
            )
            db.add(inv_record)
            db.commit()
            logger.info("تم توثيق الفاتورة في جدول invoices بـ PostgreSQL.")
        except Exception as exc:
            logger.error(f"فشل حفظ الفاتورة في قاعدة البيانات: {exc}")
            if db:
                db.rollback()
        finally:
            if db:
                db.close()

    buf = BytesIO(pdf_bytes)
    buf.name = f"{doc_type}_{doc_number}.pdf"
    
    caption = f"📄 <b>تم إصدار الوثيقة بنجاح</b>\n• النوع: {doc_type}\n• الرقم المرجعي: #{doc_number}\n• العميل: {client_name}"
    await update.message.reply_document(document=buf, caption=caption, parse_mode="HTML")
    return ConversationHandler.END


# -----------------------------------------------------------------------------
# مسار تشخيص وفحص الشركات القائمة
# -----------------------------------------------------------------------------
async def existing_company_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["company_name"] = update.message.text.strip()[:200]
    await update.message.reply_text("📌 <b>ما هو القطاع ونموذج العمل الحالي؟</b>", parse_mode="HTML")
    return EXISTING_SECTOR


async def existing_sector(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["sector"] = update.message.text.strip()[:200]
    await update.message.reply_text("📌 <b>ما هو الهدف من جمع البيانات؟</b> (هوامش الربحية، سياسات التسعير، التوسع)", parse_mode="HTML")
    return EXISTING_CHALLENGE


async def existing_challenge(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["challenge"] = update.message.text.strip()[:300]
    await update.message.reply_text("📎 يمكنك إرفاق القوائم المالية (PDF أو Excel) الآن، أو كتابة «بدون مرفقات».", parse_mode="HTML")
    return EXISTING_DOCS


async def existing_docs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    d = context.user_data
    d["has_file"], d["parsed_pages"] = False, 0
    doc = update.message.document
    if doc:
        if (doc.file_size or 0) > config.MAX_UPLOAD_MB * 1024 * 1024:
            await update.message.reply_text(f"⚠️ حجم الملف يتجاوز الحد المسموح به ({config.MAX_UPLOAD_MB:g} ميغابايت).")
            return EXISTING_DOCS
        await update.message.reply_text("⏳ جاري فحص المستند واستخراج البيانات المحاسبية...")
        try:
            tg_file = await context.bot.get_file(doc.file_id)
            raw = bytes(await tg_file.download_as_bytearray())
            text, pages = await parse_financial_document(raw, doc.file_name or "file")
            d.update(has_file=True, parsed_pages=pages, file_name=doc.file_name, extracted_chars=len(text))
            DOCS[update.effective_user.id] = text
            msg = f"✅ تمت قراءة الملف «{esc(doc.file_name)}» بنجاح ({pages} صفحة/جدول)."
        except DocParseError as exc:
            msg = f"⚠️ {esc(exc)}"
        except Exception:
            logger.exception("doc parse error")
            msg = "⚠️ تعذّرت قراءة المستند بالشكل المطلوب."
        await update.message.reply_text(msg, parse_mode="HTML")
    else:
        await update.message.reply_text("تمت المتابعة دون إرفاق ملفات.")

    await update.message.reply_text(
        "🏛 <b>ملخص الطلب:</b>\n"
        f"• المنشأة: {esc(d['company_name'])}\n• القطاع: {esc(d['sector'])}\n• الهدف: {esc(d['challenge'])}\n"
        f"• المرفقات: {'مرفقة' if d['has_file'] else 'غير متوفرة'}\n\nهل ترغب في اعتماد وحفظ الطلب؟ (نعم / إلغاء)",
        parse_mode="HTML"
    )
    return EXISTING_CONFIRM


async def existing_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_yes(update.message.text):
        await update.message.reply_text("تم إلغاء الطلب. يمكنك إرسال /start للبدء مجدداً.")
        return ConversationHandler.END
    d = context.user_data
    tracker = CostTracker("EXISTING_DIAGNOSTIC_REQUEST", update.effective_user.id)
    tracker.add_llama_pages(d.get("parsed_pages", 0))
    tracker.stage("diagnostic_analysis", "skipped: قيد التطوير الميداني")
    await update.message.reply_text(
        "📝 تم تسجيل الطلب بنجاح. سيتم ترتيب البيانات وموافاتكم بملف البيانات.",
        parse_mode="HTML"
    )
    await admin_notify(
        context.application,
        f"📥 <b>طلب بيانات منشأة جديد</b>\n• {esc(d.get('company_name'))} | {esc(d.get('sector'))}\n"
        f"• الهدف: {esc(d.get('challenge'))}\n• المرفقات: {esc(d.get('file_name', 'بدون ملف'))}"
    )
    await finish_tracker(context.application, tracker)
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text("تم إلغاء الإجراء الحالي.", reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END


# -----------------------------------------------------------------------------
# معالج الأخطاء المركزي مع تصفية أخطاء Conflict أثناء النشر
# -----------------------------------------------------------------------------
async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    # 1. تجاهل خطأ التعارض الشائع عند تداخل الحاويات في مرحلة الـ Rolling Deployment
    if isinstance(context.error, Conflict):
        logger.warning("تم رصد Telegram Conflict (طبيعي ومؤقت أثناء تبديل الحاويات في Railway).")
        return

    # 2. أخطاء الشبكة المؤقتة مع خوادم تليجرام: المكتبة تعيد المحاولة تلقائياً، فلا داعي لإزعاج المشرف
    if isinstance(context.error, (NetworkError, TimedOut)):
        logger.warning("خطأ شبكة مؤقت مع تليجرام: %s", type(context.error).__name__)
        return

    logger.error("خطأ تشغيلي غير معالج", exc_info=context.error)
    
    # 3. إرسال الأخطاء الحقيقية غير المعالجة فقط للمشرف
    await admin_notify(
        context.application, 
        f"❗ تنبيه تشغيلي: <code>{esc(type(context.error).__name__)}: {esc(str(context.error)[:300])}</code>"
    )


async def post_init(app: Application) -> None:
    init_db()
    if not config.ALLOWED_USER_IDS:
        logger.warning("ALLOWED_USER_IDS غير مضبوط — النظام مغلق تلقائياً (Fail-Closed).")


def build_application() -> Application:
    if not config.TELEGRAM_BOT_TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN مفقود في إعدادات البيئة")
    os.makedirs(os.path.dirname(config.PERSISTENCE_PATH) or ".", exist_ok=True)
    persistence = PicklePersistence(
        filepath=config.PERSISTENCE_PATH,
        store_data=PersistenceInput(bot_data=False, chat_data=False, callback_data=False)
    )
    app = ApplicationBuilder().token(config.TELEGRAM_BOT_TOKEN).persistence(persistence).post_init(post_init).build()

    conv = ConversationHandler(
        entry_points=[
            CommandHandler("start", start, filters=AUTH),
            CommandHandler("invoice", start_invoice_flow, filters=AUTH),
            CommandHandler("study", study_cmd, filters=AUTH),
            MessageHandler(UPLOAD, after_upload),
        ],
        states={
            CHOOSE_TRACK: [MessageHandler(TEXT, choose_track)],
            NEW_CONSULTATIVE_CHAT: [MessageHandler(UPLOAD, new_upload_chat), MessageHandler(TEXT, consultative_chat)],
            NEW_CONFIRM: [MessageHandler(UPLOAD, new_upload_confirm), MessageHandler(TEXT, new_confirm)],
            EXISTING_COMPANY_NAME: [MessageHandler(TEXT, existing_company_name)],
            EXISTING_SECTOR: [MessageHandler(TEXT, existing_sector)],
            EXISTING_CHALLENGE: [MessageHandler(TEXT, existing_challenge)],
            EXISTING_DOCS: [MessageHandler(filters.Document.ALL & AUTH, existing_docs), MessageHandler(TEXT, existing_docs)],
            EXISTING_CONFIRM: [MessageHandler(TEXT, existing_confirm)],
            INVOICE_DETAILS: [MessageHandler(TEXT, handle_invoice_details)],
            UPDATE_CONFIRM: [MessageHandler(UPLOAD, after_upload), MessageHandler(TEXT, update_confirm)],
            SCAN_COUNTRY: [MessageHandler(TEXT, scan_country)],
            SCAN_CONFIRM: [MessageHandler(TEXT, scan_confirm)],
        },
        fallbacks=[CommandHandler("cancel", cancel, filters=AUTH), CommandHandler("start", start, filters=AUTH),
                   CommandHandler("study", study_cmd, filters=AUTH)],
        conversation_timeout=3600,
        name="castlix_main",
        persistent=True,
    )
    app.add_handler(CommandHandler("whoami", whoami))
    app.add_handler(CommandHandler("balance", balance_cmd, filters=AUTH))
    app.add_handler(CommandHandler("projects", projects_cmd, filters=AUTH))
    app.add_handler(CommandHandler("project", project_cmd, filters=AUTH))
    app.add_handler(conv)
    app.add_handler(MessageHandler(TEXT, project_text))   # إجابات الأسئلة و«تحديث» خارج الحوار
    app.add_handler(MessageHandler(~AUTH & ~filters.Regex(r"^/whoami"), deny), group=1)
    app.add_error_handler(on_error)
    return app


def main() -> None:
    app = build_application()
    logger.info("Castlix Engine is running (allowed users: %d)", len(config.ALLOWED_USER_IDS))
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
