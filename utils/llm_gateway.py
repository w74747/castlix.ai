"""
llm_gateway.py — بوابة النماذج اللغوية الموحدة مع خاصية التبديل التلقائي (Auto-Failover).

* Claude (عبر Anthropic SDK) هو المزود الأول افتراضياً لأنه الأدق في الصياغة التحليلية،
  ثم DeepSeek ثم Grok ثم Together كبدائل عند التعطل.
* أسماء النماذج وترتيب المزودين قابلة للضبط من متغيرات البيئة، حتى لا يتوقف النظام
  عند تقاعد نموذج مرة أخرى (كما حدث مع claude-3-5-sonnet و deepseek-chat و grok-2).
"""
import logging
import os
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
}
DEFAULT_ORDER: List[str] = [
    p.strip() for p in _env("LLM_ORDER", "claude,deepseek,xai,together").split(",") if p.strip()
]
# عمق التفكير لـ Claude: low | medium | high | xhigh | max
CLAUDE_EFFORT = _env("CLAUDE_EFFORT", "high")
# مع Claude يُحتسب التفكير الداخلي ضمن max_tokens، لذا نعطيه سقفاً واسعاً (البث يمنع انتهاء المهلة).
DEFAULT_MAX_TOKENS = int(_env("LLM_MAX_TOKENS", "32000"))
# المزودون الآخرون يرفضون عادة سقوفاً أعلى من هذا
OPENAI_COMPAT_MAX_TOKENS = int(_env("OPENAI_COMPAT_MAX_TOKENS", "8000"))


class LLMGateway:
    def __init__(self):
        self.anthropic_key = os.getenv("ANTHROPIC_API_KEY")
        self.deepseek_key = os.getenv("DEEPSEEK_API_KEY")
        self.xai_key = os.getenv("XAI_API_KEY")
        self.together_key = os.getenv("TOGETHER_API_KEY")

        self.claude_client = Anthropic(api_key=self.anthropic_key) if (Anthropic and self.anthropic_key) else None
        self._openai_clients: Dict[str, Any] = {}
        if OpenAI:
            if self.deepseek_key:
                self._openai_clients["deepseek"] = OpenAI(api_key=self.deepseek_key, base_url="https://api.deepseek.com")
            if self.xai_key:
                self._openai_clients["xai"] = OpenAI(api_key=self.xai_key, base_url="https://api.x.ai/v1")
            if self.together_key:
                self._openai_clients["together"] = OpenAI(api_key=self.together_key, base_url="https://api.together.xyz/v1")

    # ------------------------------------------------------------------
    def available(self, provider: str) -> bool:
        if provider == "claude":
            return self.claude_client is not None
        return provider in self._openai_clients

    def available_any(self) -> bool:
        return any(self.available(p) for p in DEFAULT_MODELS)

    def _call_claude(self, prompt: str, system_prompt: str, model: str, max_tokens: int, tracker) -> str:
        # البث (stream) يمنع انتهاء مهلة HTTP مع المخرجات الطويلة.
        # fallbacks="default": إن رفض النموذج الطلب لسبب سلامة يعيد الخادم المحاولة بنموذج بديل تلقائياً.
        with self.claude_client.beta.messages.stream(
            model=model,
            max_tokens=max_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": CLAUDE_EFFORT},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            res = stream.get_final_message()

        if res.stop_reason == "refusal":
            raise RuntimeError("رفض النموذج الطلب (refusal)")
        if res.stop_reason == "max_tokens":
            logger.warning("انقطع رد Claude عند حد max_tokens=%s؛ النص قد يكون ناقصاً", max_tokens)
        if tracker and res.usage:
            tracker.add_llm(res.usage.input_tokens or 0, res.usage.output_tokens or 0)
        return "".join(b.text for b in res.content if getattr(b, "type", "") == "text")

    def _call_openai_compatible(
        self, provider: str, prompt: str, system_prompt: str, model: str,
        temperature: float, max_tokens: int, tracker,
    ) -> str:
        client = self._openai_clients[provider]
        res = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": prompt}],
            temperature=temperature,
            max_tokens=min(max_tokens, OPENAI_COMPAT_MAX_TOKENS),
        )
        if tracker and res.usage:
            tracker.add_llm(res.usage.prompt_tokens or 0, res.usage.completion_tokens or 0)
        return res.choices[0].message.content or ""

    def _call_single(
        self,
        provider: str,
        prompt: str,
        system_prompt: str,
        model: Optional[str] = None,
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
        tracker=None,
    ) -> str:
        provider = provider.lower()
        if provider not in DEFAULT_MODELS:
            raise ValueError(f"مزود غير معروف: {provider}")
        if not self.available(provider):
            raise ValueError(f"مفتاح {provider} غير مهيأ")
        m = model or DEFAULT_MODELS[provider]
        mt = max_tokens or DEFAULT_MAX_TOKENS
        if provider == "claude":
            content = self._call_claude(prompt, system_prompt, m, mt, tracker)
        else:
            content = self._call_openai_compatible(provider, prompt, system_prompt, m, temperature, mt, tracker)
        return content.strip()

    def generate_with_failover(
        self,
        prompt: str,
        system_prompt: str,
        preferred_order: Optional[List[str]] = None,
        tracker=None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """تجربة المزودين تباعاً؛ إذا تعثر الأول ينتقل فوراً للثاني لضمان عدم توقف النظام."""
        order = preferred_order or DEFAULT_ORDER
        last_error: Optional[Exception] = None

        for p in order:
            if not self.available(p):
                continue
            try:
                logger.info("استدعاء النموذج عبر %s (%s)", p, DEFAULT_MODELS.get(p))
                return self._call_single(p, prompt, system_prompt, tracker=tracker, max_tokens=max_tokens)
            except Exception as e:  # noqa: BLE001 — أي فشل ينقلنا للمزود التالي
                logger.warning("تعذر الاستدعاء عبر %s (%s: %s)؛ الانتقال للمزود التالي", p, type(e).__name__, str(e)[:200])
                last_error = e

        raise RuntimeError(f"فشلت جميع محاولات الاتصال بالنماذج اللغوية: {last_error}")
