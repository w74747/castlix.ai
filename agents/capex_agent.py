"""
capex_agent.py — وكيل تقدير رأس المال من أسعار السوق الفعلية (بنداً بنداً).

بدلاً من رقم واحد لرأس المال يُستنتج من مقتطفات عامة، يبني الوكيل قائمة بنود الاستثمار ويسعّر كل بند
من بحث ويب مخصص له:
  1. قائمة البنود: نموذج لغوي يحدد ما يحتاجه المشروع فعلاً بحجمه المفترض: المعدات وخطوط الإنتاج،
     الإنشاء والتجهيز (بالمتر المربع)، الأرض أو الإيجار، المركبات، الأثاث والتقنية، التراخيص وما قبل التشغيل،
     مع كمية كل بند واستعلام بحث دقيق لسعره (بالإنجليزية للمعدات، وبلغة البلد للإنشاء والإيجار والرسوم).
  2. البحث: استعلام أو اثنان لكل بند عبر Tavily/Exa (مخزنة مؤقتاً)، وتُضاف النتائج إلى مقتطفات الملف المرقمة.
  3. التسعير: نموذج لغوي يستخرج سعر الوحدة (أدنى/أساس/أعلى بالدولار) من المقتطفات مع رقم المقتطف.
     ما لا يجد له سعراً منشوراً «غير متوفر» (وضع الصرامة): لا يُقدَّر ولا يُجمع، ويدخل قائمة طلب عروض الأسعار.
     أسعار المعدات تُجمع أيضاً من Google Shopping (SerpApi) ومواقع الموردين، ويُتحقق من السعر بمصدر ثانٍ إن وُجد.
  4. التجميع (دالة نقية مختبرة): إجمالي كل بند = الكمية × سعر الوحدة، ثم الرسوم الجمركية الفعلية على المعدات
     المستوردة من WITS حسب رمز HS لكل معدة (بدل نسبة ثابتة)، والشحن بند مسعّر مستقل، ثم احتياطي الطوارئ
     (افتراض هيكلي يحدده المستثمر). الإيجار: التأمين والمقدّم في رأس المال، والإيجار السنوي يدخل المصروفات الثابتة.
  5. التدقيق: كل سعر منسوب لمقتطف يُطابق بمصدره عبر agents/verifier، وغير المدعوم تُخفض ثقته.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import config
from utils import sourcing
from utils.country_data import GLOBAL_DOMAINS
from utils.trade_data import normalize_hs
from utils.llm_gateway import ask_json

logger = logging.getLogger("CastlixCapex")

CATEGORIES: Dict[str, str] = {
    "equipment": "المعدات وخطوط الإنتاج",
    "construction": "الإنشاء والتجهيز",
    "land": "الأرض",
    "rent": "الإيجار (تأمين ومقدّم)",
    "vehicles": "المركبات",
    "furniture_it": "الأثاث والتقنية",
    "preop": "التراخيص وما قبل التشغيل",
    "other": "أخرى",
}
LANDED_PCT = 0.15        # الوضع غير الصارم فقط: شحن وتخليص وتركيب للمعدات المستوردة بلا رمز HS أو رسوم منشورة
SUPPLIER_DOMAINS = ["alibaba.com", "made-in-china.com", "indiamart.com", "globalsources.com", "tradeindia.com"]
CONTINGENCY_PCT = 0.10   # احتياطي طوارئ على مجموع البنود
RENT_DEPOSIT_MONTHS = 3  # تأمين ومقدّم الإيجار إن لم يحدد النموذج غيره
MAX_ITEMS = 10
MAX_QUERIES = 16

ITEMS_PROMPT = """أنت مهندس تكاليف في بيت خبرة. حدد بنود الاستثمار الرأسمالي اللازمة لتأسيس المشروع بحجمه المذكور.
قواعد:
1. حدد حجماً تشغيلياً واقعياً واحداً للمشروع (scale) يتسق مع رأس المال إن ذُكر، أو مع أرقام العميل، أو مع منشأة صغيرة إلى متوسطة نموذجية في هذا القطاع.
2. من 5 إلى 10 بنود ملموسة يمكن تسعيرها من السوق، كل بند بكمية ووحدة: معدات بمواصفة (مثل: معصرة زيت لولبية 10 طن/يوم)،
   إنشاء أو تجهيز بالمتر المربع، أرض بالمتر المربع إن كان الشراء هو المعتاد، أو إيجار شهري للمساحة المطلوبة (category = rent
   والكمية = عدد أشهر التأمين والمقدّم، والوحدة "شهر")، مركبات، أثاث وتقنية، رسوم تراخيص وتسجيل.
3. لا تضع رأس المال العامل ولا المخزون ولا الرواتب ضمن البنود.
4. لكل بند استعلام بحث بالإنجليزية query_en يستهدف صفحة فيها سعر (كتالوج مورد، Alibaba، تقرير تكلفة إنشاء للمتر المربع، إعلانات إيجار)،
   واستعلام query_local بلغة البلد للبنود المحلية (الإنشاء، الأرض، الإيجار، الرسوم) مع اسم المدينة.
5. imported = true للمعدات التي تُستورد عادةً إلى البلد، مع hs = رمز النظام المنسق من 6 أرقام للمعدة (مثل 847920 لآلات
   استخلاص الزيوت) لحساب الرسوم الجمركية الفعلية.
6. إن وُجدت معدات مستوردة فأضف بنداً مستقلاً category = "other" باسم «شحن وتأمين المعدات المستوردة» بوحدة "حاوية"
   وعدد الحاويات، واستعلام query_en عن سعر شحن حاوية 40 قدماً من بلد المورد المرجح إلى أقرب ميناء للمشروع.
أجب بـ JSON فقط:
{"scale": "وصف الحجم المفترض بجملة، مثل: طاقة 10 طن بذور يومياً، 300 يوم تشغيل",
 "area_m2": 0,
 "items": [{"id": "e1", "category": "equipment|construction|land|rent|vehicles|furniture_it|preop|other",
            "name": "اسم البند بالعربية", "spec": "المواصفة المختصرة", "qty": 1, "unit": "وحدة|م2|شهر|مركبة",
            "imported": false, "hs": "", "query_en": "...", "query_local": "..."}]}"""

PRICE_PROMPT = """أنت محلل مشتريات. لكل بند أدناه استخرج سعر الوحدة بالدولار الأمريكي من المقتطفات المرقمة [n].
قواعد صارمة:
1. unit_price بالدولار لوحدة البند المذكورة (لكل م2 إن كانت الوحدة م2، وللشهر إن كانت شهر)، مع low و high من نطاق الأسعار في المقتطفات.
2. source_ref = رقم المقتطف الذي فيه السعر أو الذي اشتُق منه مباشرة، و quote = الجملة الأصلية من المقتطف التي فيها السعر
   منسوخة حرفياً. لا تنسب سعراً لمقتطف لا يحتويه.
3. حوّل العملات إلى دولار بأسعار الصرف المعطاة فقط (إن أُعطيت)، واذكر سعر التحويل وأي تحويل وحدة في rationale.
4. إن لم يوجد سعر للبند في المقتطفات فاجعل unit_price = null و source_ref = null، واشرح في rationale ما ينقص.
   لا تقدّر سعراً من معرفتك: البند يُكتب «غير متوفر» ويدخل قائمة طلب عروض الأسعار.
4-ب. إن ذكر مقتطف ثانٍ من موقع مختلف سعراً للبند نفسه بالمواصفة نفسها، فضع alt_ref = رقمه و alt_value = سعره بالدولار للوحدة.
4-ج. لا تأخذ سعراً من مقتطف موسوم «(قديم)» إن وُجد مقتطف أحدث للبند نفسه.
5. لا تجمع البنود ولا تضف احتياطياً أو شحناً: ذلك يُحسب لاحقاً.
أجب بـ JSON فقط: {"items": [{"id": "e1", "unit_price": 0, "low": 0, "high": 0, "source_ref": null, "quote": "",
                  "alt_ref": null, "alt_value": null, "rationale": ""}]}"""
_LEGACY_PRICE_RULE4 = ("4. إن لم يوجد سعر للبند في المقتطفات فقدّره من معرفتك بالسوق، واجعل source_ref = null "
                       "واشرح المنطق في rationale.")


def price_prompt() -> str:
    if config.STRICT_SOURCING:
        return PRICE_PROMPT
    a, b = PRICE_PROMPT.index("4. إن لم يوجد"), PRICE_PROMPT.index("4-ب.")
    return PRICE_PROMPT[:a] + _LEGACY_PRICE_RULE4 + "\n" + PRICE_PROMPT[b:]


@dataclass
class CapexItem:
    id: str
    category: str
    name: str
    qty: float
    unit: str
    unit_price: float = 0.0
    low: float = 0.0
    high: float = 0.0
    imported: bool = False
    spec: str = ""
    ref: Optional[int] = None          # رقم المقتطف في قائمة مقتطفات الملف
    source: str = ""
    confidence: str = "Low"
    kind: str = "item"                 # item | missing (غير متوفر، لا يُجمع) | landed | contingency
    hs: str = ""                       # رمز HS للمعدة المستوردة (للرسوم الجمركية)
    duty: Optional[float] = None       # معدل الرسوم الجمركية الفعلي (WITS) على البند
    evidence: Optional[Dict[str, Any]] = None
    cross: Optional[Dict[str, Any]] = None

    @property
    def total(self) -> float:
        return self.qty * self.unit_price

    @property
    def total_low(self) -> float:
        return self.qty * self.low

    @property
    def total_high(self) -> float:
        return self.qty * self.high


@dataclass
class CapexBreakdown:
    scale: str
    items: List[CapexItem]
    rent_monthly: float = 0.0
    rent_ref: Optional[int] = None
    landed_pct: float = LANDED_PCT
    contingency_pct: float = CONTINGENCY_PCT
    findings: List[Dict[str, Any]] = field(default_factory=list)   # المقتطفات الجديدة (تُلحق بمقتطفات الملف)
    notes: List[str] = field(default_factory=list)
    verify_rows: List[Dict[str, Any]] = field(default_factory=list)

    # ---- المجاميع ----
    def _lines(self) -> List[CapexItem]:
        return [i for i in self.items if i.kind == "item"]

    @property
    def imported_subtotal(self) -> Tuple[float, float, float]:
        eq = [i for i in self._lines() if i.imported]
        return sum(i.total for i in eq), sum(i.total_low for i in eq), sum(i.total_high for i in eq)

    def _rate(self, i: CapexItem) -> float:
        """معدل تكلفة الوصول على بند مستورد: الرسوم الجمركية الفعلية إن وُجدت، وإلا صفر في وضع الصرامة
        (الرسوم «غير متوفرة» وتُذكر)، أو النسبة المعيارية في الوضع غير الصارم."""
        if i.duty is not None:
            return i.duty
        return 0.0 if config.STRICT_SOURCING else self.landed_pct

    def landed_totals(self) -> Tuple[float, float, float]:
        eq = [i for i in self._lines() if i.imported]
        return (sum(i.total * self._rate(i) for i in eq), sum(i.total_low * self._rate(i) for i in eq),
                sum(i.total_high * self._rate(i) for i in eq))

    def effective_landed_pct(self) -> float:
        imp = self.imported_subtotal[0]
        return self.landed_totals()[0] / imp if imp > 0 else 0.0

    def totals(self) -> Dict[str, float]:
        """base/low/high: low = أرخص الأسعار (السيناريو المتفائل)، high = أغلاها (المتشائم)."""
        lines = self._lines()
        sub = sum(i.total for i in lines)
        sub_lo = sum(i.total_low for i in lines)
        sub_hi = sum(i.total_high for i in lines)
        landed = self.landed_totals()
        pre = (sub + landed[0], sub_lo + landed[1], sub_hi + landed[2])
        cont = tuple(x * self.contingency_pct for x in pre)
        return {
            "subtotal": sub, "landed": landed[0], "contingency": cont[0],
            "base": pre[0] + cont[0], "low": pre[1] + cont[1], "high": pre[2] + cont[2],
            "rent_annual": self.rent_monthly * 12,
        }

    def missing_items(self) -> List[CapexItem]:
        return [i for i in self.items if i.kind == "missing"]

    def rfq(self) -> List[Dict[str, Any]]:
        """قائمة طلب عروض الأسعار: المعدات والمركبات والتجهيزات، وكل بند سعره «غير متوفر».
        عروض الموردين التي يرفعها العميل تحل محل الأسعار المنشورة في الإصدار التالي."""
        out = []
        for i in self.items:
            if i.kind not in ("item", "missing"):
                continue
            if i.kind == "missing" or i.category in ("equipment", "vehicles", "furniture_it"):
                out.append({"id": i.id, "name": i.name, "spec": i.spec, "qty": i.qty, "unit": i.unit,
                            "hs": i.hs, "reason": "السعر غير متوفر" if i.kind == "missing" else "تأكيد السعر المنشور"})
        return out

    def sourced_share(self) -> float:
        """حصة قيمة البنود المسعّرة من مصدر منشور (ثقة متوسطة أو أعلى) من مجموع البنود."""
        lines = self._lines()
        sub = sum(i.total for i in lines)
        if sub <= 0:
            return 0.0
        return sum(i.total for i in lines if i.confidence in ("High", "Medium")) / sub

    def override(self) -> Dict[str, Any]:
        """فرضية رأس المال المحسوبة من البنود، بصيغة overrides للنموذج المالي."""
        t = self.totals()
        share = self.sourced_share()
        conf = "Medium" if share >= 0.6 and not self.missing_items() else "Low"
        n = len(self._lines())
        src = (f"مجموع {n} بنداً مسعّراً من أسعار السوق ({share:.0%} من القيمة بأسعار منشورة)، "
               f"شاملاً الرسوم الجمركية على المعدات المستوردة واحتياطي طوارئ {self.contingency_pct:.0%}. "
               "التفصيل في ورقة CapEx وفي فصل البيانات المالية.")
        if self.missing_items():
            src += (f" لا يشمل {len(self.missing_items())} بنود سعرها غير متوفر: "
                    + "، ".join(i.name for i in self.missing_items()) + ".")
        return {"base": t["base"], "down": max(t["high"], t["base"]), "up": min(t["low"], t["base"]),
                "source": src, "confidence": conf}

    def rows(self) -> List[CapexItem]:
        """البنود مع سطري الرسوم والطوارئ، بالترتيب الذي يُعرض في الإكسيل وملف PDF."""
        t = self.totals()
        imp, imp_lo, imp_hi = self.imported_subtotal
        out = list(self._lines())
        if imp > 0:
            eq = [i for i in self._lines() if i.imported]
            with_duty = [i for i in eq if i.duty is not None]
            parts = [f"{i.name}: {i.duty:.1%} (HS {i.hs})" for i in with_duty]
            no_duty = [i.name for i in eq if i.duty is None]
            if with_duty:
                src = "الرسوم الجمركية الفعلية من WITS/TRAINS (البنك الدولي): " + "؛ ".join(parts)
                if no_duty:
                    src += (f". {sourcing.MISSING} لـ: " + "، ".join(no_duty)
                            if config.STRICT_SOURCING else f". بنسبة معيارية {self.landed_pct:.0%} لـ: " + "، ".join(no_duty))
                conf = "High" if not no_duty else "Low"
                name = "الرسوم الجمركية على المعدات المستوردة"
            elif config.STRICT_SOURCING:
                src = (f"{sourcing.MISSING}: لا رمز HS أو رسوم منشورة للمعدات المستوردة؛ لم تُحتسب الرسوم. "
                       "الشحن بند مستقل إن وُجد له سعر")
                conf, name = "Low", "الرسوم الجمركية على المعدات المستوردة"
            else:
                src = "تقدير معياري (بلا مصدر منشور): نسبة شائعة لتكلفة الوصول والتركيب"
                conf, name = "Low", "شحن وتأمين وتخليص وتركيب المعدات المستوردة"
            out.append(CapexItem("landed", "other", name, self.effective_landed_pct(),
                                 "% من المعدات المستوردة", imp, imp_lo, imp_hi,
                                 source=src, confidence=conf, kind="landed"))
        pre = t["subtotal"] + t["landed"]
        lt = self.landed_totals()
        lo = sum(i.total_low for i in self._lines()) + lt[1]
        hi = sum(i.total_high for i in self._lines()) + lt[2]
        out.append(CapexItem("contingency", "other", "احتياطي طوارئ", self.contingency_pct, "% من البنود",
                             pre, lo, hi,
                             source="افتراض هيكلي يحدده المستثمر: احتياطي للبنود غير المتوقعة، عدّله في ورقة CapEx",
                             confidence="Policy", kind="contingency"))
        out += self.missing_items()
        return out

    def to_dict(self) -> Dict[str, Any]:
        t = self.totals()
        return {
            "scale": self.scale,
            "items": [dict(asdict(i), total=i.total, total_low=i.total_low, total_high=i.total_high,
                           category_ar=CATEGORIES.get(i.category, i.category)) for i in self.rows()],
            "totals": t, "sourced_share": self.sourced_share(), "rent_monthly": self.rent_monthly,
            "rent_ref": self.rent_ref, "landed_pct": self.effective_landed_pct(), "contingency_pct": self.contingency_pct,
            "rfq": self.rfq(), "missing": [i.name for i in self.missing_items()],
        }

    def context_for_assumptions(self) -> str:
        """نص يُعطى لمستخرج الفرضيات كي تتسق الطاقة والمصروفات الثابتة مع تقدير رأس المال."""
        t = self.totals()
        lines = [f"تقدير رأس المال بنداً بنداً من أسعار السوق: {t['base']:,.0f} دولار، على أساس الحجم: {self.scale}."]
        if self.rent_monthly > 0:
            ref = f" [{self.rent_ref}]" if self.rent_ref else ""
            lines.append(f"الإيجار الشهري للمقر {self.rent_monthly:,.0f} دولار{ref}، أي {t['rent_annual']:,.0f} دولار سنوياً: "
                         "يجب أن تشمله fixed_opex.")
        if self.missing_items():
            lines.append("بنود سعرها غير متوفر ولم تُجمع: " + "، ".join(i.name for i in self.missing_items()) + ".")
        lines.append("اجعل capacity متسقة مع هذا الحجم، ولا تقدّر capex (يُحسب من البنود).")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# دوال نقية (مختبرة)
# ---------------------------------------------------------------------------
def _parse_json(raw: str) -> Dict[str, Any]:
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    return json.loads(m.group(0) if m else raw)


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if f == f and f >= 0 else None
    except (TypeError, ValueError):
        return None


def parse_items(data: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
    """ينقّي قائمة البنود من النموذج اللغوي: يرفض البنود بلا اسم أو بكمية غير صالحة."""
    scale = str(data.get("scale") or "").strip()[:200]
    out: List[Dict[str, Any]] = []
    seen = set()
    for i, it in enumerate(data.get("items") or []):
        if not isinstance(it, dict) or not str(it.get("name") or "").strip():
            continue
        qty = _num(it.get("qty"))
        if not qty:
            continue
        cat = str(it.get("category") or "other").strip()
        cat = cat if cat in CATEGORIES else "other"
        iid = re.sub(r"[^\w-]", "", str(it.get("id") or f"i{i + 1}"))[:12] or f"i{i + 1}"
        while iid in seen:
            iid += "x"
        seen.add(iid)
        if cat == "rent" and qty > 24:
            qty = RENT_DEPOSIT_MONTHS   # الكمية في الإيجار أشهر التأمين والمقدّم، لا المساحة
        out.append({
            "id": iid, "category": cat, "name": str(it["name"]).strip()[:80],
            "spec": str(it.get("spec") or "").strip()[:120], "qty": qty,
            "unit": str(it.get("unit") or ("شهر" if cat == "rent" else "وحدة")).strip()[:20],
            "imported": bool(it.get("imported")) and cat in ("equipment", "vehicles", "furniture_it"),
            "hs": (normalize_hs([it.get("hs")]) or [""])[0] if it.get("hs") else "",
            "query_en": str(it.get("query_en") or "").strip()[:200],
            "query_local": str(it.get("query_local") or "").strip()[:200],
        })
        if len(out) >= MAX_ITEMS:
            break
    return scale, out


def price_items(
    items: List[Dict[str, Any]],
    priced: Dict[str, Any],
    findings: List[Dict[str, Any]],
    scale: str = "",
) -> CapexBreakdown:
    """يدمج البنود بأسعارها ويتحقق منها: سعر غير صالح يُستبعد البند، وإحالة غير موجودة تصبح تقديراً منخفض الثقة.

    findings = قائمة مقتطفات الملف كاملة (الإحالة [n] رقم في هذه القائمة).
    """
    by_id = {str(p.get("id")): p for p in (priced.get("items") or []) if isinstance(p, dict)}
    notes: List[str] = []
    out: List[CapexItem] = []
    rent_monthly, rent_ref = 0.0, None
    for it in items:
        p = by_id.get(it["id"])
        base = _num((p or {}).get("unit_price"))
        ref = (p or {}).get("source_ref")
        n = sourcing.ref_index(ref, len(findings))
        rationale = str((p or {}).get("rationale") or "").strip()[:240]
        if n and not findings[n - 1].get("client") and not sourcing.price_fresh(findings[n - 1]):
            notes.append(f"رأس المال: مصدر سعر «{it['name']}» [{n}] أقدم من {config.PRICE_MAX_AGE_YEARS} سنتين، فلم يُعتمد.")
            n = None
        if not p or not base or (config.STRICT_SOURCING and n is None):
            if config.STRICT_SOURCING:
                if ref not in (None, "", "null") and n is None and base:
                    notes.append(f"رأس المال: سعر «{it['name']}» أُحيل لمصدر غير موجود أو قديم ({ref}).")
                notes.append(f"رأس المال: سعر «{it['name']}» {sourcing.MISSING}، فلم يُجمع؛ أُضيف لقائمة طلب عروض الأسعار.")
                out.append(CapexItem(it["id"], it["category"], it["name"], it["qty"], it["unit"], 0.0, 0.0, 0.0,
                                     it.get("imported", False), it.get("spec", ""), None,
                                     f"{sourcing.MISSING}: لا سعر منشور؛ يتطلب عرض سعر من مورد"
                                     + (f" ({rationale})" if rationale else ""), "Low", kind="missing",
                                     hs=it.get("hs", "")))
            else:
                notes.append(f"رأس المال: تعذّر تسعير «{it['name']}» فلم يُدرج؛ يتطلب عرض سعر من مورد.")
            continue
        lo, hi = _num(p.get("low")) or base, _num(p.get("high")) or base
        lo, hi = min(lo, base), max(hi, base)
        if hi > base * 5 or lo < base / 5:   # نطاق غير معقول: نعتمد ±20%
            lo, hi = base * 0.8, base * 1.2
        ev, cross = None, None
        if n is not None:
            f = findings[n - 1]
            conf = "High" if f.get("official") or f.get("client") else "Medium"
            if sourcing.is_social(f) and not f.get("client"):
                conf = "Low"
            src = f"[{n}] {str(f.get('title', ''))[:70]}" + (f" | {rationale}" if rationale else "")
            quote = str(p.get("quote") or "").strip()
            if not (quote and sourcing.quote_in(quote, f.get("content") or "")):
                quote = sourcing.find_quote(base, f.get("content") or "") or ""
            ev = sourcing.evidence(f, quote)
            src += f" | {sourcing.evidence_text(ev)}"
            alt, alt_v = sourcing.ref_index(p.get("alt_ref"), len(findings)), _num(p.get("alt_value"))
            if alt and alt != n and alt_v and sourcing.independent(f, findings[alt - 1]):
                from agents.verifier import literal_match
                if literal_match(alt_v, findings[alt - 1].get("content") or ""):
                    status, gap = sourcing.cross_check(base, alt_v)
                    cross = {"ref": alt, "value": alt_v, "status": status, "gap": gap}
                    if status == "agree":
                        conf = "High" if conf == "Medium" else conf
                        src += f" | تحقق متقاطع: يؤكده [{alt}] بفرق {gap:.0%}"
                    else:
                        conf = "Medium" if conf == "High" and not f.get("client") else conf
                        lo, hi = min(lo, alt_v), max(hi, alt_v)
                        src += f" | تحقق متقاطع: [{alt}] يذكر {alt_v:,.0f} بفرق {gap:.0%}، فوُسّع النطاق"
        else:
            if ref not in (None, "", "null"):
                notes.append(f"رأس المال: سعر «{it['name']}» أُحيل لمصدر غير موجود ({ref})، فعومل كتقدير.")
            n, conf = None, "Low"
            src = f"تقدير تحليلي (بلا سعر منشور): {rationale or 'معايير السوق'}"
        ci = CapexItem(it["id"], it["category"], it["name"], it["qty"], it["unit"], base, lo, hi,
                       it.get("imported", False), it.get("spec", ""), n, src, conf,
                       hs=it.get("hs", ""), evidence=ev, cross=cross)
        out.append(ci)
        if it["category"] == "rent":
            rent_monthly, rent_ref = base, n
    return CapexBreakdown(scale=scale, items=out, rent_monthly=rent_monthly, rent_ref=rent_ref, notes=notes)


def apply_rent_to_opex(overrides: Dict[str, Dict[str, Any]], bd: Optional[CapexBreakdown]) -> List[str]:
    """يضمن أن المصروفات الثابتة لا تقل عن الإيجار السنوي المسعّر من السوق."""
    if not bd or bd.rent_monthly <= 0:
        return []
    rent = bd.totals()["rent_annual"]
    fx = overrides.get("fixed_opex")
    if not fx or float(fx.get("base") or 0) >= rent:
        return []
    old = float(fx["base"])
    for k in ("base", "down", "up"):
        if fx.get(k) is not None:
            fx[k] = float(fx[k]) + rent
    fx["source"] = f"{fx.get('source', '')} | أضيف الإيجار السنوي المسعّر من السوق {rent:,.0f} دولار"
    return [f"المصروفات الثابتة ({old:,.0f} دولار) كانت أقل من الإيجار السنوي المسعّر ({rent:,.0f} دولار)، فأضيف إليها."]


# ---------------------------------------------------------------------------
# الوكيل
# ---------------------------------------------------------------------------
class CapexEstimator:
    def __init__(self, gateway=None, market=None):
        if gateway is None:
            from utils.llm_gateway import LLMGateway
            gateway = LLMGateway()
        self.gateway = gateway
        if market is None:
            from agents.market import MarketResearchAgent
            market = MarketResearchAgent()
        self.market = market

    def _queries(self, items: List[Dict[str, Any]]) -> List[Tuple[str, str, Optional[List[str]]]]:
        """(معرّف البند، الاستعلام، النطاقات): الإنجليزية لكل بند، ثم مواقع الموردين للمعدات، والمحلية للبنود
        المحلية، بحد أقصى MAX_QUERIES."""
        local_cats = {"construction", "land", "rent", "preop"}
        qs: List[Tuple[str, str, Optional[List[str]]]] = []
        for it in items:
            if it["query_en"]:
                qs.append((it["id"], it["query_en"], None))
        for it in items:
            if it["query_local"] and (it["category"] in local_cats or not it["query_en"]):
                qs.append((it["id"], it["query_local"], None))
        for it in items:
            if it["category"] == "equipment" and it["query_en"]:
                qs.append((it["id"], f"{it['query_en']} FOB", SUPPLIER_DOMAINS))
        return qs[:MAX_QUERIES]

    @staticmethod
    def apply_duties(bd: "CapexBreakdown", location: str) -> None:
        """الرسوم الجمركية الفعلية (WITS، معدل MFN) في بلد المشروع على كل معدة مستوردة لها رمز HS."""
        from utils.country_data import resolve_country
        from utils.tariff_data import mfn_tariff, wits_reporter
        from utils.trade_data import M49
        c = resolve_country(location) or {}
        if c.get("iso3") not in M49:
            return
        rep = wits_reporter(M49[c["iso3"]])
        for it in bd._lines():
            if not it.imported or not it.hs:
                continue
            try:
                got = mfn_tariff(rep, it.hs)
            except Exception as exc:  # noqa: BLE001
                logger.warning("WITS: تعذر جلب رسوم %s: %s", it.hs, exc)
                got = None
            if got:
                it.duty = got[0] / 100.0
                bd.notes.append(f"رأس المال: الرسوم الجمركية على «{it.name}» (HS {it.hs}) في {c.get('name_ar', '')} "
                                f"{got[0]:.1f}% ({got[1]}) من WITS/TRAINS.")

    def estimate(
        self,
        project_idea: str,
        location: str,
        capital_text: str,
        existing: List[Dict[str, Any]],
        tracker=None,
        known_figures: str = "",
        plan: Optional[Dict[str, Any]] = None,
    ) -> Optional[CapexBreakdown]:
        plan = plan or {}
        try:
            data = ask_json(
                self.gateway,
                prompt=(f"المشروع: {project_idea}\nالموقع: {location}\nرأس المال المذكور: {capital_text or 'غير محدد'}\n"
                        f"نموذج العمل: {plan.get('business_model', '')}\nأرقام العميل: {known_figures or 'لا يوجد'}"),
                system_prompt=ITEMS_PROMPT, tracker=tracker)
            scale, items = parse_items(data)
        except Exception as exc:  # noqa: BLE001
            logger.error("تعذر تحديد بنود رأس المال: %s", exc)
            return None
        if not items:
            return None

        # بحث مخصص لسعر كل بند؛ النتائج الجديدة تُرقّم بعد مقتطفات الملف الحالية
        seen = {f.get("url") for f in existing}
        new: List[Dict[str, Any]] = []
        per_item: Dict[str, List[int]] = {it["id"]: [] for it in items}
        hits: List[Tuple[str, Dict[str, Any]]] = []
        for iid, q, domains in self._queries(items):
            try:
                res = self.market._execute_search(q, tracker=tracker, include_domains=domains,
                                                  fresh=True)["results"]
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر البحث عن سعر «%s»: %s", q[:40], exc)
                continue
            hits += [(iid, r) for r in res[:4]]
        # أسعار معدات معروضة فعلاً للبيع: Google Shopping عبر SerpApi (بحد أقصى SERPAPI_SHOPPING_MAX بنداً)
        shop = getattr(self.market, "shopping_prices", None)
        if shop:
            for it in [i for i in items if i["category"] in ("equipment", "vehicles") and i["query_en"]][
                    :config.SERPAPI_SHOPPING_MAX]:
                try:
                    hits += [(it["id"], r) for r in shop(it["query_en"], tracker)]
                except Exception as exc:  # noqa: BLE001
                    logger.warning("تعذر بحث التسوق عن «%s»: %s", it["query_en"][:40], exc)
        for iid, r in hits:
            if r["url"] in seen:
                n = next((i for i, f in enumerate(existing + new, 1) if f.get("url") == r["url"]), None)
                if n:
                    per_item[iid].append(n)
                continue
            seen.add(r["url"])
            host = r["url"].split("/")[2] if "://" in r["url"] else ""
            new.append({**r, "topic": r.get("topic") or "capex_prices",
                        "official": host.endswith(".gov") or ".gov." in host
                        or any(host.endswith(d) for d in GLOBAL_DOMAINS)})
            per_item[iid].append(len(existing) + len(new))
        all_f = list(existing) + new

        blocks = []
        for it in items:
            refs = list(dict.fromkeys(per_item[it["id"]]))[:6]
            snips = "\n".join(f"[{n}] {all_f[n - 1].get('title', '')} — {all_f[n - 1].get('url', '')}\n"
                              f"{(all_f[n - 1].get('content') or '')[:900]}" for n in refs) or "لا توجد مقتطفات لهذا البند."
            blocks.append(f"### البند {it['id']}: {it['name']} ({it['spec']}) — الكمية {it['qty']:g} {it['unit']}"
                          f"{' — مستورد' if it['imported'] else ''}\n{snips}")
        from utils import fx
        from utils.country_data import resolve_country
        fx_note = fx.rates_note([(resolve_country(location) or {}).get("iso3")], ("CNY", "EUR", "INR"))
        try:
            priced = ask_json(
                self.gateway,
                prompt=(f"المشروع: {project_idea}\nالموقع: {location}\nالحجم: {scale}\n"
                        + (f"{fx_note}\n" if fx_note else "") + "\n" + "\n\n".join(blocks)),
                system_prompt=price_prompt(), tracker=tracker)
        except Exception as exc:  # noqa: BLE001
            logger.error("تعذر تسعير بنود رأس المال: %s", exc)
            return None
        bd = price_items(items, priced, all_f, scale)
        bd.findings = new
        if not bd._lines():
            return None
        self.apply_duties(bd, location)
        if bd.rfq():
            bd.notes.append(f"قائمة طلب عروض الأسعار: {len(bd.rfq())} بنود (المعدات وما سعره غير متوفر) في ورقة CapEx؛ "
                            "أرسل عروض الموردين ملفاتٍ لتحل محل الأسعار المنشورة.")
        self._verify(bd, all_f, tracker)
        return bd

    def _verify(self, bd: CapexBreakdown, findings: List[Dict[str, Any]], tracker) -> None:
        """يطابق سعر كل بند بمقتطفه عبر وكيل التدقيق، ويخفض ثقة غير المدعوم."""
        from agents.verifier import verify_overrides
        pseudo = {f"capex:{i.id}": {"base": i.unit_price, "source": i.source, "unit": f"USD/{i.unit}"}
                  for i in bd._lines() if i.ref}
        if not pseudo:
            return
        try:
            _, _, rep = verify_overrides(pseudo, findings, tracker, self.gateway)
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر تدقيق أسعار رأس المال: %s", exc)
            return
        names = {f"capex:{i.id}": i for i in bd._lines()}
        for row in rep.rows:
            item = names.get(row["id"])
            if not item:
                continue
            row["label"] = f"رأس المال: {item.name} (سعر الوحدة)"
            if row["status"] == "unsupported":
                item.confidence = "Low"
                item.source += f" | ⚠ التدقيق: المقتطف [{row['ref']}] لا يدعم السعر"
                bd.notes.append(f"التدقيق: سعر «{item.name}» لا يدعمه مقتطفه [{row['ref']}]؛ خُفضت ثقته إلى منخفضة.")
            bd.verify_rows.append(row)


def estimate_capex(project_idea: str, location: str, capital_text: str, existing: List[Dict[str, Any]],
                   tracker=None, known_figures: str = "", plan: Optional[Dict[str, Any]] = None
                   ) -> Optional[CapexBreakdown]:
    """واجهة مختصرة للبوت. لا تعمل بلا محرك بحث أو نموذج لغوي."""
    if not (config.TAVILY_API_KEY or config.EXA_API_KEY):
        return None
    est = CapexEstimator()
    if not est.gateway.available_any():
        return None
    return est.estimate(project_idea, location, capital_text, existing, tracker, known_figures, plan)
