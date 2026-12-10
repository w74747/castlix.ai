"""
assumptions_agent.py — وكيل استخراج الفرضيات: يحوّل نتائج البحث إلى أرقام للنموذج المالي.

المبدأ: لا رقم بلا مصدر.
  * كل فرضية تشغيلية (السعر، التكلفة المتغيرة، الطاقة، الاستغلال، المصروفات الثابتة...)
    تُستخرج من المقتطفات المرقمة التي جمعها وكيل السوق، مع رقم المقتطف الذي جاءت منه.
  * إن استند الرقم إلى مصدر رسمي ← ثقة High، إلى مصدر غير رسمي ← Medium، ومصدران مستقلان متقاربان ← High.
  * وضع الصرامة (STRICT_SOURCING، الافتراضي): الرقم بلا مصدر لا يُقدَّر، بل يُرفض ويُكتب «غير متوفر»،
    ويحسب النموذج المالي بدلاً منه حد الجدوى (القيمة التي يصبح عندها صافي القيمة الحالية صفراً).
  * لكل رقم بطاقة مصدر: الجهة والرابط وتاريخ النشر والاطلاع والجملة الأصلية التي ورد فيها (utils/sourcing).
  * مصدر السعر الأقدم من PRICE_MAX_AGE_YEARS يُرفض، ومنشورات وسائل التواصل مؤشر غير رسمي بثقة منخفضة.
  * فرضيات الاقتصاد الكلي (التضخم، الفائدة، الضريبة) تأتي من utils/country_data (البنك الدولي).
  * يُرفض أي رقم يفشل فحوص المعقولية، فيبقى الافتراض الافتراضي بثقة Low.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import config
from utils import sourcing
from utils.country_data import macro_overrides
from utils.llm_gateway import LLMGateway, ask_json

logger = logging.getLogger("CastlixAssumptions")

# المفاتيح التي يستخرجها الوكيل، ونطاق المعقولية لكل منها، واتجاه "الأسوأ"
# direction: +1 = القيمة الأعلى أفضل للمشروع (السعر)، -1 = الأعلى أسوأ (التكلفة)
SPEC: Dict[str, Dict[str, Any]] = {
    "price":        {"lo": 1e-6, "hi": 1e9,  "direction": +1, "label": "سعر بيع الوحدة (دولار)"},
    "var_cost":     {"lo": 0.0,  "hi": 1e9,  "direction": -1, "label": "التكلفة المتغيرة للوحدة (دولار)"},
    "capacity":     {"lo": 1.0,  "hi": 1e12, "direction": +1, "label": "الطاقة الإنتاجية السنوية (وحدات)"},
    "util_y1":      {"lo": 0.05, "hi": 1.0,  "direction": +1, "label": "نسبة الاستغلال في السنة 1"},
    "util_step":    {"lo": 0.0,  "hi": 0.3,  "direction": +1, "label": "الزيادة السنوية في الاستغلال"},
    "fixed_opex":   {"lo": 0.0,  "hi": 1e11, "direction": -1, "label": "المصروفات الثابتة السنوية (دولار)"},
    "price_growth": {"lo": -0.1, "hi": 0.3,  "direction": +1, "label": "نمو السعر السنوي"},
    "nwc_pct":      {"lo": 0.0,  "hi": 0.6,  "direction": -1, "label": "رأس المال العامل كنسبة من الإيراد"},
    "capex":        {"lo": 1e3,  "hi": 1e11, "direction": -1, "label": "النفقات الرأسمالية (دولار)"},
    "interest":     {"lo": 0.0,  "hi": 0.6,  "direction": -1, "label": "سعر الفائدة على الدين"},
}
# الفرضيات التي تُبحث لها جولة سد فجوات إن بقيت «غير متوفرة» بعد الاستخراج الأول
GAP_KEYS = ("price", "var_cost", "capacity", "util_y1", "util_step", "fixed_opex", "nwc_pct")

SYSTEM_PROMPT = """أنت محلل مالي أول تعدّ فرضيات جدول البيانات المالية لمشروع.
ستصلك مقتطفات بحث مرقمة [n] مع روابطها. مهمتك استخراج الفرضيات التشغيلية للمشروع بالدولار الأمريكي.

قواعد صارمة:
1. لكل فرضية: base و down (سيناريو متشائم) و up (متفائل)، و source_ref = رقم المقتطف الذي أُخذ منه الرقم أو اشتُق منه مباشرة،
   و quote = الجملة الأصلية من ذلك المقتطف التي ورد فيها الرقم (أو الأرقام التي اشتُق منها) منسوخة حرفياً كما هي.
2. لا تقدّر أي رقم من معرفتك أو من «معايير القطاع». إذا لم يوجد رقم في المقتطفات فاحذف المفتاح من assumptions،
   وأضفه إلى missing مع سبب مختصر. «غير متوفر» إجابة صحيحة ومقبولة، والرقم المخترع خطأ جسيم.
3. لا تنسب رقماً إلى مقتطف لا يحتويه. لا تخترع روابط ولا جملاً.
4. حوّل كل العملات إلى دولار أمريكي بأسعار الصرف المعطاة فقط (إن أُعطيت)، واذكر سعر التحويل في rationale.
4-ب. تحقق متقاطع: إن وجدت الرقم نفسه (للكمية نفسها وبالوحدة نفسها) في مقتطف ثانٍ من موقع مختلف، فضع alt_ref = رقمه
   و alt_value = قيمته بعد التحويل إلى وحدة الفرضية نفسها. لا تضع مقتطفاً من الموقع نفسه.
4-ج. المقتطفات الموسومة «(تواصل اجتماعي)» منشورات أفراد: مؤشر على الأسعار والطلب، ولا تكفي وحدها لرقم إن وُجد غيرها.
4-د. لا تأخذ سعراً أو تكلفة من مقتطف موسوم «(قديم)» إن وُجد مقتطف أحدث للرقم نفسه.
4-و. interest: سعر الفائدة السنوي على قروض الشركات من مقتطفات البنك المركزي أو جهة رسمية فقط (سعر الإقراض، وإلا
   السعر الرسمي للبنك المركزي مع ذكر أنه حد أدنى في rationale). احذفه إن لم يوجد.
4-هـ. المصروفات الثابتة: ابنِها في fixed_breakdown بنداً بنداً (الرواتب = عدد العاملين في كل فئة × الأجر الشهري × 12 من
   مقتطف الأجور، الإيجار، الكهرباء والمياه = الاستهلاك × التعرفة من مقتطفها، الصيانة والتأمين إن وُجد لهما مصدر)،
   لكل بند amount بالدولار سنوياً و source_ref و quote. عدد العاملين والاستهلاك من تصميم المشروع، فاذكره في rationale.
5. عرّف "الوحدة" بوضوح في unit (مثل: طن، وجبة، اشتراك شهري، غرفة/ليلة) واجعل السعر والتكلفة والطاقة بنفس الوحدة.
6. اجعل الطاقة الإنتاجية متسقة مع حجم رأس المال المعطى.
7. أرقام العميل (إن وُجدت) لها الأولوية على البحث: استخدمها كما هي بعد تحويل الوحدة إن لزم، واجعل source_ref = "client". والمقتطفات الموسومة «(ملف من العميل)» من ملفات صاحب المشروع: لها الأولوية نفسها، واجعل source_ref رقم ذلك المقتطف.
8. رأس المال العامل: إذا كانت المادة الخام موسمية (محصول زراعي يُشترى وقت الحصاد ويُخزَّن)، فاجعل nwc_pct يغطي مخزون الخام لأشهر التخزين (تكلفة الخام لتلك الأشهر ÷ الإيراد السنوي) مضافاً إليه الذمم المدينة، واشرح الحساب في rationale.
9. مشاريع التصدير: سعر البيع هو سعر التسليم الذي يقبضه المشروع، ويُشتق من أسعار الاستيراد في الأسواق المستهدفة
   (مثل متوسط قيمة الطن في مقتطفات UN Comtrade، وهي أسعار CIF عند الوصول) مطروحاً منها الشحن والتأمين وهامش المستورد
   أو الموزع، واذكر كل خصم بنسبته في rationale. لا تستخدم سعر الجملة المحلي في بلد المشروع سعراً للتصدير؛ استخدمه أساساً
   لتكلفة المادة الخام (var_cost).
10. مزيج المنتجات: إذا كان للمشروع أكثر من منتج (مثل لحم مبرد وذبائح مجمدة ولحم مجفف أو معلب، أو منتجات ذات قيمة مضافة
   طلبها العميل أو تناسب المشروع)، فأضف product_mix من 2 إلى 5 منتجات: لكل منتج حصته من كمية المبيعات (share، مجموعها 1)
   وسعره وتكلفته المتغيرة للطن أو للوحدة نفسها، مع source_ref و rationale (مثل: كيلو لحم مجفف يحتاج نحو 2.5 كيلو لحم طازج).
   السعر والتكلفة المرجحان للنموذج يُحسبان آلياً من المزيج، فاجعل price و var_cost متسقين معه تقريباً.
11. المادة الخام (للمشاريع التي تحوّل مادة خام إلى منتج: زراعية أو حيوانية أو معدنية): أضف raw_material:
   price = سعر شراء طن المادة الخام في بلد المشروع بالدولار، من مصدر رسمي إن وُجد (سعر المنتج في FAOSTAT أو سعر وحدة
   صادرات البلد في Comtrade). إن تعدد المصدران فخذ الأعلى، لأن المشروع ينافس المصدّرين على الشراء.
   input_per_unit = كمية المادة الخام (بوحدتها) اللازمة لإنتاج وحدة واحدة من وحدة النموذج، مرجحة على مزيج المنتجات
   (مثال: 10 أطنان بذور تعطي 8.9 أطنان من كل المنتجات معاً ← 1.12)، واشرح الموازنة المادية في rationale.
   other_var_cost = بقية التكلفة المتغيرة لوحدة النموذج (الطاقة والتعبئة والنقل الداخلي ونقل التصدير والفحوص) مع مصدرها إن وُجد.
   التكلفة المتغيرة في النموذج لا تقل آلياً عن price × input_per_unit + other_var_cost، فلا تجعل var_cost أقل من ذلك.
12. أجب بـ JSON فقط بهذا الشكل دون أي نص آخر:
{
  "unit": "اسم الوحدة",
  "product_mix": [{"product": "اسم المنتج", "share": 0.6, "price": 0, "var_cost": 0, "source_ref": null, "rationale": ""}],
  "raw_material": {"name": "اسم المادة الخام", "price": 0, "source_ref": null, "input_per_unit": 0,
                   "other_var_cost": 0, "other_source_ref": null, "rationale": ""},
  "fixed_breakdown": [{"item": "رواتب 6 عمال إنتاج", "amount": 0, "source_ref": null, "quote": "", "rationale": ""}],
  "missing": [{"key": "util_y1", "why": "لا يوجد في المقتطفات رقم منشور لنسبة الاستغلال"}],
  "assumptions": {
    "price":        {"base": 0, "down": 0, "up": 0, "source_ref": null, "quote": "", "alt_ref": null, "alt_value": null, "rationale": ""},
    "var_cost":     {...}, "capacity": {...}, "util_y1": {...}, "util_step": {...},
    "fixed_opex":   {...}, "price_growth": {...}, "nwc_pct": {...}, "capex": {...}, "interest": {...}
  }
}
النسب المئوية تُكتب كسور عشرية (0.55 وليس 55). احذف أي مفتاح لا تجد له رقماً في المقتطفات واذكره في missing.
اجعل product_mix قائمة فارغة إن كان للمشروع منتج واحد، واحذف raw_material إن لم يكن للمشروع مادة خام رئيسية (الخدمات مثلاً)."""


_LEGACY_RULE2 = ("2. إذا لم يوجد رقم في المقتطفات، يجوز التقدير التحليلي من معايير القطاع، لكن اجعل source_ref = null "
                 "واشرح المنطق في rationale.")


def system_prompt() -> str:
    """تعليمات الاستخراج: الصارمة (الافتراضي) تمنع التقدير، وغير الصارمة تسمح به موسوماً بثقة منخفضة."""
    if config.STRICT_SOURCING:
        return SYSTEM_PROMPT
    start = SYSTEM_PROMPT.index("2. لا تقدّر")
    end = SYSTEM_PROMPT.index("3. لا تنسب")
    return SYSTEM_PROMPT[:start] + _LEGACY_RULE2 + "\n" + SYSTEM_PROMPT[end:]


def _parse_json(raw: str) -> Dict[str, Any]:
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    return json.loads(m.group(0) if m else raw)


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if f == f else None  # NaN
    except (TypeError, ValueError):
        return None


def validate_assumptions(
    data: Dict[str, Any],
    findings: List[Dict[str, Any]],
    capex_usd: Optional[float],
    client_figures: str = "",
) -> Tuple[Dict[str, Dict[str, Any]], List[str], str]:
    """
    يتحقق من مخرجات النموذج اللغوي ويحوّلها إلى overrides. دالة نقية قابلة للاختبار.
    يعيد (overrides, تحذيرات, اسم الوحدة).
    """
    warnings: List[str] = []
    unit = str(data.get("unit") or "وحدة").strip()[:40]
    raw = data.get("assumptions") or {}
    out: Dict[str, Dict[str, Any]] = {}

    for key, spec in SPEC.items():
        item = raw.get(key)
        if not isinstance(item, dict):
            continue
        if key == "capex" and capex_usd:
            continue  # رأس المال الذي أدخله العميل له الأولوية
        base = _num(item.get("base"))
        if base is None or not (spec["lo"] <= base <= spec["hi"]):
            warnings.append(f"رُفضت قيمة {spec['label']} ({item.get('base')}) لأنها خارج النطاق المعقول.")
            continue
        down = _num(item.get("down"))
        up = _num(item.get("up"))
        down = base if down is None or not (spec["lo"] <= down <= spec["hi"]) else down
        up = base if up is None or not (spec["lo"] <= up <= spec["hi"]) else up
        # ترتيب السيناريوهات: المتشائم أسوأ من الأساس، والمتفائل أفضل
        lo_v, hi_v = min(down, base, up), max(down, base, up)
        if spec["direction"] > 0:
            down, up = lo_v, hi_v
        else:
            down, up = hi_v, lo_v

        ref = item.get("source_ref")
        rationale = str(item.get("rationale") or "").strip()[:300]
        src_idx = int(ref) if isinstance(ref, (int, float)) or (isinstance(ref, str) and ref.isdigit()) else None
        evidence = None
        cross = None
        if client_figures and str(ref).strip().lower() == "client":
            confidence = "High"
            source = f"مدخل العميل: {client_figures[:200]}" + (f" | {rationale}" if rationale else "")
        elif src_idx is not None and 1 <= src_idx <= len(findings):
            f = findings[src_idx - 1]
            if key in sourcing.PRICE_KEYS and not f.get("client") and not sourcing.price_fresh(f):
                warnings.append(f"{spec['label']}: مصدره [{src_idx}] أقدم من {config.PRICE_MAX_AGE_YEARS} سنتين، "
                                "فلم يُعتمد رقمه" + ("؛ الرقم «غير متوفر»." if config.STRICT_SOURCING else "."))
                if config.STRICT_SOURCING:
                    continue
            # ملف رفعه العميل عن مشروعه بيانات مقدّمة منه: تُعتمد بثقة مرتفعة كمدخلاته المباشرة
            confidence = "High" if f.get("official") or f.get("client") else "Medium"
            if sourcing.is_social(f) and not f.get("client"):
                confidence = "Low"   # منشور فرد على وسائل التواصل: مؤشر لا يكفي وحده
            source = f"[{src_idx}] {f.get('title', '')[:80]}" + (f" — {f['url']}" if f.get("url") else "")
            if rationale:
                source += f" | {rationale}"
            quote = str(item.get("quote") or "").strip()
            content = f.get("content") or ""
            if not (quote and sourcing.quote_in(quote, content)):
                quote = sourcing.find_quote(base, content) or ""
            evidence = sourcing.evidence(f, quote)
            source += f" | {sourcing.evidence_text(evidence)}"
            cross = _cross(item, src_idx, base, findings)
            if cross:
                if cross["status"] == "agree":
                    if confidence == "Medium":
                        confidence = "High"
                    source += f" | تحقق متقاطع: يؤكده [{cross['ref']}] بفرق {cross['gap']:.0%}"
                else:
                    if confidence == "High" and not f.get("client"):
                        confidence = "Medium"
                    source += (f" | تحقق متقاطع: [{cross['ref']}] يذكر {cross['value']:,.4g} بفرق {cross['gap']:.0%}، "
                               "فوُسّع نطاق السيناريوهات ليشمله")
                    if spec["direction"] > 0:
                        down, up = min(down, cross["value"]), max(up, cross["value"])
                    else:
                        down, up = max(down, cross["value"]), min(up, cross["value"])
        else:
            if config.STRICT_SOURCING:
                why = f"أُحيل لمصدر غير موجود ({ref})" if ref not in (None, "", "null") else "لا مصدر منشور له"
                warnings.append(f"{spec['label']}: {sourcing.MISSING} ({why})، فلم يُقدَّر.")
                continue
            if ref not in (None, "", "null"):
                warnings.append(f"{spec['label']}: أُحيل لمصدر غير موجود ({ref})، فعومل كتقدير تحليلي.")
            confidence = "Low"
            source = f"تقدير تحليلي (بلا مصدر منشور): {rationale or 'معايير القطاع'}"

        ov: Dict[str, Any] = {"base": base, "down": down, "up": up, "source": source, "confidence": confidence}
        if evidence:
            ov["evidence"] = evidence
        if cross:
            ov["cross_check"] = cross
        if key in ("price", "var_cost", "capacity"):
            ov["unit"] = {"price": f"USD/{unit}", "var_cost": f"USD/{unit}", "capacity": f"{unit}/سنة"}[key]
        out[key] = ov

    # المصروفات الثابتة بنداً بنداً: المجموع من البنود الموثقة فقط
    fx_ov, fx_warn = parse_fixed_breakdown(data.get("fixed_breakdown"), findings)
    warnings += fx_warn
    if fx_ov:
        out["fixed_opex"] = fx_ov

    # ما أعلن النموذج أنه غير متوفر
    for m in data.get("missing") or []:
        if isinstance(m, dict) and m.get("key") in SPEC and m["key"] not in out:
            warnings.append(f"{SPEC[m['key']]['label']}: {sourcing.MISSING} — {str(m.get('why') or '')[:160]}")

    # مزيج المنتجات: السعر والتكلفة المرجحان يُحسبان هنا بقاعدة ثابتة ويحلان محل قيمتي النموذج اللغوي
    mix, mix_warn = parse_product_mix(data.get("product_mix"), findings)
    warnings += mix_warn
    if mix:
        _apply_mix(out, mix, unit)

    # المادة الخام: التكلفة المتغيرة لا تقل عن ثمن المادة الخام اللازمة للوحدة + بقية التكاليف المتغيرة
    raw, raw_warn = parse_raw_material(data.get("raw_material"), findings)
    warnings += raw_warn
    if raw:
        warnings += _apply_raw_floor(out, raw, unit)

    # فحوص الاتساق بين الفرضيات
    if "price" in out and "var_cost" in out and out["var_cost"].get("raw") \
            and out["var_cost"]["base"] >= out["price"]["base"]:
        # التكلفة مبنية من ثمن المادة الخام الموثق: نُبقيها ولو تجاوزت السعر، فهذه نتيجة لا خطأ
        warnings.append(f"تنبيه جوهري: التكلفة المتغيرة ({out['var_cost']['base']:,.0f}) لا تقل عن سعر البيع "
                        f"({out['price']['base']:,.0f}) بعد احتساب ثمن المادة الخام: المشروع خاسر بالأسعار الحالية.")
    elif "price" in out and "var_cost" in out and out["var_cost"]["base"] >= out["price"]["base"]:
        warnings.append("التكلفة المتغيرة ≥ سعر البيع في المخرجات؛ رُفض الاثنان وبقيت القيم الافتراضية.")
        out.pop("price"), out.pop("var_cost")
    if "price" in out and "capacity" in out:
        cap = capex_usd or (out.get("capex") or {}).get("base")
        if cap:
            ratio = out["price"]["base"] * out["capacity"]["base"] / cap
            if ratio > 25 or ratio < 0.05:
                warnings.append(
                    f"إيراد الطاقة القصوى يساوي {ratio:.1f} ضعف رأس المال، وهو غير معتاد؛ راجع الطاقة والسعر."
                )
    return out, warnings, unit


def _cross(item: Dict[str, Any], ref: int, base: float, findings: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """التحقق المتقاطع: مقتطف ثانٍ من موقع مختلف يذكر القيمة البديلة حرفياً (أو صيغتها المئوية)."""
    from agents.verifier import literal_match
    alt = sourcing.ref_index(item.get("alt_ref"), len(findings))
    val = _num(item.get("alt_value"))
    if not alt or alt == ref or val is None or val <= 0:
        return None
    f1, f2 = findings[ref - 1], findings[alt - 1]
    if not sourcing.independent(f1, f2) or not literal_match(val, f2.get("content") or ""):
        return None
    status, gap = sourcing.cross_check(base, val)
    return {"ref": alt, "value": val, "status": status, "gap": gap, "url": f2.get("url"),
            "quote": sourcing.find_quote(val, f2.get("content") or "")}


def parse_fixed_breakdown(raw: Any, findings: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """المصروفات الثابتة من بنودها: يُجمع ما له مصدر (أو مدخل عميل)، وما لا مصدر له «غير متوفر» يُذكر ولا يُجمع
    في وضع الصرامة. يعيد (فرضية fixed_opex أو None، ملاحظات)."""
    if not isinstance(raw, list) or not raw:
        return None, []
    lines: List[Dict[str, Any]] = []
    missing: List[str] = []
    for it in raw[:12]:
        if not isinstance(it, dict) or not str(it.get("item") or "").strip():
            continue
        amt = _num(it.get("amount"))
        if amt is None or amt <= 0:
            continue
        name = str(it["item"]).strip()[:80]
        n = sourcing.ref_index(it.get("source_ref"), len(findings))
        client = str(it.get("source_ref") or "").strip().lower() == "client"
        if not n and not client:
            missing.append(name)
            if config.STRICT_SOURCING:
                continue
        ev = None
        if n:
            f = findings[n - 1]
            quote = str(it.get("quote") or "").strip()
            if not (quote and sourcing.quote_in(quote, f.get("content") or "")):
                quote = ""
            ev = sourcing.evidence(f, quote)
        lines.append({"item": name, "amount": amt, "ref": n, "client": client,
                      "official": bool(n and findings[n - 1].get("official")), "evidence": ev,
                      "rationale": str(it.get("rationale") or "").strip()[:200]})
    warns: List[str] = []
    if missing:
        warns.append("المصروفات الثابتة: بنود بلا مصدر منشور (" + "، ".join(missing) + ") "
                     + (f"{sourcing.MISSING}، فلم تُجمع؛ أضف أرقامها من عروض أسعار أو من العميل."
                        if config.STRICT_SOURCING else "أُدرجت بثقة منخفضة."))
    if not lines:
        return None, warns
    total = sum(x["amount"] for x in lines)
    sourced = [x for x in lines if x["ref"] or x["client"]]
    conf = "High" if sourced and all(x["official"] or x["client"] for x in lines) else (
        "Medium" if len(sourced) == len(lines) else "Low")
    refs = "".join(f"[{x['ref']}]" for x in lines if x["ref"])
    desc = "، ".join(f"{x['item']} {x['amount']:,.0f}" for x in lines)
    src = f"مجموع {len(lines)} بنود مصروفات ثابتة ({desc}) {refs}".strip()
    if missing and config.STRICT_SOURCING:
        src += " — لا يشمل بنوداً بلا مصدر: " + "، ".join(missing)
    return {"base": total, "down": total * 1.1, "up": total * 0.95, "source": src, "confidence": conf,
            "breakdown": lines}, warns


def parse_product_mix(raw: Any, findings: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """ينقّي مزيج المنتجات: 2 إلى 5 منتجات بسعر موجب وتكلفة أقل منه، وتُعاد الحصص لتجمع 1."""
    if not isinstance(raw, list):
        return [], []
    items: List[Dict[str, Any]] = []
    warns: List[str] = []
    for it in raw[:5]:
        if not isinstance(it, dict) or not str(it.get("product") or "").strip():
            continue
        share, price, vc = _num(it.get("share")), _num(it.get("price")), _num(it.get("var_cost"))
        if not share or share <= 0 or not price or price <= 0 or vc is None or vc < 0:
            continue
        if vc >= price:
            warns.append(f"مزيج المنتجات: «{it['product']}» تكلفته ≥ سعره، فاستُبعد.")
            continue
        ref = it.get("source_ref")
        n = int(ref) if isinstance(ref, (int, float)) or (isinstance(ref, str) and ref.isdigit()) else None
        if n is not None and not (1 <= n <= len(findings)):
            n = None
        if n and not findings[n - 1].get("client") and not sourcing.price_fresh(findings[n - 1]):
            warns.append(f"مزيج المنتجات: مصدر سعر «{it['product']}» [{n}] قديم، فلم يُعتمد.")
            n = None
        rationale = str(it.get("rationale") or "").strip()[:200]
        missing = n is None and config.STRICT_SOURCING
        if missing:
            rationale = f"{sourcing.MISSING}: لا سعر منشور لهذا المنتج؛ القيمة مرجعية للحساب فقط"
            warns.append(f"مزيج المنتجات: سعر «{str(it['product']).strip()[:60]}» {sourcing.MISSING}؛ "
                         "استُخدمت قيمة مرجعية للحساب فقط وسيُسأل عنه العميل.")
        items.append({"product": str(it["product"]).strip()[:60], "share": share, "price": price, "var_cost": vc,
                      "ref": n, "official": bool(n and findings[n - 1].get("official")),
                      "rationale": rationale, **({"missing": True} if missing else {})})
    if len(items) < 2:
        return [], warns
    total = sum(i["share"] for i in items)
    if abs(total - 1) > 0.02:
        warns.append(f"مزيج المنتجات: مجموع الحصص {total:.0%}، فأُعيد توزيعها نسبياً لتجمع 100%.")
    for i in items:
        i["share"] = i["share"] / total
    return items, warns


def parse_raw_material(raw: Any, findings: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """ينقّي كتلة المادة الخام: سعر موجب وكمية لكل وحدة بين 0 و1000، وبقية التكاليف غير سالبة."""
    if not isinstance(raw, dict):
        return None, []
    price, qty = _num(raw.get("price")), _num(raw.get("input_per_unit"))
    other = _num(raw.get("other_var_cost")) or 0.0
    if not price or price <= 0 or not qty or not (0 < qty <= 1000) or other < 0:
        return None, (["المادة الخام: السعر أو الكمية لكل وحدة غير صالحين، فلم تُفحص التكلفة المتغيرة مقابل ثمنها."]
                      if raw.get("price") or raw.get("input_per_unit") else [])

    def _ref(v: Any) -> Optional[int]:
        n = int(v) if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()) else None
        return n if n is not None and 1 <= n <= len(findings) else None

    ref, oref = _ref(raw.get("source_ref")), _ref(raw.get("other_source_ref"))
    return {"name": str(raw.get("name") or "المادة الخام").strip()[:60], "price": price, "qty": qty,
            "other": other, "ref": ref, "other_ref": oref,
            "official": bool(ref and findings[ref - 1].get("official")),
            "rationale": str(raw.get("rationale") or "").strip()[:300]}, []


def _apply_raw_floor(out: Dict[str, Dict[str, Any]], raw: Dict[str, Any], unit: str) -> List[str]:
    """يرفع التكلفة المتغيرة (ومنتجات المزيج بالنسبة نفسها) إلى ثمن المادة الخام + بقية التكاليف إن كانت أقل منه.
    سيناريوهات المتشائم والمتفائل تُرفع بالنسبة نفسها، فيبقى الفرق بينها كما قدّره المحلل."""
    raw_cost = raw["price"] * raw["qty"]
    floor = raw_cost + raw["other"]
    refs = (f"[{raw['ref']}]" if raw["ref"] else "") + (f"[{raw['other_ref']}]" if raw["other_ref"] else "")
    basis = (f"ثمن {raw['name']} {raw['price']:,.0f} دولار للوحدة × {raw['qty']:,.2f} لكل {unit} = {raw_cost:,.0f}، "
             f"وبقية التكاليف المتغيرة {raw['other']:,.0f}")
    vc = out.get("var_cost")
    raw_info = {**raw, "raw_cost": raw_cost, "floor": floor}
    if not vc:
        out["var_cost"] = {"base": floor, "down": floor * 1.1, "up": floor * 0.95, "unit": f"USD/{unit}", "raw": raw_info,
                           "confidence": "High" if raw["official"] and raw["other"] == 0 else ("Medium" if raw["ref"] else "Low"),
                           "source": f"تكلفة مبنية من ثمن المادة الخام: {basis} {refs}".strip()}
        return [f"التكلفة المتغيرة بُنيت من ثمن المادة الخام: {floor:,.0f} دولار/{unit}."]
    vc["raw"] = raw_info
    if vc["base"] >= floor * 0.98:
        return []
    k = floor / vc["base"] if vc["base"] > 0 else 1.0
    old = vc["base"]
    vc["base"], vc["down"], vc["up"] = floor, vc["down"] * k, vc["up"] * k
    for m in vc.get("mix") or []:
        m["var_cost"] *= k
    vc["source"] = f"تكلفة مبنية من ثمن المادة الخام: {basis} {refs} — كانت {old:,.0f} أقل من ثمن الخام فرُفعت".strip()
    if not raw["ref"]:
        vc["confidence"] = "Low"
    return [f"التكلفة المتغيرة ({old:,.0f} دولار/{unit}) كانت أقل من ثمن المادة الخام اللازمة وبقية التكاليف "
            f"({floor:,.0f})، فرُفعت إليه: {basis}."]


def _apply_mix(out: Dict[str, Dict[str, Any]], mix: List[Dict[str, Any]], unit: str) -> None:
    """يحل السعر والتكلفة المرجحان من المزيج محل قيمتي النموذج، مع الإبقاء على نسب السيناريوهات."""
    price = sum(i["share"] * i["price"] for i in mix)
    vc = sum(i["share"] * i["var_cost"] for i in mix)
    sourced = sum(i["share"] for i in mix if i["ref"] or i.get("client"))   # client = سعر أكده العميل
    conf = "High" if all(i["official"] for i in mix) else ("Medium" if sourced >= 0.6 else "Low")
    names = "، ".join(f"{i['product']} {i['share']:.0%}" for i in mix)
    for key, val, direction in (("price", price, +1), ("var_cost", vc, -1)):
        old = out.get(key) or {}
        b = float(old.get("base") or 0)
        # نسب السيناريوهات من النموذج إن وُجدت، وإلا ±10%
        lo_r = (float(old["down"]) / b) if b and old.get("down") else (0.9 if direction > 0 else 1.1)
        hi_r = (float(old["up"]) / b) if b and old.get("up") else (1.1 if direction > 0 else 0.9)
        refs = "".join(f"[{i['ref']}]" for i in mix if i["ref"])
        out[key] = {
            "base": val, "down": val * lo_r, "up": val * hi_r, "confidence": conf,
            "source": f"مزيج منتجات مرجح بحصص المبيعات ({names}) {refs} — التفصيل في جدول مزيج المنتجات",
            "unit": f"USD/{unit}", "mix": mix,
        }


class AssumptionExtractor:
    def __init__(self, gateway: Optional[LLMGateway] = None):
        self.gateway = gateway or LLMGateway()

    def extract(
        self,
        project_idea: str,
        location: str,
        capex_usd: Optional[float],
        findings: List[Dict[str, Any]],
        tracker=None,
        client_figures: str = "",
        context: str = "",
    ) -> Tuple[Dict[str, Dict[str, Any]], List[str], str]:
        snippets = "\n\n".join(
            f"[{i}] {_tag(f)}{f.get('title', '')} — {f.get('url', '')}\n{f.get('content', '')[:1200]}"
            for i, f in enumerate(findings, 1)
        ) or "لا توجد مقتطفات بحث."
        cap_txt = f"{capex_usd:,.0f} دولار (أدخله العميل)" if capex_usd else "غير محدد: قدّره ضمن capex"
        prompt = (
            f"المشروع: {project_idea}\nالموقع: {location}\nرأس المال: {cap_txt}\n"
            f"أرقام قدّمها العميل: {client_figures or 'لا يوجد'}\n\n"
            + (f"{context}\n\n" if context else "")
            + f"مقتطفات البحث:\n{snippets}"
        )
        try:
            data = ask_json(self.gateway, prompt=prompt, system_prompt=system_prompt(), tracker=tracker)
        except Exception as exc:  # noqa: BLE001
            logger.error("فشل استخراج الفرضيات: %s", exc)
            return {}, [f"تعذّر استخراج الفرضيات التشغيلية من البحث ({type(exc).__name__})."], "وحدة"
        return validate_assumptions(data, findings, capex_usd, client_figures)


def _tag(f: Dict[str, Any]) -> str:
    tag = "(رسمي) " if f.get("official") else ("(ملف من العميل) " if f.get("client") else "")
    if sourcing.is_social(f):
        tag += "(تواصل اجتماعي) "
    if not sourcing.price_fresh(f):
        tag += "(قديم) "
    return tag


def build_overrides(
    project_idea: str,
    location: str,
    capex_usd: Optional[float],
    findings: List[Dict[str, Any]],
    tracker=None,
    extractor: Optional[AssumptionExtractor] = None,
    client_figures: str = "",
    industry: Optional[str] = None,
    context: str = "",
    market=None,
) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """يجمع فرضيات الدولة الرسمية وفرضيات المشروع المستخرجة من البحث في overrides واحد.

    market (اختياري، MarketResearchAgent): يفعّل البحث الإضافي:
      * سعر الفائدة من موقع البنك المركزي إن لم ينشر البنك الدولي سعر الإقراض للدولة.
      * جولة سد الفجوات (GAP_SEARCH): لكل فرضية بقيت «غير متوفرة» بحث موجّه حديث وقراءة الصفحات كاملة وسؤال Grok،
        ثم إعادة الاستخراج. المقتطفات الجديدة تُلحق بقائمة findings نفسها (فتبقى الإحالات [n] صحيحة).
    """
    from utils import fx
    from utils.country_data import central_bank_query, resolve_country
    overrides, notes = macro_overrides(location, project_idea, industry)
    iso3 = (resolve_country(location) or {}).get("iso3")
    if market is not None and "interest" not in overrides and iso3:
        try:
            q, domains = central_bank_query(iso3)
            if domains:
                seen = {f.get("url") for f in findings}
                got = [r for r in market._execute_search(q, tracker=tracker, include_domains=domains, fresh=True)
                       ["results"][:4] if r["url"] not in seen]
                findings.extend({**r, "topic": "central_bank", "official": True} for r in got)
                if got:
                    notes.append(f"سعر الفائدة: لا ينشر البنك الدولي سعر الإقراض للدولة، فبُحث في موقع البنك المركزي "
                                 f"({len(got)} مصدر).")
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر البحث عن سعر الفائدة في موقع البنك المركزي: %s", exc)
    rates = fx.rates_note([iso3])
    if rates:
        context = f"{context}\n\n{rates}" if context else rates
    if findings or client_figures:
        ext = extractor or AssumptionExtractor()
        kw = {"context": context} if context else {}
        project_ov, warns, _unit = ext.extract(project_idea, location, capex_usd, findings, tracker,
                                               client_figures=client_figures, **kw)
        if "interest" in overrides:
            project_ov.pop("interest", None)   # سعر البنك الدولي الرسمي أولى
        overrides.update(project_ov)
        notes += warns
        wanted = [k for k in GAP_KEYS if k not in overrides]
        if market is not None and config.GAP_SEARCH and wanted:
            try:
                new = market.gap_search(wanted, project_idea, location, findings, tracker)
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذرت جولة سد الفجوات: %s", exc)
                new = []
            if new:
                findings.extend(new)
                ov2, warns2, _ = ext.extract(project_idea, location, capex_usd, findings, tracker,
                                             client_figures=client_figures, **kw)
                found = [k for k in wanted if k in ov2]
                for k in found:
                    overrides[k] = ov2[k]
                notes.append(f"جولة سد الفجوات: بُحث عن {len(wanted)} أرقام غير متوفرة في {len(new)} مصدراً إضافياً "
                             f"(قراءة الصفحات كاملة ووسائل التواصل)، فوُجد مصدر لـ {len(found)} منها"
                             + (f": {'، '.join(SPEC[k]['label'] for k in found)}." if found else "."))
                notes += [w for w in warns2 if any(SPEC[k]["label"] in w for k in found)]
    else:
        notes.append("لا توجد نتائج بحث، فبقيت الفرضيات التشغيلية «غير متوفرة».")
    return overrides, notes


def merge_client_file_overrides(old: Dict[str, Dict[str, Any]], new: Dict[str, Dict[str, Any]],
                                findings: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """في الإصدار المحدّث: تُؤخذ من الاستخراج الجديد فقط الأرقام المأخوذة من ملفات العميل، وتبقى البقية كما كانت،
    فلا تتغير أرقام المشروع بين إصدار وآخر إلا بما قدّمه العميل."""
    out = dict(old or {})
    for key, ov in (new or {}).items():
        m = re.match(r"^\s*\[(\d{1,3})\]", str(ov.get("source") or ""))
        if m and 1 <= int(m.group(1)) <= len(findings) and findings[int(m.group(1)) - 1].get("client"):
            out[key] = ov
        elif str(ov.get("source") or "").startswith("مدخل العميل"):
            out[key] = ov
    return out
