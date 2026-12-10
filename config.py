"""
config.py — الإعدادات المركزية وقراءة متغيرات البيئة لمنظومة Castlix.

مبدأ الأمان:
  - الصلاحية تفشل مغلقة (Fail-Closed).
  - إذا لم يتم ضبط ALLOWED_USER_IDS أو ADMIN_CHAT_ID يُقفل البوت تلقائياً.
"""
import os
from typing import FrozenSet, List


def _int_list(raw: str) -> List[int]:
    """تحويل السلسلة النصية المفصولة بفواصل أو فواصل منقوطة إلى قائمة أرقام صحيحة."""
    out = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.append(int(part))
    return out


def _float(name: str, default: float) -> float:
    """قراءة قيمة رقمية عشرية مع قيمة احتياطية آمنة."""
    try:
        return float(os.getenv(name, default))
    except (ValueError, TypeError):
        return default


# ==========================================
# 1. تليجرام وإدارة الصلاحيات
# ==========================================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

_admin = _int_list(os.getenv("ADMIN_CHAT_ID", ""))
ADMIN_CHAT_ID = _admin[0] if _admin else None

# القائمة البيضاء للمستخدمين المصرح لهم (المشرف + المعرفات المحددة)
ALLOWED_USER_IDS: FrozenSet[int] = frozenset(_int_list(os.getenv("ALLOWED_USER_IDS", "")) + _admin)

# ==========================================
# 2. مفاتيح النماذج والخدمات الخارجية
# ==========================================
# النماذج اللغوية
XAI_API_KEY = os.getenv("XAI_API_KEY")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
TOGETHER_API_KEY = os.getenv("TOGETHER_API_KEY")

# البحث والشرائح والمستندات
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")
EXA_API_KEY = os.getenv("EXA_API_KEY")
# SerpApi: نتائج خرائط Google للمنافسين المحليين (الباقة المجانية 250 بحثاً شهرياً)
SERPAPI_API_KEY = os.getenv("SERPAPI_API_KEY")
LLAMA_CLOUD_API_KEY = os.getenv("LLAMA_CLOUD_API_KEY")
PERPLEXITY_API_KEY = os.getenv("PERPLEXITY_API_KEY")
# بحث وسائل التواصل: Grok (xAI) يبحث في منشورات X والويب بمصادر مرقمة؛ SerpApi يبحث في المنصات الأخرى عبر Google
XAI_SEARCH_MODEL = os.getenv("XAI_SEARCH_MODEL", "grok-4.7")
SOCIAL_SEARCH = os.getenv("SOCIAL_SEARCH", "1") == "1"
SOCIAL_SITES = [d.strip() for d in os.getenv(
    "SOCIAL_SITES", "instagram.com,tiktok.com,facebook.com,linkedin.com,youtube.com,reddit.com").split(",") if d.strip()]

# ==========================================
# 3. إعدادات البحث وسلوك الوكلاء
# ==========================================
MARKET_SEARCH_DEPTH = os.getenv("MARKET_SEARCH_DEPTH", "basic")  # basic | advanced
MARKET_BILINGUAL = os.getenv("MARKET_BILINGUAL", "1") == "1"
MARKET_INCLUDE_DOMAINS = [
    d.strip() for d in os.getenv("MARKET_INCLUDE_DOMAINS", "").split(",") if d.strip()
]

# ==========================================
# 3-ب. صرامة التوثيق: لا رقم بلا مصدر
# ==========================================
# STRICT_SOURCING=1 (الافتراضي): الرقم الذي لا مصدر له يُكتب «غير متوفر» ولا يُقدَّر، ويُحسب بدلاً منه حد الجدوى
STRICT_SOURCING = os.getenv("STRICT_SOURCING", "1") == "1"
# فرق مقبول بين مصدرين مستقلين للرقم نفسه حتى يُعدّ متحققاً منه
CROSS_CHECK_TOLERANCE = _float("CROSS_CHECK_TOLERANCE", 0.15)
# أقصى عمر (بالسنوات) لمصدر سعر أو تكلفة؛ الأقدم منه يُرفض لأرقام الأسعار
PRICE_MAX_AGE_YEARS = int(_float("PRICE_MAX_AGE_YEARS", 2))
# جولة بحث إضافية للأرقام الناقصة بعد الاستخراج الأول (قراءة الصفحات كاملة وبحث وسائل التواصل)
GAP_SEARCH = os.getenv("GAP_SEARCH", "1") == "1"
# أسعار معدات من Google Shopping عبر SerpApi: أقصى عدد بنود يُبحث لها في كل مشروع
SERPAPI_SHOPPING_MAX = int(_float("SERPAPI_SHOPPING_MAX", 4))

# ==========================================
# 4. التخزين المؤقت وحجم الملفات
# ==========================================
MAX_UPLOAD_MB = _float("MAX_UPLOAD_MB", 15.0)
PERSISTENCE_PATH = os.getenv("PERSISTENCE_PATH", "data/castlix_state.pkl")
COST_LOG_PATH = os.getenv("COST_LOG_PATH", "data/costs.jsonl")

# ==========================================
# 5. جدول تسعير استهلاك الخدمات (USD)
# ==========================================
PRICES = {
    "tavily_usd_per_credit": _float("TAVILY_USD_PER_CREDIT", 0.008),
    "perplexity_usd_per_call": _float("PERPLEXITY_USD_PER_CALL", 0.005),
    "exa_usd_per_call": _float("EXA_USD_PER_CALL", 0.007),
    "serpapi_usd_per_call": _float("SERPAPI_USD_PER_CALL", 0.0),
    "xai_usd_per_post": _float("XAI_USD_PER_POST", 0.005),
    "llama_usd_per_page": _float("LLAMA_USD_PER_PAGE", 0.003),
    "llm_usd_per_mtok_in": _float("LLM_USD_PER_MTOK_IN", 4.0),
    "llm_usd_per_mtok_out": _float("LLM_USD_PER_MTOK_OUT", 20.0),
}
USD_TO_OMR = _float("USD_TO_OMR", 0.3845)

# أسعار نماذج Claude لكل مليون توكن (دولار): إدخال، إخراج، قراءة من الذاكرة المؤقتة.
# كتابة الذاكرة المؤقتة (5 دقائق) = 1.25 × سعر الإدخال. أي نموذج غير مدرج يُحسب بـ LLM_USD_PER_MTOK_IN/OUT.
LLM_MODEL_PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "gemini-4-neon": (3.0, 15.0, 0.15),
    "deepseek-v4-pro": (1.32, 3.96, 0.044),   # سعر الذروة؛ خارجها النصف
}


def missing_features() -> List[str]:
    """حصر الميزات الخارجية المعطلة بسبب غياب المفاتيح الخاصة بها."""
    out = []
    if not TAVILY_API_KEY:
        out.append("أبحاث السوق (TAVILY_API_KEY)")
    if not LLAMA_CLOUD_API_KEY:
        out.append("قراءة المستندات (LLAMA_CLOUD_API_KEY)")
    if not EXA_API_KEY:
        out.append("بحث Exa الإضافي (EXA_API_KEY)")
    if not SERPAPI_API_KEY:
        out.append("المنافسون المحليون من خرائط Google (SERPAPI_API_KEY)")
    if not XAI_API_KEY:
        out.append("بحث منشورات X عبر Grok (XAI_API_KEY)")
    if os.getenv("FAOSTAT_BULK", "1") == "0" and not (os.getenv("FAOSTAT_TOKEN") or os.getenv("FAOSTAT_USERNAME")):
        out.append("بيانات المحاصيل FAOSTAT (معطلة بـ FAOSTAT_BULK=0)")
    return out
