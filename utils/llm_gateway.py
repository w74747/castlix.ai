"""
llm_gateway.py — بوابة النماذج اللغوية الموحدة مع خاصية التبديل التلقائي (Auto-Failover).

* Claude (عبر Anthropic SDK) هو المزود الأول افتراضياً لأنه الأدق في الصياغة التحليلية،
  ثم DeepSeek ثم Grok ثم Together كبدائل عند التعطل.
* أسماء النماذج وترتيب المزودين قابلة للضبط من متغيرات البيئة، حتى لا يتوقف النظام
  عند تقاعد نموذج مرة أخرى (كما حدث مع claude-3-5-sonnet و deepseek-chat و grok-2).
"""
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("CastlixLLMGateway")

try:
    from openai import OpenAI
except ImportError:
    OpenAI = None

try:
    from anthropic import Anthropic
except ImportError:
    Anthropic = None


def _env(name: str, default: str) -> str:
    return (os.getenv(name) or default).strip()


# النماذج الافتراضية (ديسمبر 2026) — يمكن تغييرها من Railway دون تعديل الكود
DEFAULT_MODELS: Dict[str, str] = {
    "claude": _env("CLAUDE_MODEL", "claude-opus-5-5"),
    "deepseek": _env("DEEPSEEK_MODEL", "deepseek-v4-pro"),
    "xai": _env("XAI_MODEL", "grok-4.7"),
    "together": _env("TOGETHER_MODEL", "meta-llama/Llama-3.3-70B-Instruct-Turbo"),
    # Gemini عبر واجهة Google المتوافقة مع OpenAI. غير مفعّل في الترتيب الافتراضي؛ يُفعَّل بـ LLM_ORDER_HEAVY مثلاً.
    "gemini": _env("GEMINI_MODEL", "gemini-4-neon"),
}


def _order(raw: str) -> List[str]:
    return [p.strip() for p in raw.split(",") if p.strip()]


DEFAULT_ORDER: List[str] = _order(_env("LLM_ORDER", "claude,deepseek,xai,together"))
# ترتيب مزودين خاص بكل مستوى (اختياري)، مثلاً LLM_ORDER_HEAVY=gemini,claude لتجربة Gemini في الكتابة
# مع بقاء Claude بديلاً. إن لم يُضبط يُستخدم LLM_ORDER.
TIER_ORDER: Dict[str, List[str]] = {
    t: _order(os.getenv(f"LLM_ORDER_{t.upper()}") or "") for t in ("heavy", "light", "fast")
}
# جهد التفكير لـ Gemini: minimal | low | medium | high | xhigh (فارغ = افتراضي النموذج)
GEMINI_EFFORT = _env("GEMINI_EFFORT", "")
# عمق التفكير لـ Claude: low | medium | high | xhigh | max
CLAUDE_EFFORT = _env("CLAUDE_EFFORT", "high")

# مستويات المهام (خفض التكلفة مع حفظ الجودة):
# * heavy: الكتابة التحليلية والأرقام والتدقيق — Opus بالجهد الكامل (جودة المخرج النهائي).
# * light: مهام منظمة قصيرة (التخطيط، المخاطر، المعلومات الناقصة، قراءة الصور) — Sonnet بنصف السعر.
# * fast: فهم رسائل العميل وتحويلها إلى حقول — Haiku، أرخص بنحو 40 مرة من Opus.
# كل نموذج وجهد قابل للتغيير من Railway؛ ولإرجاع كل شيء إلى Opus: CLAUDE_MODEL_LIGHT و CLAUDE_MODEL_FAST = claude-opus-5-5.
TIERS = ("heavy", "light", "fast")
TIER_MODELS: Dict[str, str] = {
    "heavy": DEFAULT_MODELS["claude"],
    "light": _env("CLAUDE_MODEL_LIGHT", "claude-sonnet-5-5"),
    "fast": _env("CLAUDE_MODEL_FAST", "claude-haiku-5-5"),
}
TIER_EFFORT: Dict[str, str] = {
    "heavy": CLAUDE_EFFORT,
    "light": _env("CLAUDE_EFFORT_LIGHT", "medium"),
    "fast": _env("CLAUDE_EFFORT_FAST", "low"),
}
# النماذج التي تقبل fallbacks="default" من الخادم (Haiku لا يقبلها)
_FALLBACK_PREFIXES = ("claude-opus-5", "claude-sonnet-5-5", "claude-fable-5", "claude-mythos-5")


def claude_model_for(tier: str) -> str:
    return TIER_MODELS.get(tier) or TIER_MODELS["heavy"]


def _supports_fallbacks(model: str) -> bool:
    return model.startswith(_FALLBACK_PREFIXES)


def _track_claude(tracker, res, model: str) -> None:
    """تسجيل استهلاك Claude مع اسم النموذج الفعلي وتوكنز التخزين المؤقت (لحساب تكلفة دقيق)."""
    u = getattr(res, "usage", None)
    if not (tracker and u):
        return
    used = getattr(res, "model", None) or model
    try:
        tracker.add_llm(u.input_tokens or 0, u.output_tokens or 0, model=used,
                        cache_write=getattr(u, "cache_creation_input_tokens", 0) or 0,
                        cache_read=getattr(u, "cache_read_input_tokens", 0) or 0)
    except TypeError:  # متتبع قديم بلا هذه المعاملات
        tracker.add_llm(u.input_tokens or 0, u.output_tokens or 0)
# مع Claude يُحتسب التفكير الداخلي ضمن max_tokens، لذا نعطيه سقفاً واسعاً (البث يمنع انتهاء المهلة).
DEFAULT_MAX_TOKENS = int(_env("LLM_MAX_TOKENS", "32000"))
# المزودون الآخرون يرفضون عادة سقوفاً أعلى من هذا
OPENAI_COMPAT_MAX_TOKENS = int(_env("OPENAI_COMPAT_MAX_TOKENS", "8000"))
# DeepSeek V4 نموذج تفكير: التفكير يُحتسب من سقف المخرجات، فسقف 8000 كان يُفرغ الرد أحياناً
PROVIDER_MAX_TOKENS: Dict[str, int] = {
    "deepseek": int(_env("DEEPSEEK_MAX_TOKENS", "32000")),
    "xai": int(_env("XAI_MAX_TOKENS", str(OPENAI_COMPAT_MAX_TOKENS))),
    "together": int(_env("TOGETHER_MAX_TOKENS", str(OPENAI_COMPAT_MAX_TOKENS))),
    # Gemini 4: نافذة المخرجات المتزامنة 65,536 ويحتسب التفكير منها
    "gemini": int(_env("GEMINI_MAX_TOKENS", "32000")),
}

# قاطع الدائرة: مزود رفض لسبب في الحساب (رصيد منتهٍ أو مفتاح غير صالح) يُتخطى 30 دقيقة،
# بدل أن يُستدعى ويفشل في كل خطوة. السبب يظهر في تقرير التكلفة للمشرف.
_DOWN: Dict[str, Dict[str, Any]] = {}
DOWN_SECONDS = 30 * 60


def _account_error(exc: Exception) -> Optional[str]:
    msg = str(exc).lower()
    if "credit balance" in msg or "billing" in msg or "402" in msg or "payment" in msg:
        return "الرصيد غير كافٍ"
    if "quota" in msg or "insufficient" in msg:
        return "انتهت الحصة أو الرصيد"
    if "401" in msg or "invalid x-api-key" in msg or "authentication" in msg or "invalid api key" in msg:
        return "المفتاح غير صالح"
    return None


def provider_problems() -> Dict[str, str]:
    """المزودون المعطلون حالياً لسبب في الحساب، مع السبب (لتقرير المشرف)."""
    now = time.time()
    return {p: d["reason"] for p, d in _DOWN.items() if d["until"] > now}


def parse_json_loose(raw: str) -> Dict[str, Any]:
    """يستخرج كائن JSON من رد نموذج لغوي: يتجاهل أسوار ``` والنص المحيط، ويصلح الفواصل الزائدة."""
    t = (raw or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.I)
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        raise ValueError(f"لا يوجد JSON في الرد ({len(t)} حرفاً)")
    body = t[a:b + 1]
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        fixed = re.sub(r",\s*([}\]])", r"\1", body)
        fixed = fixed.replace("\u201c", '"').replace("\u201d", '"')
        return json.loads(fixed)


def ask_json(gateway, prompt: str, system_prompt: str, tracker=None, max_tokens: Optional[int] = None,
             tier: str = "heavy") -> Dict[str, Any]:
    """طلب JSON من أي بوابة: تستخدم generate_json إن وُجدت (مع وضع JSON والتبديل عند رد تالف)، وإلا تحلل الرد بتسامح."""
    kw = {"tier": tier} if tier != "heavy" else {}   # بوابات الاختبار البسيطة لا تعرف المستويات
    if hasattr(gateway, "generate_json"):
        return gateway.generate_json(prompt=prompt, system_prompt=system_prompt, tracker=tracker, max_tokens=max_tokens,
                                     **kw)
    return parse_json_loose(gateway.generate_with_failover(prompt=prompt, system_prompt=system_prompt,
                                                           tracker=tracker, max_tokens=max_tokens, **kw))


class LLMGateway:
    def __init__(self):
        self.anthropic_key = os.getenv("ANTHROPIC_API_KEY")
        self.deepseek_key = os.getenv("DEEPSEEK_API_KEY")
        self.xai_key = os.getenv("XAI_API_KEY")
        self.together_key = os.getenv("TOGETHER_API_KEY")
        self.gemini_key = os.getenv("GEMINI_API_KEY")

        self.claude_client = Anthropic(api_key=self.anthropic_key) if (Anthropic and self.anthropic_key) else None
        self._openai_clients: Dict[str, Any] = {}
        if OpenAI:
            if self.deepseek_key:
                self._openai_clients["deepseek"] = OpenAI(api_key=self.deepseek_key, base_url="https://api.deepseek.com")
            if self.xai_key:
                self._openai_clients["xai"] = OpenAI(api_key=self.xai_key, base_url="https://api.x.ai/v1")
            if self.together_key:
                self._openai_clients["together"] = OpenAI(api_key=self.together_key, base_url="https://api.together.xyz/v1")
            if self.gemini_key:
                self._openai_clients["gemini"] = OpenAI(
                    api_key=self.gemini_key, base_url="https://generativelanguage.googleapis.com/v1beta/openai/")

    # ------------------------------------------------------------------
    def available(self, provider: str) -> bool:
        if provider == "claude":
            return self.claude_client is not None
        return provider in self._openai_clients

    def available_any(self) -> bool:
        return any(self.available(p) for p in DEFAULT_MODELS)

    @staticmethod
    def _claude_messages(prompt: str, shared_context: Optional[str]) -> List[Dict[str, Any]]:
        # السياق المشترك (المقتطفات ومؤشرات النموذج) يأتي أولاً بعلامة تخزين مؤقت، فتقرؤه الطلبات التالية
        # بـ 5% من سعر الإدخال بدل إعادة دفعه كاملاً لكل وكيل.
        if not shared_context:
            return [{"role": "user", "content": prompt}]
        return [{"role": "user", "content": [
            {"type": "text", "text": shared_context, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": prompt},
        ]}]

    def _claude_kwargs(self, model: str, max_tokens: int, system_prompt: str, effort: str) -> Dict[str, Any]:
        kw: Dict[str, Any] = {"model": model, "max_tokens": max_tokens, "system": system_prompt,
                              "output_config": {"effort": effort}}
        if _supports_fallbacks(model):
            # fallbacks="default": إن رفض النموذج الطلب لسبب سلامة يعيد الخادم المحاولة بنموذج بديل تلقائياً.
            kw.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        return kw

    def _call_claude(self, prompt: str, system_prompt: str, model: str, max_tokens: int, tracker,
                     effort: Optional[str] = None, shared_context: Optional[str] = None) -> str:
        # البث (stream) يمنع انتهاء مهلة HTTP مع المخرجات الطويلة.
        kw = self._claude_kwargs(model, max_tokens, system_prompt, effort or CLAUDE_EFFORT)
        api = self.claude_client.beta.messages if "betas" in kw else self.claude_client.messages
        with api.stream(messages=self._claude_messages(prompt, shared_context), **kw) as stream:
            res = stream.get_final_message()

        if res.stop_reason == "refusal":
            raise RuntimeError("رفض النموذج الطلب (refusal)")
        if res.stop_reason == "max_tokens":
            logger.warning("انقطع رد Claude عند حد max_tokens=%s؛ النص قد يكون ناقصاً", max_tokens)
        _track_claude(tracker, res, model)
        return "".join(b.text for b in res.content if getattr(b, "type", "") == "text")

    def prewarm(self, system_prompt: str, shared_context: str, tier: str = "heavy", tracker=None) -> bool:
        """يكتب السياق المشترك في الذاكرة المؤقتة قبل إطلاق الوكلاء بالتوازي (max_tokens=0، بلا مخرجات).
        بدونه تدفع الطلبات المتوازية كلها السعر الكامل لأن أياً منها لا يقرأ ما يكتبه الآخر."""
        order = self._order_for(tier)
        if not shared_context or not self._usable("claude") or (order and order[0] != "claude"):
            return False
        model = claude_model_for(tier)
        kw = self._claude_kwargs(model, 0, system_prompt, TIER_EFFORT.get(tier, CLAUDE_EFFORT))
        api = self.claude_client.beta.messages if "betas" in kw else self.claude_client.messages
        try:
            res = api.create(messages=self._claude_messages("warmup", shared_context), **kw)
            _track_claude(tracker, res, model)
            return True
        except Exception as exc:  # noqa: BLE001 — التسخين تحسين فقط ولا يوقف العمل
            logger.info("تعذر تسخين الذاكرة المؤقتة (%s)؛ المتابعة بدونه", str(exc)[:160])
            return False

    def _call_openai_compatible(
        self, provider: str, prompt: str, system_prompt: str, model: str,
        temperature: float, max_tokens: int, tracker, json_mode: bool = False,
    ) -> str:
        client = self._openai_clients[provider]
        kw: Dict[str, Any] = {}
        if json_mode:
            kw["response_format"] = {"type": "json_object"}
        if provider == "gemini":
            # نماذج Gemini 4 تفكّر دائماً، وGoogle توصي بترك temperature على افتراضيها
            if GEMINI_EFFORT:
                kw["reasoning_effort"] = GEMINI_EFFORT
        else:
            kw["temperature"] = temperature
        res = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": prompt}],
            max_tokens=min(max_tokens, PROVIDER_MAX_TOKENS.get(provider, OPENAI_COMPAT_MAX_TOKENS)),
            **kw,
        )
        if tracker and res.usage:
            try:
                tracker.add_llm(res.usage.prompt_tokens or 0, res.usage.completion_tokens or 0, model=model)
            except TypeError:  # متتبع قديم بلا اسم النموذج
                tracker.add_llm(res.usage.prompt_tokens or 0, res.usage.completion_tokens or 0)
        choice = res.choices[0]
        content = choice.message.content or ""
        if not content.strip():
            # رد فارغ (غالباً استُهلك السقف في التفكير): يُعامل كفشل لينتقل للمزود التالي
            raise RuntimeError(f"رد فارغ من {provider} (finish_reason={getattr(choice, 'finish_reason', '')})")
        if getattr(choice, "finish_reason", "") == "length":
            logger.warning("انقطع رد %s عند حد المخرجات؛ النص قد يكون ناقصاً", provider)
        return content

    def _call_single(
        self,
        provider: str,
        prompt: str,
        system_prompt: str,
        model: Optional[str] = None,
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
        tracker=None,
        json_mode: bool = False,
        tier: str = "heavy",
        shared_context: Optional[str] = None,
    ) -> str:
        provider = provider.lower()
        if provider not in DEFAULT_MODELS:
            raise ValueError(f"مزود غير معروف: {provider}")
        if not self.available(provider):
            raise ValueError(f"مفتاح {provider} غير مهيأ")
        mt = max_tokens or DEFAULT_MAX_TOKENS
        if provider == "claude":
            m = model or claude_model_for(tier)
            content = self._call_claude(prompt, system_prompt, m, mt, tracker,
                                        effort=TIER_EFFORT.get(tier, CLAUDE_EFFORT), shared_context=shared_context)
        else:
            # المزودون البديلون بلا مستويات: نموذج واحد، والسياق المشترك يُلصق قبل الطلب
            m = model or DEFAULT_MODELS[provider]
            full = f"{shared_context}\n\n{prompt}" if shared_context else prompt
            content = self._call_openai_compatible(provider, full, system_prompt, m, temperature, mt, tracker,
                                                   json_mode=json_mode)
        return content.strip()

    @staticmethod
    def _order_for(tier: str) -> List[str]:
        return TIER_ORDER.get(tier) or DEFAULT_ORDER

    @staticmethod
    def _model_label(p: str, tier: str) -> str:
        return claude_model_for(tier) if p == "claude" else DEFAULT_MODELS.get(p, "")

    def _usable(self, p: str) -> bool:
        d = _DOWN.get(p)
        return self.available(p) and not (d and d["until"] > time.time())

    def _mark_failure(self, p: str, e: Exception, tracker) -> None:
        reason = _account_error(e)
        if reason:
            first = p not in provider_problems()
            _DOWN[p] = {"until": time.time() + DOWN_SECONDS, "reason": reason}
            if first:
                logger.error("تعطيل %s مؤقتاً: %s", p, reason)
            try:  # تنبيه فوري للمشرف (مرة كل ساعة لكل مزود)
                from utils import balance
                balance.report_problem(p, reason, str(e))
            except Exception:  # noqa: BLE001 — التنبيه لا يوقف العمل أبداً
                logger.debug("تعذر تنبيه المشرف", exc_info=True)
        if reason and tracker and hasattr(tracker, "stage"):
            tracker.stage(f"llm_{p}", f"failed: {reason} — استُخدم مزود بديل")

    def generate_with_failover(
        self,
        prompt: str,
        system_prompt: str,
        preferred_order: Optional[List[str]] = None,
        tracker=None,
        max_tokens: Optional[int] = None,
        tier: str = "heavy",
        shared_context: Optional[str] = None,
    ) -> str:
        """تجربة المزودين تباعاً؛ إذا تعثر الأول ينتقل فوراً للثاني لضمان عدم توقف النظام.
        tier يحدد نموذج Claude وجهده (heavy | light | fast)، وshared_context سياق مشترك يُخزَّن مؤقتاً."""
        order = preferred_order or self._order_for(tier)
        last_error: Optional[Exception] = None

        for p in order:
            if not self._usable(p):
                continue
            try:
                logger.info("استدعاء النموذج عبر %s (%s)", p, self._model_label(p, tier))
                return self._call_single(p, prompt, system_prompt, tracker=tracker, max_tokens=max_tokens,
                                         tier=tier, shared_context=shared_context)
            except Exception as e:  # noqa: BLE001 — أي فشل ينقلنا للمزود التالي
                logger.warning("تعذر الاستدعاء عبر %s (%s: %s)؛ الانتقال للمزود التالي", p, type(e).__name__, str(e)[:200])
                self._mark_failure(p, e, tracker)
                last_error = e

        raise RuntimeError(f"فشلت جميع محاولات الاتصال بالنماذج اللغوية: {last_error}")

    def generate_json(
        self,
        prompt: str,
        system_prompt: str,
        tracker=None,
        max_tokens: Optional[int] = None,
        preferred_order: Optional[List[str]] = None,
        tier: str = "heavy",
        shared_context: Optional[str] = None,
    ) -> Dict[str, Any]:
        """مثل generate_with_failover لكن يضمن JSON صالحاً: وضع JSON لدى المزودين المتوافقين مع OpenAI،
        وتحليل متسامح، وإن جاء الرد تالفاً يُعاد الطلب مرة على المزود نفسه ثم ينتقل للتالي."""
        order = preferred_order or self._order_for(tier)
        last_error: Optional[Exception] = None
        sys_json = system_prompt + "\n\nأعد كائن JSON واحداً صالحاً فقط، بلا أي نص قبله أو بعده وبلا أسوار ```."
        for p in order:
            if not self._usable(p):
                continue
            for attempt in range(2):
                try:
                    logger.info("استدعاء النموذج عبر %s (%s) [JSON]", p, self._model_label(p, tier))
                    raw = self._call_single(p, prompt, sys_json, tracker=tracker, max_tokens=max_tokens,
                                            json_mode=p != "claude", tier=tier, shared_context=shared_context)
                    return parse_json_loose(raw)
                except (ValueError, json.JSONDecodeError) as e:
                    logger.warning("رد %s ليس JSON صالحاً (محاولة %d): %s", p, attempt + 1, str(e)[:120])
                    last_error = e
                except Exception as e:  # noqa: BLE001
                    logger.warning("تعذر الاستدعاء عبر %s (%s: %s)؛ الانتقال للمزود التالي", p, type(e).__name__, str(e)[:200])
                    self._mark_failure(p, e, tracker)
                    last_error = e
                    break
        raise RuntimeError(f"تعذر الحصول على JSON صالح من النماذج اللغوية: {last_error}")
