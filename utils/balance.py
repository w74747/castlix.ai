"""
balance.py — متابعة أرصدة الخدمات المدفوعة وتنبيه المشرف عند نفادها.

* أمر المشرف /balance: يسحب الرصيد المتبقي مباشرة من الخدمات التي توفر واجهة رصيد رسمية
  (DeepSeek وTavily وSerpApi)، ويفحص Claude بطلب صغير جداً لأن Anthropic لا توفر واجهة رصيد،
  ويعرض حالة باقي الخدمات من آخر استدعاء لها.
* report_problem(): تُستدعى عند فشل أي مزود لسبب في الحساب (رصيد منتهٍ، حصة، مفتاح غير صالح)
  فتصل للمشرف رسالة فورية في تيليجرام، مرة واحدة لكل خدمة كل ساعة.
* low_balance_warnings(): تنبيه مسبق إذا نزل رصيد DeepSeek أو Tavily أو SerpApi تحت حد مضبوط.

لا يُطبع أي مفتاح في السجلات أو الرسائل.
"""
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

import config

logger = logging.getLogger("CastlixBalance")

ALERT_EVERY = 60 * 60          # لا يتكرر تنبيه الخدمة نفسها قبل ساعة
_last_alert: Dict[str, float] = {}
_status: Dict[str, Dict[str, Any]] = {}   # آخر مشكلة حساب لكل خدمة (تظهر في /balance)
_lock = threading.Lock()

# حدود التنبيه المسبق (قابلة للتغيير من Railway)
WARN_DEEPSEEK_USD = float(os.getenv("BALANCE_WARN_DEEPSEEK", "5"))
WARN_TAVILY_CREDITS = float(os.getenv("BALANCE_WARN_TAVILY", "200"))
WARN_SERPAPI_SEARCHES = float(os.getenv("BALANCE_WARN_SERPAPI", "20"))

BILLING_URLS = {
    "claude": "https://platform.claude.com/settings/billing",
    "deepseek": "https://platform.deepseek.com/top_up",
    "xai": "https://console.x.ai",
    "together": "https://api.together.ai/settings/billing",
    "tavily": "https://app.tavily.com/billing",
    "serpapi": "https://serpapi.com/manage-api-key",
    "exa": "https://dashboard.exa.ai/billing",
    "gamma": "https://gamma.app/settings/billing",
    "llamaparse": "https://cloud.llamaindex.ai",
}
NAMES = {
    "claude": "Claude (Anthropic)", "deepseek": "DeepSeek", "xai": "Grok (xAI)", "together": "Together",
    "tavily": "Tavily", "serpapi": "SerpApi", "exa": "Exa", "gamma": "Gamma",
    "llamaparse": "LlamaParse",
}


def classify(err: Any, status_code: Optional[int] = None) -> Optional[str]:
    """يحدد إن كان الخطأ سببه الحساب (رصيد، حصة، مفتاح) لا عطلاً عابراً. يعيد السبب بالعربية أو None."""
    msg = str(err or "").lower()
    if status_code == 402 or any(k in msg for k in (
            "credit balance", "billing", "payment required", "402", "insufficient balance",
            "insufficient_balance", "out of credits", "not enough credits", "insufficient credits")):
        return "الرصيد غير كافٍ"
    if status_code in (429, 432, 433) and any(k in msg for k in ("plan", "limit", "quota", "credit", "usage")) \
            or any(k in msg for k in ("quota", "usage limit", "run out of searches", "exceeds your plan",
                                      "plan limit", "exceeded your", "insufficient_quota")):
        return "انتهت الحصة أو الرصيد"
    if status_code == 401 or any(k in msg for k in (
            "401", "invalid x-api-key", "invalid api key", "invalid_api_key", "unauthorized", "authentication")):
        return "المفتاح غير صالح"
    return None


# ---------------------------------------------------------------------------
# التنبيه الفوري
# ---------------------------------------------------------------------------
def _admin_target() -> Optional[int]:
    return config.ADMIN_CHAT_ID or next(iter(config.ALLOWED_USER_IDS), None)


def _send_admin(text: str) -> None:
    """إرسال مباشر عبر Bot API (يعمل من أي خيط تنفيذ). الرابط فيه التوكن فلا يُسجَّل أبداً."""
    token, chat = config.TELEGRAM_BOT_TOKEN, _admin_target()
    if not token or not chat or os.getenv("CASTLIX_OFFLINE") == "1":
        return
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": text, "parse_mode": "HTML",
                            "disable_web_page_preview": True}, timeout=15)
    except requests.RequestException as exc:
        logger.warning("تعذر إرسال تنبيه الرصيد للمشرف (%s)", type(exc).__name__)


def report_problem(service: str, reason: str, detail: str = "",
                   sender: Optional[Callable[[str], None]] = None) -> bool:
    """تسجيل مشكلة حساب لخدمة وتنبيه المشرف (مرة كل ساعة لكل خدمة). يعيد True إن أُرسل تنبيه."""
    now = time.time()
    with _lock:
        _status[service] = {"reason": reason, "at": now}
        if now - _last_alert.get(service, 0) < ALERT_EVERY:
            return False
        _last_alert[service] = now
    logger.error("مشكلة حساب في %s: %s", service, reason)
    name = NAMES.get(service, service)
    url = BILLING_URLS.get(service)
    text = (f"⚠️ <b>تنبيه رصيد: {name}</b>\n"
            f"السبب: {reason}\n"
            + (f"التفاصيل: <code>{_esc(detail[:160])}</code>\n" if detail else "")
            + ("البوت ينتقل للمزود البديل إن وُجد، لكن الجودة قد تنخفض.\n" if service in ("claude", "deepseek", "xai", "together") else "")
            + (f"الشحن: {url}" if url else ""))
    send = sender or (lambda t: threading.Thread(target=_send_admin, args=(t,), daemon=True).start())
    send(text)
    return True


def check_error(service: str, err: Any, status_code: Optional[int] = None) -> Optional[str]:
    """اختصار: يصنّف الخطأ، وإن كان سببه الحساب يبلّغ المشرف. يعيد السبب أو None."""
    reason = classify(err, status_code)
    if reason:
        report_problem(service, reason, str(err))
    return reason


def mark_ok(service: str) -> None:
    with _lock:
        _status.pop(service, None)


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------------------------------------------------------------------
# جلب الأرصدة
# ---------------------------------------------------------------------------
def _get(url: str, **kw) -> requests.Response:
    return requests.get(url, timeout=20, **kw)


def deepseek_balance() -> Dict[str, Any]:
    key = config.DEEPSEEK_API_KEY
    if not key:
        return {"configured": False}
    r = _get("https://api.deepseek.com/user/balance", headers={"Authorization": f"Bearer {key}"})
    if r.status_code != 200:
        return {"configured": True, "error": f"HTTP {r.status_code}", "reason": classify(r.text, r.status_code)}
    d = r.json()
    infos = d.get("balance_infos") or []
    return {"configured": True, "available": bool(d.get("is_available")),
            "balances": [(i.get("currency"), float(i.get("total_balance") or 0)) for i in infos]}


def tavily_balance() -> Dict[str, Any]:
    key = config.TAVILY_API_KEY
    if not key:
        return {"configured": False}
    r = _get("https://api.tavily.com/usage", headers={"Authorization": f"Bearer {key}"})
    if r.status_code != 200:
        return {"configured": True, "error": f"HTTP {r.status_code}", "reason": classify(r.text, r.status_code)}
    acc = (r.json() or {}).get("account") or {}
    used, limit = float(acc.get("plan_usage") or 0), acc.get("plan_limit")
    pg_used, pg_limit = float(acc.get("paygo_usage") or 0), acc.get("paygo_limit")
    left = None
    if limit is not None:
        left = max(0.0, float(limit) - used) + (max(0.0, float(pg_limit) - pg_used) if pg_limit else 0.0)
    return {"configured": True, "plan": acc.get("current_plan"), "used": used, "limit": limit, "left": left}


def serpapi_balance() -> Dict[str, Any]:
    key = config.SERPAPI_API_KEY
    if not key:
        return {"configured": False}
    r = _get("https://serpapi.com/account.json", params={"api_key": key})
    if r.status_code != 200:
        return {"configured": True, "error": f"HTTP {r.status_code}", "reason": classify(r.text, r.status_code)}
    d = r.json()
    return {"configured": True, "plan": d.get("plan_name"), "left": d.get("total_searches_left"),
            "per_month": d.get("searches_per_month"), "used": d.get("this_month_usage"),
            "renews": d.get("plan_renewal_date")}


def claude_probe() -> Dict[str, Any]:
    """Anthropic لا توفر واجهة رصيد؛ نرسل طلباً صغيراً جداً (توكن واحد بأرخص نموذج) لمعرفة هل الحساب يعمل."""
    key = config.ANTHROPIC_API_KEY
    if not key:
        return {"configured": False}
    model = os.getenv("BALANCE_PROBE_MODEL", "claude-haiku-5-5")
    r = requests.post("https://api.anthropic.com/v1/messages", timeout=30, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "ok"}]})
    if r.status_code == 200:
        return {"configured": True, "ok": True}
    return {"configured": True, "ok": False, "error": f"HTTP {r.status_code}",
            "reason": classify(r.text, r.status_code) or r.text[:120]}


FETCHERS: List[Tuple[str, Callable[[], Dict[str, Any]]]] = [
    ("claude", claude_probe),
    ("deepseek", deepseek_balance),
    ("tavily", tavily_balance),
    ("serpapi", serpapi_balance),
]

_CONFIG_KEYS = {
    "xai": "XAI_API_KEY", "together": "TOGETHER_API_KEY", "gamma": "GAMMA_API_KEY",
    "exa": "EXA_API_KEY", "llamaparse": "LLAMA_CLOUD_API_KEY",
}


def collect() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for name, fn in FETCHERS:
        try:
            out[name] = fn()
        except (requests.RequestException, ValueError) as exc:
            out[name] = {"configured": True, "error": type(exc).__name__}
    return out


def _fmt_num(x: Any) -> str:
    try:
        return f"{float(x):,.0f}" if float(x) >= 100 else f"{float(x):,.2f}"
    except (TypeError, ValueError):
        return str(x)


def _line(name: str, d: Dict[str, Any]) -> str:
    title = NAMES.get(name, name)
    if not d.get("configured"):
        return f"⚪ {title}: المفتاح غير مضبوط"
    if d.get("error") and name != "claude":
        return f"⚠️ {title}: تعذر جلب الرصيد ({d['error']}{'، ' + d['reason'] if d.get('reason') else ''})"
    if name == "claude":
        return f"✅ {title}: يعمل (لا توفر Anthropic رقم الرصيد عبر API)" if d.get("ok") \
            else f"❌ {title}: لا يعمل — {_esc(str(d.get('reason') or d.get('error')))}"
    if name == "deepseek":
        bal = "، ".join(f"{_fmt_num(v)} {c}" for c, v in d.get("balances", [])) or "—"
        return f"{'✅' if d.get('available') else '❌'} {title}: {bal}"
    if name == "tavily":
        left = "غير محدود" if d.get("limit") is None else f"{_fmt_num(d.get('left'))} كريدت متبقٍ"
        return f"✅ {title}: {left} (استُهلك {_fmt_num(d.get('used'))}، باقة {d.get('plan') or '—'})"
    if name == "serpapi":
        return (f"✅ {title}: {_fmt_num(d.get('left'))} بحث متبقٍ من {_fmt_num(d.get('per_month'))} شهرياً"
                + (f" (يتجدد {d['renews']})" if d.get("renews") else ""))
    return f"• {title}"


def warnings_for(data: Dict[str, Dict[str, Any]]) -> List[str]:
    out = []
    ds = data.get("deepseek") or {}
    for cur, v in ds.get("balances", []):
        limit = WARN_DEEPSEEK_USD * (7.2 if cur == "CNY" else 1)
        if v < limit:
            out.append(f"رصيد DeepSeek منخفض: {_fmt_num(v)} {cur}")
    if ds.get("configured") and ds.get("available") is False:
        out.append("DeepSeek يقول إن الرصيد غير كافٍ للاستدعاء")
    tv = data.get("tavily") or {}
    if tv.get("left") is not None and tv["left"] < WARN_TAVILY_CREDITS:
        out.append(f"كريدت Tavily منخفض: {_fmt_num(tv['left'])}")
    sp = data.get("serpapi") or {}
    if isinstance(sp.get("left"), (int, float)) and sp["left"] < WARN_SERPAPI_SEARCHES:
        out.append(f"بحوث SerpApi المتبقية قليلة: {_fmt_num(sp['left'])}")
    cl = data.get("claude") or {}
    if cl.get("configured") and cl.get("ok") is False:
        out.append(f"Claude لا يعمل: {cl.get('reason') or cl.get('error')}")
    return out


def report_html(data: Optional[Dict[str, Dict[str, Any]]] = None, month_cost: Optional[float] = None) -> str:
    data = data if data is not None else collect()
    lines = ["💳 <b>أرصدة الخدمات</b>", "━━━━━━━━━━━━━━━"]
    lines += [_line(n, data.get(n, {})) for n, _ in FETCHERS]
    lines.append("")
    lines.append("<b>خدمات بلا واجهة رصيد</b> (الحالة من آخر استدعاء):")
    now = time.time()
    for name, env in _CONFIG_KEYS.items():
        title = NAMES[name]
        if not os.getenv(env):
            lines.append(f"⚪ {title}: المفتاح غير مضبوط")
            continue
        st = _status.get(name)
        if st and now - st["at"] < 24 * 3600:
            lines.append(f"❌ {title}: {st['reason']} (قبل {int((now - st['at']) // 60)} دقيقة)")
        else:
            lines.append(f"✅ {title}: لا مشاكل مسجلة")
    warns = warnings_for(data)
    if warns:
        lines += ["", "⚠️ <b>يحتاج انتباه:</b>"] + [f"• {_esc(w)}" for w in warns]
    if month_cost is not None:
        lines += ["", f"💰 تكلفة العمليات آخر 30 يوماً (تقدير عدّاد البوت): ${month_cost:,.2f}"]
    return "\n".join(lines)


def low_balance_warnings() -> List[str]:
    """للاستدعاء بعد كل عملية: تحذيرات الرصيد المنخفض فقط (بلا فحص Claude لتوفير الطلب)."""
    data: Dict[str, Dict[str, Any]] = {}
    for name, fn in FETCHERS:
        if name == "claude":
            continue
        try:
            data[name] = fn()
        except (requests.RequestException, ValueError):
            continue
    return warnings_for(data)
