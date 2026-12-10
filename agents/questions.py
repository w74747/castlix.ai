"""
questions.py — الأسئلة الحاسمة للعميل وإجاباتها.

بعد كل إصدار يختار البوت، بقاعدة ثابتة لا بالنموذج اللغوي، الأرقام التي تحرّك النتيجة ولم يجد لها مصدراً موثوقاً،
ويسأل العميل عنها بأسئلة مرقمة. إجابات العميل تُحفظ مع المشروع وتدخل النموذج كما هي بثقة مرتفعة في كل إصدار لاحق.

المفاتيح:
  * مفتاح فرضية من النموذج (price، capex، fixed_opex...).
  * mix:<i>   سعر بيع منتج من مزيج المنتجات.
  * raw:price سعر شراء المادة الخام، و raw:other بقية التكلفة المتغيرة للوحدة.
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Optional, Tuple

MAX_QUESTIONS = 8

# kind: money (دولار) | pct (نسبة) | qty (كمية) | months (أشهر تُحوَّل إلى نسبة من الإيراد)
# الترتيب = الأولوية: الأكثر تأثيراً في النتيجة عادة أولاً
SPEC: List[Tuple[str, str, str]] = [
    ("price", "money", "بكم ستبيع {unit}؟ (من عرض شراء أو عقد أو سعر مشترٍ فعلي)"),
    ("var_cost", "money", "كم التكلفة المتغيرة لإنتاج {unit} (المواد الخام والطاقة والتعبئة والنقل)؟"),
    ("capex", "money", "كم إجمالي تكلفة إنشاء المشروع بالدولار (المعدات والمبنى والتركيب والتأسيس)؟ يفضّل من عروض أسعار."),
    ("capacity", "qty", "ما الطاقة الإنتاجية السنوية للخط الذي تنوي شراءه، بوحدة {unit}؟"),
    ("util_y1", "pct", "كم تتوقع أن تبيع في السنة الأولى كنسبة من الطاقة؟ (يفضّل من خطابات نوايا أو عقود)"),
    ("fixed_opex", "money", "كم المصروفات الثابتة السنوية بالدولار (رواتب وإيجار وصيانة وتأمين)؟"),
    ("nwc_pct", "months", "كم شهراً من المبيعات ستحتاج تمويله مخزوناً وذمماً قبل التحصيل؟"),
    ("interest", "pct", "ما سعر الفائدة السنوي على التمويل المتاح لك؟"),
    ("tax", "pct", "ما معدل ضريبة الدخل الذي ينطبق على المشروع (بعد أي إعفاء استثماري)؟"),
    ("wacc", "pct", "ما العائد السنوي الأدنى الذي تقبله على أموالك في هذا المشروع؟"),
]
KIND = {k: kind for k, kind, _ in SPEC}


def _unit_of(overrides: Dict[str, Any], assumptions: List[Dict[str, Any]]) -> str:
    u = (overrides.get("price") or {}).get("unit") or next(
        (a.get("unit") for a in assumptions if a.get("key") == "price"), "") or ""
    return re.sub(r"^USD/", "", str(u)) or "وحدة"


def _fmt(v: Optional[float], kind: str) -> str:
    if v is None:
        return "—"
    if kind == "pct":
        return f"{v:.1%}"
    if kind == "months":
        return f"{v * 12:.1f} شهر"
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.2f}"


def build_questions(assumptions: List[Dict[str, Any]], overrides: Dict[str, Any],
                    answers: Optional[Dict[str, Any]] = None, limit: int = MAX_QUESTIONS) -> List[Dict[str, Any]]:
    """الأسئلة المفتوحة: أرقام ثقتها منخفضة أو متوسطة، بلا إجابة من العميل، مرتبة بالأولوية."""
    answers = answers or {}
    by_key = {a.get("key"): a for a in assumptions or []}
    unit = _unit_of(overrides, assumptions)
    mix = (overrides.get("price") or {}).get("mix") or []
    raw = (overrides.get("var_cost") or {}).get("raw") or {}
    out: List[Dict[str, Any]] = []

    def add(key: str, kind: str, text: str, current: Optional[float], conf: str, source: str = "") -> None:
        if key in answers:
            return
        src = str(source or "")
        m = re.search(r"حد الجدوى:[^|]+", src)
        out.append({"key": key, "kind": kind, "text": text, "current": current, "confidence": conf,
                    "source": src[:160], "missing": src.startswith("غير متوفر"),
                    "threshold": m.group(0).strip() if m else ""})

    for key, kind, tmpl in SPEC:
        a = by_key.get(key)
        if key == "price" and mix and "price" not in answers:   # الأسعار تُسأل لكل منتج رئيسي بدل السعر المرجح
            for i, m in enumerate(mix):
                if m.get("share", 0) >= 0.15 and not m.get("client"):
                    add(f"mix:{i}", "money", f"بكم ستبيع طن «{m['product']}»؟ (من عرض شراء أو سعر مشترٍ فعلي)",
                        m.get("price"), "Low" if not m.get("ref") else "Medium")
            continue
        if key == "var_cost" and raw and "var_cost" not in answers:   # التكلفة تُبنى من سعر الخام وبقية التكاليف
            if not raw.get("client_price"):
                add("raw:price", "money", f"بكم تشتري طن {raw.get('name', 'المادة الخام')} من الموردين (بالدولار)؟",
                    raw.get("price"), "Medium" if raw.get("ref") else "Low")
            if not raw.get("client_other"):
                add("raw:other", "money", f"كم تكلفة الطاقة والتعبئة والنقل وبقية التكاليف المتغيرة لكل {unit}؟",
                    raw.get("other"), "Medium" if raw.get("other_ref") else "Low")
            continue
        if not a or a.get("confidence") not in ("Low", "Medium"):
            continue
        cur = a.get("base")
        add(key, kind, tmpl.format(unit=unit), cur, a.get("confidence"), a.get("source", ""))
    out = out[:limit]
    for n, q in enumerate(out, 1):
        q["n"] = n
    return out


def questions_text(pid: int, title: str, questions: List[Dict[str, Any]], answered: int = 0) -> str:
    """رسالة تليجرام (HTML) بالأسئلة المفتوحة."""
    from utils.telegram_text import esc
    if not questions:
        return (f"📋 <b>مشروع #{pid} — {esc(title)}</b>\nلا توجد أسئلة مفتوحة: كل الأرقام الحاسمة موثقة أو مؤكدة منك."
                + (f" ({answered} رقماً من إجاباتك)." if answered else ""))
    conf = {"Low": "ثقة منخفضة", "Medium": "ثقة متوسطة"}
    lines = [f"📋 <b>مشروع #{pid} — {esc(title)}</b>",
             "هذه الأرقام تحسم النتيجة ولم أجد لها مصدراً موثوقاً بما يكفي. إجابتك تُعتمد كما هي في الإصدار التالي:", ""]
    for q in questions:
        if q.get("missing"):
            cur = f"غير متوفر (لا مصدر منشور؛ القيمة المرجعية في الحساب {_fmt(q.get('current'), q['kind'])})"
        else:
            cur = f"{_fmt(q.get('current'), q['kind'])} ({conf.get(q.get('confidence'), '')})"
        lines.append(f"<b>{q['n']})</b> {esc(q['text'])}\n    الرقم الحالي: {cur}"
                     + (f"\n    {esc(q['threshold'])}" if q.get("threshold") else ""))
    lines += ["", "✍️ أجب برسالة واحدة أو أكثر بهذا الشكل:", "<code>1: 1200</code>", "<code>3: 850000</code>",
              "📎 أو أرسل ملفاً (عرض سعر، فاتورة، عقد). تجاوز ما لا تعرفه.",
              "عندما تنتهي اكتب <b>تحديث</b> لإصدار نسخة جديدة من الملفات.",
              f"للرجوع لاحقاً: /projects ثم /project {pid}"]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# قراءة الإجابات
# ---------------------------------------------------------------------------
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٬٫،", "0123456789,.,")
_LINE = re.compile(r"^\s*#?(\d{1,2})\s*[:)\-=.ـ]\s*(.+)$")
_NUM = re.compile(r"(\d[\d,]*\.?\d*)")


def parse_value(text: str, kind: str) -> Optional[float]:
    t = (text or "").translate(_DIGITS).lower()
    m = _NUM.search(t)
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    if re.search(r"مليون|million|\dm\b|\bm\b", t):
        v *= 1e6
    elif re.search(r"ألف|الف|\dk\b|\bk\b|thousand", t):
        v *= 1e3
    if kind == "pct":
        return v / 100 if ("%" in t or v > 1) else v
    if kind == "months":
        return v / 12
    return v


def parse_answers(text: str, questions: List[Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """يقرأ أسطر «رقم السؤال: القيمة». يعيد (الإجابات بمفاتيحها، أخطاء مقروءة)."""
    by_n = {q["n"]: q for q in questions}
    got: Dict[str, Dict[str, Any]] = {}
    errors: List[str] = []
    for line in re.split(r"[\n؛;]+", (text or "").translate(_DIGITS)):
        m = _LINE.match(line)
        if not m:
            continue
        n, raw = int(m.group(1)), m.group(2).strip()
        q = by_n.get(n)
        if not q:
            errors.append(f"لا يوجد سؤال رقم {n}.")
            continue
        v = parse_value(raw, q["kind"])
        if v is None or v < 0:
            errors.append(f"لم أفهم الرقم في إجابة السؤال {n}: «{raw[:40]}».")
            continue
        got[q["key"]] = {"value": v, "text": raw[:120], "question": q["text"], "kind": q["kind"]}
    return got, errors


# ---------------------------------------------------------------------------
# تطبيق الإجابات على الفرضيات
# ---------------------------------------------------------------------------
def _client_source(ans: Dict[str, Any]) -> str:
    return f"مدخل العميل: «{ans.get('text', '')}» ردّاً على: {ans.get('question', '')}"[:300]


def apply_answers(overrides: Dict[str, Any], answers: Dict[str, Dict[str, Any]]) -> Tuple[Dict[str, Any], List[str], Optional[str]]:
    """يطبق إجابات العميل على الفرضيات (نسخة جديدة). يعيد (الفرضيات، ملاحظات، نص رأس مال إن أجاب عنه)."""
    from agents.assumptions_agent import _apply_mix

    ov = copy.deepcopy(overrides or {})
    notes: List[str] = []
    capital_text: Optional[str] = None
    if not answers:
        return ov, notes, None
    unit = re.sub(r"^USD/", "", str((ov.get("price") or {}).get("unit") or "")) or "وحدة"

    for key, ans in answers.items():
        v = float(ans["value"])
        if key.startswith(("mix:", "raw:")):
            continue
        if key == "capex":
            capital_text = f"{v:,.0f} دولار"   # رأس مال العميل له الأولوية على تفصيل البنود المسعّرة
        old = ov.get(key) or {}
        b = float(old.get("base") or 0)
        # الرقم المؤكد يصبح الأساس، ويبقى فرق السيناريوهات كما قدّره البحث (مخاطر السوق لا تختفي)
        down = v * float(old["down"]) / b if b and old.get("down") is not None and key != "capex" else v
        up = v * float(old["up"]) / b if b and old.get("up") is not None and key != "capex" else v
        new = {**old, "base": v, "down": down, "up": up, "confidence": "High", "source": _client_source(ans)}
        new.pop("mix", None)
        new.pop("raw", None)
        ov[key] = new
        notes.append(f"اعتُمد رقمك لـ«{ans.get('question', key)[:60]}»: {_fmt(v, ans.get('kind', 'money'))}.")

    # أسعار منتجات المزيج
    mix = (ov.get("price") or {}).get("mix") or []
    raw = dict((ov.get("var_cost") or {}).get("raw") or {})
    if mix and any(k.startswith("mix:") for k in answers) and "price" not in answers:
        for k, ans in answers.items():
            if k.startswith("mix:"):
                i = int(k.split(":")[1])
                if i < len(mix):
                    mix[i]["price"], mix[i]["client"], mix[i]["official"] = float(ans["value"]), True, True
                    notes.append(f"اعتُمد سعرك لـ«{mix[i]['product']}»: {float(ans['value']):,.0f} دولار.")
        keep_vc = "var_cost" in answers
        old_vc = ov.get("var_cost")
        _apply_mix(ov, mix, unit)
        if keep_vc:
            ov["var_cost"] = old_vc
        elif raw:
            ov["var_cost"]["raw"] = raw

    # المادة الخام: التكلفة المتغيرة = سعر الخام × الكمية لكل وحدة + بقية التكاليف (بالاتجاهين)
    if raw and "var_cost" not in answers and any(k in answers for k in ("raw:price", "raw:other")):
        if "raw:price" in answers:
            raw["price"], raw["client_price"] = float(answers["raw:price"]["value"]), True
        if "raw:other" in answers:
            raw["other"], raw["client_other"] = float(answers["raw:other"]["value"]), True
        vc = ov.get("var_cost") or {}
        new_base = raw["price"] * raw["qty"] + raw["other"]
        b = float(vc.get("base") or 0) or new_base
        k = new_base / b
        for m in vc.get("mix") or []:
            m["var_cost"] *= k
        conf = "High" if raw.get("client_price") and (raw.get("client_other") or raw.get("other", 0) == 0) else "Medium"
        ov["var_cost"] = {**vc, "base": new_base, "down": float(vc.get("down") or b) * k,
                          "up": float(vc.get("up") or b) * k, "confidence": conf, "raw": raw,
                          "source": (f"تكلفة مبنية من ثمن المادة الخام: سعر {raw.get('name', 'الخام')} {raw['price']:,.0f} × "
                                     f"{raw['qty']:,.2f} لكل {unit} + بقية التكاليف {raw['other']:,.0f}"
                                     f" (من إجاباتك)")}
        notes.append(f"أعيد حساب التكلفة المتغيرة من إجاباتك: {new_base:,.0f} دولار لكل {unit}.")
    return ov, notes, capital_text
