"""
assumptions_agent.py — وكيل استخراج الفرضيات: يحوّل نتائج البحث إلى أرقام للنموذج المالي.

المبدأ: لا رقم بلا مصدر.
  * كل فرضية تشغيلية (السعر، التكلفة المتغيرة، الطاقة، الاستغلال، المصروفات الثابتة...)
    تُستخرج من المقتطفات المرقمة التي جمعها وكيل السوق، مع رقم المقتطف الذي جاءت منه.
  * إن استند الرقم إلى مصدر رسمي ← ثقة High، إلى مصدر غير رسمي ← Medium،
    وإن كان تقديراً تحليلياً بلا مصدر ← Low مع ذكر المنطق صراحة في سجل الفرضيات.
  * فرضيات الاقتصاد الكلي (التضخم، الفائدة، الضريبة) تأتي من utils/country_data (البنك الدولي).
  * يُرفض أي رقم يفشل فحوص المعقولية، فيبقى الافتراض الافتراضي بثقة Low.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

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
}

SYSTEM_PROMPT = """أنت محلل مالي أول تعدّ فرضيات جدول البيانات المالية لمشروع.
ستصلك مقتطفات بحث مرقمة [n] مع روابطها. مهمتك استخراج الفرضيات التشغيلية للمشروع بالدولار الأمريكي.

قواعد صارمة:
1. لكل فرضية: base و down (سيناريو متشائم) و up (متفائل)، و source_ref = رقم المقتطف الذي أُخذ منه الرقم أو اشتُق منه مباشرة.
2. إذا لم يوجد رقم في المقتطفات، يجوز التقدير التحليلي من معايير القطاع، لكن اجعل source_ref = null واشرح المنطق في rationale.
3. لا تنسب رقماً إلى مقتطف لا يحتويه. لا تخترع روابط.
4. حوّل كل العملات إلى دولار أمريكي واذكر سعر التحويل في rationale.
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
11. أجب بـ JSON فقط بهذا الشكل دون أي نص آخر:
{
  "unit": "اسم الوحدة",
  "product_mix": [{"product": "اسم المنتج", "share": 0.6, "price": 0, "var_cost": 0, "source_ref": null, "rationale": ""}],
  "assumptions": {
    "price":        {"base": 0, "down": 0, "up": 0, "source_ref": null, "rationale": ""},
    "var_cost":     {...}, "capacity": {...}, "util_y1": {...}, "util_step": {...},
    "fixed_opex":   {...}, "price_growth": {...}, "nwc_pct": {...}, "capex": {...}
  }
}
النسب المئوية تُكتب كسور عشرية (0.55 وليس 55). احذف أي مفتاح لا تستطيع تقديره بمنطق سليم.
اجعل product_mix قائمة فارغة إن كان للمشروع منتج واحد."""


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
        if client_figures and str(ref).strip().lower() == "client":
            confidence = "High"
            source = f"مدخل العميل: {client_figures[:200]}" + (f" | {rationale}" if rationale else "")
        elif src_idx is not None and 1 <= src_idx <= len(findings):
            f = findings[src_idx - 1]
            # ملف رفعه العميل عن مشروعه بيانات مقدّمة منه: تُعتمد بثقة مرتفعة كمدخلاته المباشرة
            confidence = "High" if f.get("official") or f.get("client") else "Medium"
            source = f"[{src_idx}] {f.get('title', '')[:80]}" + (f" — {f['url']}" if f.get("url") else "")
            if rationale:
                source += f" | {rationale}"
        else:
            if ref not in (None, "", "null"):
                warnings.append(f"{spec['label']}: أُحيل لمصدر غير موجود ({ref})، فعومل كتقدير تحليلي.")
            confidence = "Low"
            source = f"تقدير تحليلي (بلا مصدر منشور): {rationale or 'معايير القطاع'}"

        ov: Dict[str, Any] = {"base": base, "down": down, "up": up, "source": source, "confidence": confidence}
        if key in ("price", "var_cost", "capacity"):
            ov["unit"] = {"price": f"USD/{unit}", "var_cost": f"USD/{unit}", "capacity": f"{unit}/سنة"}[key]
        out[key] = ov

    # مزيج المنتجات: السعر والتكلفة المرجحان يُحسبان هنا بقاعدة ثابتة ويحلان محل قيمتي النموذج اللغوي
    mix, mix_warn = parse_product_mix(data.get("product_mix"), findings)
    warnings += mix_warn
    if mix:
        _apply_mix(out, mix, unit)

    # فحوص الاتساق بين الفرضيات
    if "price" in out and "var_cost" in out and out["var_cost"]["base"] >= out["price"]["base"]:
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
        items.append({"product": str(it["product"]).strip()[:60], "share": share, "price": price, "var_cost": vc,
                      "ref": n, "official": bool(n and findings[n - 1].get("official")),
                      "rationale": str(it.get("rationale") or "").strip()[:200]})
    if len(items) < 2:
        return [], warns
    total = sum(i["share"] for i in items)
    if abs(total - 1) > 0.02:
        warns.append(f"مزيج المنتجات: مجموع الحصص {total:.0%}، فأُعيد توزيعها نسبياً لتجمع 100%.")
    for i in items:
        i["share"] = i["share"] / total
    return items, warns


def _apply_mix(out: Dict[str, Dict[str, Any]], mix: List[Dict[str, Any]], unit: str) -> None:
    """يحل السعر والتكلفة المرجحان من المزيج محل قيمتي النموذج، مع الإبقاء على نسب السيناريوهات."""
    price = sum(i["share"] * i["price"] for i in mix)
    vc = sum(i["share"] * i["var_cost"] for i in mix)
    sourced = sum(i["share"] for i in mix if i["ref"])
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
            data = ask_json(self.gateway, prompt=prompt, system_prompt=SYSTEM_PROMPT, tracker=tracker)
        except Exception as exc:  # noqa: BLE001
            logger.error("فشل استخراج الفرضيات: %s", exc)
            return {}, [f"تعذّر استخراج الفرضيات التشغيلية من البحث ({type(exc).__name__})."], "وحدة"
        return validate_assumptions(data, findings, capex_usd, client_figures)


def _tag(f: Dict[str, Any]) -> str:
    return "(رسمي) " if f.get("official") else ("(ملف من العميل) " if f.get("client") else "")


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
) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """يجمع فرضيات الدولة الرسمية وفرضيات المشروع المستخرجة من البحث في overrides واحد."""
    overrides, notes = macro_overrides(location, project_idea, industry)
    if findings or client_figures:
        ext = extractor or AssumptionExtractor()
        kw = {"context": context} if context else {}
        project_ov, warns, _unit = ext.extract(project_idea, location, capex_usd, findings, tracker,
                                               client_figures=client_figures, **kw)
        overrides.update(project_ov)
        notes += warns
    else:
        notes.append("لا توجد نتائج بحث، فبقيت الفرضيات التشغيلية افتراضية بثقة Low.")
    return overrides, notes
