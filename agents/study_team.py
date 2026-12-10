"""
study_team.py — فريق الوكلاء الذي يجمع بيانات المشروع ويرتبها في أقسام.

التسلسل:
  1. وكيل التخطيط (Planner): يحدد نوع القطاع والأسئلة الجوهرية لكل قسم واستعلامات بحث إضافية.
  2. جولة بحث تكميلية بالاستعلامات التي حددها المخطط (تُضاف للمقتطفات المرقمة).
  3. وكلاء متخصصون (بالتوازي): السوق، الفني والتشغيلي، القانوني والتراخيص، الموارد البشرية،
     المخاطر (جدول)، ثم قراءة الأداء المالي من أرقام النموذج فقط.
  4. وكيل التدقيق (Auditor): فحوص آلية للإحالات + مراجعة نقدية بنموذج لغوي، ثم جولة تصحيح واحدة
     للأقسام التي عليها ملاحظات.
  5. الملخص التنفيذي والتوصية: التوصية نفسها تُحسب بقواعد ثابتة من المؤشرات المالية (لا يقررها النموذج).

قاعدة عامة لكل الوكلاء: كل رقم في النص يجب أن يحمل إحالة [n] لمقتطف موجود، أو يأتي من النموذج المالي.
"""
from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from agents.finance_core import describe_reverse, payback_text
from utils.damodaran import INDUSTRIES
from utils.llm_gateway import LLMGateway, ask_json
from utils.data_age import stale_tag
from utils.sector_sources import classify, keys_help, source_plan, sources_note

logger = logging.getLogger("CastlixStudyTeam")

COMMON_RULES = """قواعد إلزامية:
- اكتب بالعربية الفصحى بأسلوب بيوت الخبرة: كل فقرة تبدأ بالاستنتاج ثم الدليل.
- فرّق دائماً بين الحقيقة والاستنتاج:
  * الحقيقة رقم أو معلومة وردت في مقتطف، وتتبعها إحالة لرقم المقتطف بين قوسين مربعين مثل [4]. لا تُحِل إلى رقم غير موجود.
  * الاستنتاج تفسيرك أو حكمك أو ربطك بين الحقائق: ابدأ جملته بكلمة «استنتاج:» حرفياً (مثل: «استنتاج: الطلب المحلي وحده لا يكفي لتشغيل الطاقة كاملة.»).
    لا يحمل الاستنتاج رقماً جديداً لم يرد في المقتطفات أو في مؤشرات النموذج المالي.
- ما لا تجده في المقتطفات من أرقام أو معلومات اكتب عنه «تعذّر التحقق» مع تحديد ما الذي تعذّر التحقق منه
  (مثل: «حجم السوق المحلي للمنتج: تعذّر التحقق، فلا يوجد رقم رسمي في المصادر المتاحة.»).
  لا تملأ الفراغ برقم تقديري أو نطاق تخميني أو متوسط عالمي، ولا تخترع أسماء شركات أو جهات أو قوانين.
- المقتطفات الموسومة «(ملف من العميل)» معلومات قدّمها صاحب المشروع من ملفاته: اعتمدها وأحِل إليها كبقية المقتطفات، واذكر أنها من ملف العميل عند عرض أرقامها، وإن تعارضت مع البحث فاعرض الرقمين وأشر للتعارض.
- المقتطفات الموسومة «⚠ بيانات قديمة (سنة)» أقدم من سنتين: إن استخدمت رقماً منها فاذكر سنته صراحةً ونبّه إلى أنه قد لا يعكس الوضع الحالي.
- الأرقام المالية (NPV، IRR، الإيرادات...) تُؤخذ حصراً من كتلة "مؤشرات النموذج المالي" دون تعديل.
- هذا ملف جمع وترتيب بيانات مبدئية، لا دراسة جدوى: لا تستخدم عبارات «دراسة جدوى» أو «مجدٍ» أو «نوصي بالاستثمار»، ولا تقدّم توصية استثمارية. اعرض البيانات وما تشير إليه وما يحتاج تحققاً.
- اكتب لمستثمر يريد أن يعرف ربحية المشروع ومخاطره: اذكر فقط ما يؤثر في الإيراد أو التكلفة أو الاستثمار أو المخاطر أو قابلية التنفيذ.
  لا تسرد معلومات عامة عن القطاع، ولا تكرر رقماً أو معلومة وردت في مؤشرات النموذج أو يغطيها قسم آخر، ولا تعرض توقعات سوقية بعيدة المدى
  (مثل حجم سوق عالمي في 2033) إلا في سطر واحد إن لزم، مع تقديم البيانات الفعلية المرصودة (تجارة، إنتاج، أسعار) عليها.
- ما تعذّر التحقق منه اجمعه في نقطة واحدة مختصرة في آخر القسم بعنوان «ما يحتاج تحققاً»، بلا شرح مطوّل.
- التنسيق: فقرات قصيرة، و"### " للعناوين الفرعية، و"- " للنقاط. بلا جداول Markdown وبلا رموز تعبيرية."""

# نظام موحد لكل كتّاب الأقسام (الدور المحدد يأتي في الطلب) حتى تتطابق بداية الطلبات ويُعاد استخدام الذاكرة المؤقتة
WRITER_SYSTEM = f"أنت خبير في فريق جمع بيانات المشاريع، ويحدد الطلب تخصصك والقسم المطلوب.\n{COMMON_RULES}"

SECTIONS: Dict[str, Dict[str, str]] = {
    "market": {
        "title": "بيانات السوق والمنافسة",
        "words": "300 إلى 450",
        "brief": "حجم السوق والطلب واتجاهاته، الشرائح المستهدفة، المنافسون الرئيسيون وموقعهم، "
                 "الأسعار السائدة، الحصة السوقية الممكنة بمنطق واضح، واستراتيجية الدخول والتسويق.",
    },
    "technical": {
        "title": "البيانات الفنية والتشغيلية",
        "words": "250 إلى 400",
        "brief": "وصف المنتج/الخدمة، العملية التشغيلية أو الإنتاجية، الطاقة والمعدات والتقنية، "
                 "الموقع ومتطلباته، سلسلة الإمداد والمواد الخام، والجدول الزمني للتنفيذ.",
    },
    "legal": {
        "title": "الإطار القانوني والتراخيص",
        "words": "150 إلى 250",
        "brief": "الشكل القانوني المناسب، التراخيص والموافقات والجهات المختصة، متطلبات الملكية الأجنبية "
                 "والتوطين، الاشتراطات البيئية والصحية، والحوافز الاستثمارية المتاحة.",
    },
    "hr": {
        "title": "الهيكل التنظيمي والموارد البشرية",
        "words": "100 إلى 180",
        "brief": "الهيكل التنظيمي المقترح، الوظائف الرئيسية وعددها، متطلبات التوطين، "
                 "ومستويات الرواتب إن وُجدت في المقتطفات.",
    },
    "value_chain": {
        "title": "فرص التصنيع التحويلي من المواد الخام المحلية",
        "words": "150 إلى 250، وأقرب فرصتين أو ثلاث فقط",
        "brief": "المواد الخام المتوفرة في بلد المشروع ذات الصلة بالنشاط (زراعية أو حيوانية أو معدنية أو نفطية) وحجم إنتاجها "
                 "أو تصديرها كما تظهر في المقتطفات الرسمية (FAOSTAT، USDA PSD، Comtrade، البنك الدولي، USGS)، ثم الصناعات "
                 "التحويلية الممكنة عليها مرتبة بقربها من قدرات البلد الحالية: المنتج المصنّع، والمادة الخام، والدليل على توفرها، "
                 "وأسعار المادة الخام والمنتج المصنّع إن وردت (Pink Sheet، Comtrade)، وما يلزم للتحقق. "
                 "اذكر كيف يمكن للمشروع الحالي أن يستفيد منها (تكامل رأسي، منتجات ثانوية، استبدال واردات). "
                 "لا تقترح صناعة بلا دليل على توفر مادتها الخام في المقتطفات؛ ما لا دليل عليه يُكتب «تعذّر التحقق».",
    },
    "financial": {
        "title": "البيانات والتقديرات المالية",
        "words": "200 إلى 320",
        "brief": "قراءة مؤشرات النموذج المالي كما يقرؤها مستثمر: إجمالي الاحتياج التمويلي (النفقات الرأسمالية ورأس المال العامل)، "
                 "هامش الوحدة (سعر البيع مقابل ثمن المادة الخام وبقية التكلفة)، الربحية والعائد خلال 5 سنوات مقارنة بمعدل الخصم، "
                 "الاسترداد، قدرة خدمة الدين، وأهم افتراضين تتوقف عليهما النتيجة. الجداول (السيناريوهات والحساسية والجدول السنوي) "
                 "معروضة بجانب النص، فلا تعِد سرد أرقامها. لا تضف أرقاماً جديدة.",
    },
}

# أقسام تُكتب فقط حين يتطلبها قطاع المشروع (utils/sector_sources.VALUE_CHAIN_SECTORS)
OPTIONAL_SECTIONS = {"value_chain"}

PLANNER_PROMPT = """أنت قائد فريق جمع وترتيب بيانات المشاريع. خطط لجمع البيانات قبل الكتابة.
أجب بـ JSON فقط:
{
  "project_title": "اسم مختصر للمشروع من 3 إلى 8 كلمات يصلح عنواناً لغلاف ملف البيانات",
  "sector": "تصنيف القطاع بكلمات قليلة",
  "business_model": "جملة واحدة",
  "key_questions": {"market": ["..."], "technical": ["..."], "legal": ["..."], "hr": ["..."]},
  "hs_codes": ["حتى 3 رموز HS من 6 أرقام للمنتج الرئيسي ومادته الخام إن كان سلعة مادية، مثل 151550 لزيت السمسم و120740 لبذوره؛ قائمة فارغة للخدمات"],
  "search_queries": ["حتى 6 استعلامات بحث دقيقة بالعربية أو الإنجليزية تسد فجوات البيانات"],
  "industry": "اسم قطاع واحد حرفياً من قائمة قطاعات Damodaran أدناه، الأقرب لنشاط المشروع",
  "fao_items": ["حتى رمزين رقميين لبنود FAOSTAT إن كان المشروع يعتمد على محصول زراعي (مثل 289 للسمسم، 242 للفول السوداني، 577 للتمور)؛ قائمة فارغة لغير ذلك"],
  "product_en": "المنتج أو الخدمة الرئيسية بالإنجليزية في كلمتين إلى أربع (مثل sesame oil، frozen beef، last-mile delivery)",
  "sector_keys": ["من 1 إلى 3 رموز حرفياً من قائمة قطاعات المصادر أدناه، الأقرب لنشاط المشروع، الأهم أولاً"],
  "raw_materials": ["حتى 5 مواد خام يُرجَّح توفرها في بلد المشروع ولها صلة بالنشاط أو بصناعات تحويلية قريبة منه، بالإنجليزية بكلمة أو كلمتين (مثل sesame، limestone، natural gas)؛ قائمة فارغة إن لم تنطبق"]
}
قطاعات المصادر: """ + keys_help() + """
قطاعات Damodaran: """ + "، ".join(INDUSTRIES)

RISK_PROMPT = """أنت محلل مخاطر. حدد أهم 5 إلى 6 مخاطر للمشروع من واقع المقتطفات ومؤشرات النموذج.
أجب بـ JSON فقط: {"risks": [{"risk": "...", "category": "سوقية|تشغيلية|مالية|تنظيمية|أخرى",
"likelihood": "منخفض|متوسط|مرتفع", "impact": "منخفض|متوسط|مرتفع", "mitigation": "...", "refs": [1, 3]}]}
refs أرقام المقتطفات الداعمة إن وجدت."""

AUDITOR_PROMPT = """أنت مدقق جودة مستقل. راجع أقسام ملف بيانات المشروع بعين ناقدة.
ابحث عن: أرقام بلا إحالة أو بإحالة لا تدعمها، تناقض بين الأقسام، تناقض مع مؤشرات النموذج المالي،
ادعاءات مبالغ فيها، استنتاجات غير موسومة بـ«استنتاج:» تُعرض كأنها حقائق،
أرقام تقديرية ملأت فراغاً كان يجب أن يُكتب عنه «تعذّر التحقق»، أي وصف للملف بأنه دراسة جدوى أو أي توصية استثمارية، وأسئلة جوهرية لم يُجب عنها.
أجب بـ JSON فقط: {"issues": [{"section": "market|technical|legal|hr|value_chain|financial", "severity": "high|medium|low",
"issue": "وصف محدد", "fix": "التصحيح المطلوب"}]}. إن لم توجد ملاحظات جوهرية أعد قائمة فارغة."""

EXEC_PROMPT = """أنت محلل بيانات تكتب ملخص ملف بيانات مشروع مبدئية: الأهم أولاً.
قراءة المؤشرات محسوبة مسبقاً وتُعطى لك؛ لا تغيّرها، بل اعرض ما تقوله البيانات في 3 إلى 5 نقاط مدعومة بالأرقام والإحالات،
ثم أهم ما تكشفه الحساسية العكسية (أي افتراض يكفي تغيّر صغير فيه لتغيير النتيجة)، ثم أهم بيانين أو ثلاثة تحتاج تحققاً. 180 إلى 280 كلمة.
ابدأ بما يهم المستثمر: كم يحتاج المشروع من تمويل، وهل يربح خلال 5 سنوات، ومتى يسترد، وعلى أي رقم موثق يستند ذلك.
لا تصف الملف بأنه دراسة جدوى، ولا تقدّم توصية بالاستثمار أو عدمه."""


MISSING_PROMPT = """أنت محلل يحدد حدود ملف بيانات المشروع: ما المعلومات غير المتاحة التي لو عُرفت قد تغيّر النتيجة؟
اعتمد على: الفرضيات منخفضة ومتوسطة الثقة، والحساسية العكسية (أي افتراض يكفي تغيّر صغير فيه لتغيير صافي القيمة الحالية)،
والمواضع التي كتب فيها الفريق «تعذّر التحقق»، والأسئلة الجوهرية التي لم تُجب.
اختر من 3 إلى 6 معلومات، الأهم أولاً (الأكثر قدرة على تغيير النتيجة). لا تكرر المعلومة نفسها بصيغتين، ولا تضع أرقاماً تقديرية.
أجب بـ JSON فقط: {"items": [{"item": "المعلومة الناقصة بدقة", "impact": "مرتفع|متوسط|منخفض",
"why": "كيف قد تغيّر النتيجة، مع ذكر الافتراض المتأثر ونتيجة الحساسية العكسية إن انطبقت",
"how": "كيف ومن أين يمكن الحصول عليها"}]}"""

TEASER_PROMPT = """أنت محلل في بيت خبرة يكتب «التقرير المبدئي» للمشروع: ورقتان تعرّفان المستثمر بالمشروع وتلفتان انتباهه
إلى حجم الفرصة وحجم السوق، بالأرقام لا بالصفات. الأهم أولاً، وجمل قصيرة.
أجب بـ JSON فقط:
{
  "headline": "جملة واحدة لا تتجاوز 22 كلمة تلخص الفرصة، وفيها رقم موثق من المقتطفات مع إحالته [n] إن وجد",
  "intro": "جملتان إلى ثلاث: ما المشروع، ولمن يبيع، ومن أين يأتي دخله",
  "market": [{"label": "ما يقيسه الرقم بدقة (مثل: واردات عُمان من زيت السمسم)", "value": "الرقم بوحدته كما ورد في المقتطف (مثل: 12.4 مليون دولار)",
              "year": "سنة البيان إن وردت، وإلا نص فارغ", "ref": 3}],
  "opportunity": ["من 3 إلى 4 نقاط: لماذا هذه فرصة الآن (فجوة عرض، واردات يمكن استبدالها، نمو طلب، ميزة تكلفة أو موقع)"],
  "advantages": ["من 2 إلى 3 مزايا أو عوامل نجاح يملكها المشروع من واقع المقتطفات"]
}
قواعد خاصة بهذا التقرير:
- market: حتى 4 أرقام لحجم السوق والطلب (حجم السوق، الاستهلاك، الواردات، الإنتاج، النمو)، الأقرب لبلد المشروع والأحدث أولاً.
  كل رقم يجب أن يرد حرفياً في المقتطف المحال إليه بـ ref. إن لم تجد رقماً موثقاً فأعد قائمة فارغة، ولا تقدّر.
- كل نقطة في opportunity وadvantages تنتهي بإحالة [n]، أو تبدأ بـ«استنتاج:» إن كانت تفسيراً.
- أرقام المشروع المالية (الاستثمار، الإيراد، العائد) لا تكتبها هنا؛ تُعرض من النموذج المالي مباشرة.
""" 


def _json(raw: str) -> Dict[str, Any]:
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    return json.loads(m.group(0) if m else raw)


def _fmt_money(v: Optional[float]) -> str:
    return "غير متاح" if v is None else f"{v:,.0f} دولار"


def _fmt_pct(v: Optional[float]) -> str:
    return "غير متاح" if v is None else f"{v:.1%}"


def metrics_block(metrics: Dict[str, Any], scenarios: Dict[str, Dict[str, Any]],
                  tornado: List[Dict[str, Any]], undocumented: int, total: int, wacc: Optional[float],
                  reverse: Optional[List[Dict[str, Any]]] = None) -> str:
    """نص ثابت بمؤشرات النموذج يُعطى لكل الوكلاء كمصدر وحيد للأرقام المالية."""
    pb = metrics.get("payback")
    lines = [
        f"- النفقات الرأسمالية: {_fmt_money(metrics.get('capex'))}؛ رأس المال العامل الأولي (يُموَّل قبل البيع): "
        f"{_fmt_money(metrics.get('initial_wc'))}؛ إجمالي الاحتياج التمويلي: {_fmt_money(metrics.get('total_investment'))}",
        f"- إيراد السنة 1: {_fmt_money(metrics.get('revenue_y1'))}؛ إيراد السنة 5: {_fmt_money(metrics.get('revenue_y5'))}",
        f"- EBITDA السنة 5: {_fmt_money(metrics.get('ebitda_y5'))}؛ هامش EBITDA في السنة 3: {_fmt_pct(metrics.get('ebitda_margin_y3'))}",
        f"- NPV شاملاً القيمة النهائية: {_fmt_money(metrics.get('npv_tv'))}؛ بدونها: {_fmt_money(metrics.get('npv_explicit'))}",
        f"- IRR المشروع: {_fmt_pct(metrics.get('irr_tv'))}؛ IRR حملة الأسهم: {_fmt_pct(metrics.get('irr_equity'))}؛ معدل الخصم: {_fmt_pct(wacc)}",
        f"- حصة القيمة النهائية من NPV: {_fmt_pct(metrics.get('tv_share'))}"
        + ("؛ تنبيه: NPV خلال 5 سنوات سالب، فالنتيجة الموجبة كلها من القيمة النهائية" if metrics.get("tv_dependent") else ""),
        f"- فترة الاسترداد: {payback_text(metrics)}",
        f"- أدنى DSCR: {'غير متاح' if metrics.get('min_dscr') is None else f'{metrics['min_dscr']:.2f}x'}",
        f"- استغلال التعادل: {_fmt_pct(metrics.get('break_even_util'))}",
        f"- الفرضيات الموثقة بمصدر: {total - undocumented} من {total}",
    ]
    mix = metrics.get("product_mix") or []
    if mix:
        lines.append("- مزيج المنتجات (السعر والتكلفة في النموذج مرجحان بالحصص):")
        for m in mix:
            ref = f" [{m['ref']}]" if m.get("ref") else " (تقدير)"
            lines.append(f"  {m['product']}: حصة {m['share']:.0%}، سعر {m['price']:,.0f}، تكلفة {m['var_cost']:,.0f}{ref}")
    bd = metrics.get("capex_breakdown") or {}
    if bd.get("items"):
        lines.append(f"- تفصيل رأس المال من أسعار السوق (الحجم: {bd.get('scale', '')}):")
        for it in bd["items"]:
            ref = f" [{it['ref']}]" if it.get("ref") else (" (تقدير)" if it.get("kind") == "item" else "")
            lines.append(f"  {it['name']}: {it['total']:,.0f} دولار{ref}")
        if bd.get("rent_monthly"):
            lines.append(f"  الإيجار الشهري للمقر: {bd['rent_monthly']:,.0f} دولار (ضمن المصروفات الثابتة)")
    for name in ("Downside", "Upside"):
        sc = scenarios.get(name) or {}
        if sc:
            lines.append(f"- سيناريو {name}: NPV {_fmt_money(sc.get('npv_tv'))}، IRR {_fmt_pct(sc.get('irr_tv'))}")
    annual = metrics.get("annual") or []
    if annual:
        u = metrics.get("units") or {}
        lines.append(f"- الجدول السنوي لسيناريو الأساس (الكمية بوحدة {u.get('volume', '')}، والسعر {u.get('price', '')}):")
        for r in annual:
            lines.append(
                f"  السنة {r['year']}: استغلال {r['util']:.0%}، كمية {r['volume']:,.0f}، سعر {r['price']:,.2f}، "
                f"إيراد {r['revenue']:,.0f}، تكلفة متغيرة {r['var_cost']:,.0f}، ثابتة {r['fixed']:,.0f}، "
                f"EBITDA {r['ebitda']:,.0f}، تدفق حر {r['fcf']:,.0f}"
            )
        lines.append("  استخدم هذه الكميات والأسعار كما هي ولا تستنتج غيرها من الإيراد.")
    if tornado:
        top = "، ".join(t["label"] for t in tornado[:3])
        lines.append(f"- أكثر المتغيرات تأثيراً على NPV (Tornado ±10%): {top}")
    if reverse:
        lines.append("- الحساسية العكسية (التغير اللازم في الافتراض مع ثبات البقية):")
        for r in reverse:
            parts = [describe_reverse(r, "npv_zero")] if r.get("npv_negative") else \
                [describe_reverse(r, "npv_drop"), describe_reverse(r, "irr_drop"), describe_reverse(r, "npv_zero")]
            lines.append("  " + "؛ ".join(parts) + ".")
    return "\n".join(lines)


def recommend(metrics: Dict[str, Any], wacc: Optional[float], undocumented: int, total: int) -> Dict[str, str]:
    """قراءة المؤشرات بقواعد ثابتة قابلة للتدقيق، لا بحكم النموذج اللغوي."""
    npv = metrics.get("npv_tv") or 0.0
    irr = metrics.get("irr_tv")
    dscr = metrics.get("min_dscr")
    coverage = (total - undocumented) / total if total else 0.0
    reasons: List[str] = []
    if npv <= 0 or (irr is not None and wacc is not None and irr < wacc):
        verdict, code = "سلبية بالفرضيات الحالية", "NO_GO"
        reasons.append("صافي القيمة الحالية غير موجب أو العائد الداخلي دون معدل الخصم.")
    else:
        verdict, code = "إيجابية مبدئياً", "GO"
        if dscr is not None and dscr < 1.2:
            verdict, code = "متباينة وتحتاج تحققاً", "CONDITIONAL"
            reasons.append("التدفق النقدي لا يغطي خدمة الدين في سنة واحدة على الأقل (تغطية سالبة)." if dscr < 0 else
                           f"أدنى تغطية لخدمة الدين {dscr:.2f}x أقل من 1.2x المعتادة لدى البنوك.")
        if metrics.get("tv_dependent"):
            verdict, code = "متباينة وتحتاج تحققاً", "CONDITIONAL"
            reasons.append("صافي القيمة الحالية خلال 5 سنوات سالب؛ النتيجة الموجبة كلها من افتراض استمرار المشروع بعدها.")
        if coverage < 0.5:
            verdict, code = "متباينة وتحتاج تحققاً", "CONDITIONAL"
            reasons.append(f"نسبة الفرضيات الموثقة بمصدر {coverage:.0%} فقط؛ يلزم تحقق ميداني من البيانات.")
    return {"verdict": verdict, "code": code, "conditions": " ".join(reasons)}


_CITE = re.compile(r"\[(\d{1,3})\]")


def check_citations(text: str, n_sources: int) -> Dict[str, Any]:
    """فحص آلي: الإحالات الصالحة، وإزالة الإحالات لمصادر غير موجودة."""
    refs = [int(x) for x in _CITE.findall(text)]
    bad = sorted({r for r in refs if not 1 <= r <= n_sources})
    cleaned = _CITE.sub(lambda m: m.group(0) if 1 <= int(m.group(1)) <= n_sources else "", text)
    return {"text": cleaned, "valid": len(refs) - sum(1 for r in refs if r in bad), "invalid": bad}


@dataclass
class StudyDraft:
    plan: Dict[str, Any]
    sections: Dict[str, str]
    risks: List[Dict[str, Any]]
    executive: str
    recommendation: Dict[str, str]
    qa_notes: List[str] = field(default_factory=list)
    missing_info: List[Dict[str, Any]] = field(default_factory=list)   # المعلومات الناقصة التي قد تغيّر النتيجة
    failure: List[Dict[str, Any]] = field(default_factory=list)        # شروط فشل المشروع (finance_core.failure_conditions)
    teaser: Dict[str, Any] = field(default_factory=dict)                 # محتوى التقرير المبدئي للمستثمر


_UNVERIFIED = re.compile(r"تعذ[ّ]?ر التحقق")
_CONCLUSION = re.compile(r"استنتاج\s*:")


def unverified_sentences(sections: Dict[str, str], limit: int = 20) -> List[str]:
    """الجمل التي كتب فيها الفريق «تعذّر التحقق»، لتغذية قسم المعلومات الناقصة."""
    out: List[str] = []
    for k, text in sections.items():
        for sent in re.split(r"(?<=[.!؟\n])\s+", text or ""):
            if _UNVERIFIED.search(sent):
                out.append(f"({SECTIONS.get(k, {}).get('title', k)}) {sent.strip().lstrip('-•* ')[:300]}")
    return out[:limit]


def fallback_missing(assumptions: List[Dict[str, Any]], reverse: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """قائمة احتياطية بلا نموذج لغوي: الافتراضات الأعلى أثراً التي لم تُوثق بمصدر رسمي."""
    key_map = {"volume": ("capacity", "util_y1"), "fixed": ("fixed_opex",)}
    by_key = {a.get("key"): a for a in assumptions or []}
    items: List[Dict[str, Any]] = []
    for r in reverse or []:
        for k in key_map.get(r["key"], (r["key"],)):
            a = by_key.get(k)
            if a and a.get("confidence") in ("Low", "Medium"):
                items.append({"item": f"قيمة موثقة لـ«{a.get('label', k)}»", "impact": "مرتفع",
                              "why": describe_reverse(r, "npv_zero") + "، والقيمة الحالية ثقتها "
                                     + {"Low": "منخفضة", "Medium": "متوسطة"}[a["confidence"]] + ".",
                              "how": "عروض أسعار أو بيانات رسمية أو ملف من العميل."})
    for a in assumptions or []:
        if a.get("confidence") == "Low" and not any(a.get("label", "") in i["item"] for i in items):
            items.append({"item": f"قيمة موثقة لـ«{a.get('label', '')}»", "impact": "متوسط",
                          "why": "الافتراض الحالي تقدير بلا مصدر.", "how": "مصدر رسمي أو بيانات من العميل."})
    return items[:8]


_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def _digits(s: str) -> str:
    return re.sub(r"[^0-9.]", "", str(s).replace(",", ""))


def validate_market_figures(items: Any, findings: List[Dict[str, Any]], limit: int = 4) -> List[Dict[str, Any]]:
    """أرقام حجم السوق في التقرير المبدئي: لا يبقى إلا رقم له إحالة صالحة ويرد رقمه في نص مصدره."""
    out: List[Dict[str, Any]] = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        try:
            ref = int(it.get("ref"))
        except (TypeError, ValueError):
            continue
        value, lab = str(it.get("value") or "").strip(), str(it.get("label") or "").strip()
        nums = [_digits(n) for n in _NUM.findall(value.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))]
        if not (1 <= ref <= len(findings)) or not lab or not nums:
            continue
        src = findings[ref - 1]
        text = _digits_text(f"{src.get('title', '')} {src.get('content', '')}")
        main = max(nums, key=len).rstrip(".")
        if main and main in text:
            out.append({"label": lab[:120], "value": value[:40], "year": str(it.get("year") or "").strip()[:12],
                        "ref": ref})
        if len(out) >= limit:
            break
    return out


def _digits_text(s: str) -> str:
    """نص المصدر بأرقام لاتينية وبلا فواصل الآلاف، للبحث عن رقم بعينه."""
    return str(s).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")).replace(",", "").replace("٬", "")


def _cited_points(items: Any, n_sources: int, limit: int) -> List[str]:
    out = []
    for p in items if isinstance(items, list) else []:
        if isinstance(p, str) and p.strip():
            t = check_citations(p.strip(), n_sources)["text"].strip()
            if t and (_CITE.search(t) or _CONCLUSION.search(t)):
                out.append(t)
        if len(out) >= limit:
            break
    return out


class StudyTeam:
    def __init__(self, gateway: Optional[LLMGateway] = None, max_workers: int = 4):
        self.gateway = gateway or LLMGateway()
        self.max_workers = max_workers

    # ------------------------------------------------------------------
    def _ask_json(self, system: str, prompt: str, tracker, tier: str = "heavy") -> Dict[str, Any]:
        return ask_json(self.gateway, prompt=prompt, system_prompt=system, tracker=tracker, tier=tier)

    def _ask(self, system: str, prompt: str, tracker, max_tokens: Optional[int] = None,
             shared_context: Optional[str] = None) -> str:
        # بلا سقف صغير: التفكير الداخلي لـ Claude يُحتسب ضمن max_tokens (الافتراضي في البوابة 32000)
        kw = {"shared_context": shared_context} if shared_context else {}
        return self.gateway.generate_with_failover(prompt=prompt, system_prompt=system,
                                                   tracker=tracker, max_tokens=max_tokens, **kw)

    @staticmethod
    def snippets(findings: List[Dict[str, Any]], limit_chars: int = 900) -> str:
        return "\n\n".join(
            f"[{i}] {'(رسمي) ' if f.get('official') else ('(ملف من العميل) ' if f.get('client') else '')}"
            f"{stale_tag(f.get('data_year')) + ' ' if f.get('stale') else ''}{f.get('title', '')} — {f.get('url', '')}\n"
            f"{(f.get('content') or '')[:limit_chars]}"
            for i, f in enumerate(findings, 1)
        ) or "لا توجد مقتطفات."

    def plan(self, project: str, location: str, capital: str, tracker=None) -> Dict[str, Any]:
        try:
            return self._ask_json(PLANNER_PROMPT, f"المشروع: {project}\nالموقع: {location}\nرأس المال: {capital}",
                                   tracker, tier="light")
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر التخطيط: %s", exc)
            return {"sector": "", "key_questions": {}, "search_queries": []}

    @staticmethod
    def _writer_context(ctx: Dict[str, Any]) -> str:
        """السياق المشترك بين كل كتّاب الأقسام، بنص ثابت حرفياً حتى يُخزَّن مؤقتاً مرة ويُقرأ بقية المرات."""
        return (
            f"المشروع: {ctx['project']} | الموقع: {ctx['location']} | القطاع: {ctx['plan'].get('sector', '')}\n"
            + (f"\n{ctx['sources_note']}\nإن غابت بيانات أحد هذه المصادر عن المقتطفات فاذكر المصدر الذي يُرجع إليه للتحقق.\n"
               if ctx.get("sources_note") else "")
            + f"\nمؤشرات النموذج المالي:\n{ctx['metrics_block']}\n\nمقتطفات البحث:\n{ctx['snippets']}"
        )

    def _write_section(self, key: str, ctx: Dict[str, Any], tracker, feedback: str = "") -> str:
        sec = SECTIONS[key]
        questions = "\n".join(f"- {q}" for q in (ctx["plan"].get("key_questions", {}).get(key) or []))
        prompt = (
            f"دورك: خبير {sec['title']}.\n"
            f"اكتب قسم «{sec['title']}» ({sec.get('words', '250 إلى 400')} كلمة، لا تتجاوزها). يغطي: {sec['brief']}\n"
            + (f"المواد الخام المرشحة من المخطط (تحتاج دليلاً من المقتطفات): {', '.join(map(str, ctx['plan'].get('raw_materials') or []))}\n"
               if key == "value_chain" and ctx["plan"].get("raw_materials") else "")
            + (f"أسئلة المخطط لهذا القسم:\n{questions}\n" if questions else "")
            + (f"\nملاحظات المدقق الواجب تصحيحها:\n{feedback}\n" if feedback else "")
        )
        text = self._ask(WRITER_SYSTEM, prompt, tracker, shared_context=self._writer_context(ctx))
        return check_citations(text, ctx["n_sources"])["text"]

    def _risks(self, ctx: Dict[str, Any], tracker) -> List[Dict[str, Any]]:
        try:
            data = self._ask_json(RISK_PROMPT, f"المشروع: {ctx['project']} | {ctx['location']}\n\n"
                                                f"مؤشرات النموذج:\n{ctx['metrics_block']}\n\nالمقتطفات:\n{ctx['snippets']}",
                                   tracker, tier="light")
            risks = [r for r in data.get("risks", []) if isinstance(r, dict) and r.get("risk")]
            for r in risks:
                r["refs"] = [x for x in (r.get("refs") or []) if isinstance(x, int) and 1 <= x <= ctx["n_sources"]]
            return risks[:6]
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر تحليل المخاطر: %s", exc)
            return []

    def _missing(self, ctx: Dict[str, Any], sections: Dict[str, str], tracker) -> List[Dict[str, Any]]:
        weak = [a for a in ctx.get("assumptions") or [] if a.get("confidence") in ("Low", "Medium")]
        weak_txt = "\n".join(f"- {a.get('label')}: {a.get('base')} {a.get('unit', '')} (ثقة {a.get('confidence')}، "
                             f"المصدر: {a.get('source') or 'بلا مصدر'})" for a in weak) or "لا يوجد."
        unv = "\n".join(f"- {s}" for s in unverified_sentences(sections)) or "لا يوجد."
        questions = "\n".join(f"- {q}" for qs in (ctx["plan"].get("key_questions") or {}).values()
                              for q in (qs or [])) or "لا يوجد."
        try:
            data = self._ask_json(MISSING_PROMPT,
                                   f"المشروع: {ctx['project']} | {ctx['location']}\n\n"
                                   f"مؤشرات النموذج والحساسية العكسية:\n{ctx['metrics_block']}\n\n"
                                   f"الفرضيات منخفضة ومتوسطة الثقة:\n{weak_txt}\n\n"
                                   f"مواضع «تعذّر التحقق» في الأقسام:\n{unv}\n\n"
                                   f"أسئلة المخطط الجوهرية:\n{questions}", tracker, tier="light")
            items = [i for i in data.get("items", []) if isinstance(i, dict) and i.get("item")]
            if items:
                return items[:6]
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر حصر المعلومات الناقصة: %s", exc)
        return fallback_missing(ctx.get("assumptions") or [], ctx.get("reverse") or [])

    def _audit(self, ctx: Dict[str, Any], sections: Dict[str, str], tracker) -> List[Dict[str, Any]]:
        body = "\n\n".join(f"=== {k}: {SECTIONS[k]['title']} ===\n{v}" for k, v in sections.items())
        try:
            data = self._ask_json(AUDITOR_PROMPT, f"مؤشرات النموذج:\n{ctx['metrics_block']}\n\n"
                                                   f"المقتطفات:\n{ctx['snippets']}\n\nالأقسام:\n{body}",
                                   tracker)
            return [i for i in data.get("issues", []) if isinstance(i, dict) and i.get("section") in sections]
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر التدقيق: %s", exc)
            return []

    def _teaser(self, ctx: Dict[str, Any], sections: Dict[str, str], findings: List[Dict[str, Any]],
                tracker) -> Dict[str, Any]:
        """محتوى التقرير المبدئي: عنوان جاذب، وتعريف، وأرقام حجم السوق الموثقة، ونقاط الفرصة."""
        body = "\n\n".join(f"=== {SECTIONS[k]['title']} ===\n{v[:2500]}" for k, v in sections.items()
                           if k in ("market", "technical", "value_chain"))
        try:
            data = self._ask_json(f"{TEASER_PROMPT}\n{COMMON_RULES}",
                                   f"المشروع: {ctx['project']} | {ctx['location']} | القطاع: {ctx['plan'].get('sector', '')}\n"
                                   f"نموذج العمل: {ctx['plan'].get('business_model', '')}\n\n"
                                   f"مؤشرات النموذج:\n{ctx['metrics_block']}\n\nالأقسام:\n{body}\n\n"
                                   f"المقتطفات:\n{ctx['snippets']}", tracker, tier="light")
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر إعداد التقرير المبدئي: %s", exc)
            return {}
        n = ctx["n_sources"]
        headline = check_citations(str(data.get("headline") or "").strip(), n)["text"].strip()
        return {
            "headline": headline[:220],
            "intro": check_citations(str(data.get("intro") or "").strip(), n)["text"].strip()[:600],
            "market": validate_market_figures(data.get("market"), findings),
            "opportunity": _cited_points(data.get("opportunity"), n, 4),
            "advantages": _cited_points(data.get("advantages"), n, 3),
        }

    # ------------------------------------------------------------------
    def run(
        self,
        project: str,
        location: str,
        capital: str,
        findings: List[Dict[str, Any]],
        fin_metrics: Dict[str, Any],
        scenarios: Dict[str, Dict[str, Any]],
        tornado: List[Dict[str, Any]],
        undocumented: int,
        total_assumptions: int,
        wacc: Optional[float],
        tracker=None,
        plan: Optional[Dict[str, Any]] = None,
        progress: Optional[Callable[[str], None]] = None,
        reverse: Optional[List[Dict[str, Any]]] = None,
        assumptions: Optional[List[Dict[str, Any]]] = None,
        failure: Optional[List[Dict[str, Any]]] = None,
    ) -> StudyDraft:
        say = progress or (lambda _m: None)
        plan = plan or self.plan(project, location, capital, tracker)
        ctx = {
            "project": project, "location": location, "plan": plan,
            "snippets": self.snippets(findings), "n_sources": len(findings),
            "metrics_block": metrics_block(fin_metrics, scenarios, tornado, undocumented, total_assumptions, wacc,
                                           reverse),
            "reverse": reverse or [], "assumptions": assumptions or [],
        }
        sector_keys = classify(project, plan)
        plan.setdefault("sector_keys_resolved", sector_keys)
        ctx["sources_note"] = sources_note(sector_keys)
        active = [k for k in SECTIONS if k not in OPTIONAL_SECTIONS or source_plan(sector_keys)["value_chain"]]

        say("✍️ فريق الوكلاء المتخصصين يكتب أقسام الدراسة...")
        sections: Dict[str, str] = {}
        prewarm = getattr(self.gateway, "prewarm", None)
        if prewarm:   # يكتب السياق المشترك مرة قبل الكتّاب المتوازين فيقرؤونه بـ 5% من السعر
            prewarm(WRITER_SYSTEM, self._writer_context(ctx), tracker=tracker)
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futures = {k: pool.submit(self._write_section, k, ctx, tracker) for k in active}
            risk_future = pool.submit(self._risks, ctx, tracker)
            for k, fut in futures.items():
                try:
                    sections[k] = fut.result()
                except Exception as exc:  # noqa: BLE001
                    logger.error("فشل قسم %s: %s", k, exc)
                    sections[k] = "تعذّر إعداد هذا القسم آلياً في هذه المحاولة؛ يتطلب إعداداً يدوياً."
            risks = risk_future.result()

        say("🔍 وكيل التدقيق يراجع الاتساق والمصادر...")
        qa_notes: List[str] = []
        issues = self._audit(ctx, sections, tracker)
        to_fix: Dict[str, List[str]] = {}
        for i in issues:
            qa_notes.append(f"[{i.get('severity', 'medium')}] {SECTIONS[i['section']]['title']}: {i.get('issue', '')}")
            if i.get("severity") in ("high", "medium"):
                to_fix.setdefault(i["section"], []).append(f"- {i.get('issue', '')} ← {i.get('fix', '')}")
        if to_fix:
            say(f"🛠 تصحيح {len(to_fix)} قسم بناءً على ملاحظات التدقيق...")
            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                fixes = {k: pool.submit(self._write_section, k, ctx, tracker, "\n".join(v)) for k, v in to_fix.items()}
                for k, fut in fixes.items():
                    try:
                        sections[k] = fut.result()
                        qa_notes.append(f"صُحِّح قسم «{SECTIONS[k]['title']}» بعد التدقيق.")
                    except Exception as exc:  # noqa: BLE001
                        logger.error("فشل تصحيح %s: %s", k, exc)
        for k, v in sections.items():
            n_cites = len(_CITE.findall(v))
            if k != "financial" and n_cites == 0 and findings:
                qa_notes.append(f"تنبيه: قسم «{SECTIONS[k]['title']}» بلا أي إحالة لمصدر؛ يُقرأ كتحليل غير موثق.")
        n_concl = sum(len(_CONCLUSION.findall(v)) for v in sections.values())
        n_unv = sum(len(_UNVERIFIED.findall(v)) for v in sections.values())
        qa_notes.append(f"وُسم {n_concl} استنتاجاً بكلمة «استنتاج» تمييزاً لها عن الحقائق الموثقة، "
                        f"وكُتب «تعذّر التحقق» في {n_unv} موضعاً بدل ملء الفراغ برقم تقديري.")

        say("🧩 حصر المعلومات الناقصة التي قد تغيّر النتيجة...")
        with ThreadPoolExecutor(max_workers=2) as pool:
            teaser_future = pool.submit(self._teaser, ctx, sections, findings, tracker)
            missing = self._missing(ctx, sections, tracker)
            teaser = teaser_future.result()

        rec = recommend(fin_metrics, wacc, undocumented, total_assumptions)
        say("🧾 كتابة الملخص التنفيذي...")
        try:
            executive = self._ask(
                f"{EXEC_PROMPT}\n{COMMON_RULES}",
                f"المشروع: {project} | {location}\nقراءة المؤشرات: {rec['verdict']}. {rec['conditions']}\n\n"
                f"مؤشرات النموذج:\n{ctx['metrics_block']}\n\n"
                + (("شروط فشل المشروع المحسوبة من النموذج (اذكر أقربها في الملخص بأرقامه كما هي):\n"
                    + "\n".join(f"- {c['text']}" for c in (failure or [])[:5]) + "\n\n") if failure else "")
                + "\n\n".join(f"=== {SECTIONS[k]['title']} ===\n{v[:2500]}" for k, v in sections.items()),
                tracker,
            )
            executive = check_citations(executive, ctx["n_sources"])["text"]
        except Exception as exc:  # noqa: BLE001
            logger.error("فشل الملخص التنفيذي: %s", exc)
            executive = f"قراءة المؤشرات: {rec['verdict']}. {rec['conditions']}"

        return StudyDraft(plan=plan, sections=sections, risks=risks, executive=executive,
                          recommendation=rec, qa_notes=qa_notes, missing_info=missing, failure=failure or [],
                          teaser=teaser)
