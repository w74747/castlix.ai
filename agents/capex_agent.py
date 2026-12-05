"""
capex_agent.py — وكيل تقدير رأس المال من أسعار السوق الفعلية (بنداً بنداً).

بدلاً من رقم واحد لرأس المال يُستنتج من مقتطفات عامة، يبني الوكيل قائمة بنود الاستثمار ويسعّر كل بند
من بحث ويب مخصص له:
  1. قائمة البنود: نموذج لغوي يحدد ما يحتاجه المشروع فعلاً بحجمه المفترض: المعدات وخطوط الإنتاج،
     الإنشاء والتجهيز (بالمتر المربع)، الأرض أو الإيجار، المركبات، الأثاث والتقنية، التراخيص وما قبل التشغيل،
     مع كمية كل بند واستعلام بحث دقيق لسعره (بالإنجليزية للمعدات، وبلغة البلد للإنشاء والإيجار والرسوم).
  2. البحث: استعلام أو اثنان لكل بند عبر Tavily/Exa (مخزنة مؤقتاً)، وتُضاف النتائج إلى مقتطفات الملف المرقمة.
  3. التسعير: نموذج لغوي يستخرج سعر الوحدة (أدنى/أساس/أعلى بالدولار) من المقتطفات مع رقم المقتطف.
     ما لا يجد له سعراً منشوراً يُقدَّر تحليلياً ويوسم بثقة منخفضة صراحة.
  4. التجميع (دالة نقية مختبرة): إجمالي كل بند = الكمية × سعر الوحدة، ثم الشحن والتخليص والتركيب للمعدات
     المستوردة، ثم احتياطي الطوارئ. الإيجار: التأمين والمقدّم في رأس المال، والإيجار السنوي يدخل المصروفات الثابتة.
  5. التدقيق: كل سعر منسوب لمقتطف يُطابق بمصدره عبر agents/verifier، وغير المدعوم تُخفض ثقته.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import config
from utils.country_data import GLOBAL_DOMAINS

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
LANDED_PCT = 0.15        # شحن وتأمين وتخليص وتركيب للمعدات المستوردة (تقدير معياري)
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
5. imported = true للمعدات التي تُستورد عادةً إلى البلد.
أجب بـ JSON فقط:
{"scale": "وصف الحجم المفترض بجملة، مثل: طاقة 10 طن بذور يومياً، 300 يوم تشغيل",
 "area_m2": 0,
 "items": [{"id": "e1", "category": "equipment|construction|land|rent|vehicles|furniture_it|preop|other",
            "name": "اسم البند بالعربية", "spec": "المواصفة المختصرة", "qty": 1, "unit": "وحدة|م2|شهر|مركبة",
            "imported": false, "query_en": "...", "query_local": "..."}]}"""

PRICE_PROMPT = """أنت محلل مشتريات. لكل بند أدناه استخرج سعر الوحدة بالدولار الأمريكي من المقتطفات المرقمة [n].
قواعد صارمة:
1. unit_price بالدولار لوحدة البند المذكورة (لكل م2 إن كانت الوحدة م2، وللشهر إن كانت شهر)، مع low و high من نطاق الأسعار في المقتطفات.
2. source_ref = رقم المقتطف الذي فيه السعر أو الذي اشتُق منه مباشرة. لا تنسب سعراً لمقتطف لا يحتويه.
3. حوّل العملات إلى دولار واذكر سعر التحويل وأي تحويل وحدة في rationale (مثل: 45,000 درهم للآلة ÷ 3.6725).
4. إن لم يوجد سعر للبند في المقتطفات فقدّره من معرفتك بالسوق، واجعل source_ref = null واشرح المنطق في rationale.
5. لا تجمع البنود ولا تضف احتياطياً أو شحناً: ذلك يُحسب لاحقاً.
أجب بـ JSON فقط: {"items": [{"id": "e1", "unit_price": 0, "low": 0, "high": 0, "source_ref": null, "rationale": ""}]}"""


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
    kind: str = "item"                 # item | landed | contingency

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

    def totals(self) -> Dict[str, float]:
        """base/low/high: low = أرخص الأسعار (السيناريو المتفائل)، high = أغلاها (المتشائم)."""
        lines = self._lines()
        sub = sum(i.total for i in lines)
        sub_lo = sum(i.total_low for i in lines)
        sub_hi = sum(i.total_high for i in lines)
        imp, imp_lo, imp_hi = self.imported_subtotal
        landed = (imp * self.landed_pct, imp_lo * self.landed_pct, imp_hi * self.landed_pct)
        pre = (sub + landed[0], sub_lo + landed[1], sub_hi + landed[2])
        cont = tuple(x * self.contingency_pct for x in pre)
        return {
            "subtotal": sub, "landed": landed[0], "contingency": cont[0],
            "base": pre[0] + cont[0], "low": pre[1] + cont[1], "high": pre[2] + cont[2],
            "rent_annual": self.rent_monthly * 12,
        }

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
        conf = "Medium" if share >= 0.6 else "Low"
        n = len(self._lines())
        src = (f"مجموع {n} بنداً مسعّراً من أسعار السوق ({share:.0%} من القيمة بأسعار منشورة)، "
               f"شاملاً شحن وتركيب المعدات المستوردة {self.landed_pct:.0%} واحتياطي طوارئ {self.contingency_pct:.0%}. "
               "التفصيل في ورقة CapEx وفي فصل البيانات المالية.")
        return {"base": t["base"], "down": max(t["high"], t["base"]), "up": min(t["low"], t["base"]),
                "source": src, "confidence": conf}

    def rows(self) -> List[CapexItem]:
        """البنود مع سطري الشحن والطوارئ، بالترتيب الذي يُعرض في الإكسيل وملف PDF."""
        t = self.totals()
        imp, imp_lo, imp_hi = self.imported_subtotal
        out = list(self._lines())
        if imp > 0:
            out.append(CapexItem("landed", "other", "شحن وتأمين وتخليص وتركيب المعدات المستوردة", self.landed_pct,
                                 "% من المعدات المستوردة", imp, imp_lo, imp_hi,
                                 source="تقدير معياري (بلا مصدر منشور): نسبة شائعة لتكلفة الوصول والتركيب",
                                 confidence="Low", kind="landed"))
        pre = t["subtotal"] + t["landed"]
        lo = sum(i.total_low for i in self._lines()) + imp_lo * self.landed_pct
        hi = sum(i.total_high for i in self._lines()) + imp_hi * self.landed_pct
        out.append(CapexItem("contingency", "other", "احتياطي طوارئ", self.contingency_pct, "% من البنود",
                             pre, lo, hi, source="ممارسة معيارية في تقدير تكاليف المشاريع",
                             confidence="Low", kind="contingency"))
        return out

    def to_dict(self) -> Dict[str, Any]:
        t = self.totals()
        return {
            "scale": self.scale,
            "items": [dict(asdict(i), total=i.total, total_low=i.total_low, total_high=i.total_high,
                           category_ar=CATEGORIES.get(i.category, i.category)) for i in self.rows()],
            "totals": t, "sourced_share": self.sourced_share(), "rent_monthly": self.rent_monthly,
            "rent_ref": self.rent_ref, "landed_pct": self.landed_pct, "contingency_pct": self.contingency_pct,
        }

    def context_for_assumptions(self) -> str:
        """نص يُعطى لمستخرج الفرضيات كي تتسق الطاقة والمصروفات الثابتة مع تقدير رأس المال."""
        t = self.totals()
        lines = [f"تقدير رأس المال بنداً بنداً من أسعار السوق: {t['base']:,.0f} دولار، على أساس الحجم: {self.scale}."]
        if self.rent_monthly > 0:
            ref = f" [{self.rent_ref}]" if self.rent_ref else ""
            lines.append(f"الإيجار الشهري للمقر {self.rent_monthly:,.0f} دولار{ref}، أي {t['rent_annual']:,.0f} دولار سنوياً: "
                         "يجب أن تشمله fixed_opex.")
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
        if not p or not base:
            notes.append(f"رأس المال: تعذّر تسعير «{it['name']}» فلم يُدرج؛ يتطلب عرض سعر من مورد.")
            continue
        lo, hi = _num(p.get("low")) or base, _num(p.get("high")) or base
        lo, hi = min(lo, base), max(hi, base)
        if hi > base * 5 or lo < base / 5:   # نطاق غير معقول: نعتمد ±20%
            lo, hi = base * 0.8, base * 1.2
        ref = p.get("source_ref")
        n = int(ref) if isinstance(ref, (int, float)) or (isinstance(ref, str) and ref.strip().isdigit()) else None
        rationale = str(p.get("rationale") or "").strip()[:240]
        if n is not None and 1 <= n <= len(findings):
            f = findings[n - 1]
            conf = "High" if f.get("official") or f.get("client") else "Medium"
            src = f"[{n}] {str(f.get('title', ''))[:70]}" + (f" | {rationale}" if rationale else "")
        else:
            if ref not in (None, "", "null"):
                notes.append(f"رأس المال: سعر «{it['name']}» أُحيل لمصدر غير موجود ({ref})، فعومل كتقدير.")
            n, conf = None, "Low"
            src = f"تقدير تحليلي (بلا سعر منشور): {rationale or 'معايير السوق'}"
        ci = CapexItem(it["id"], it["category"], it["name"], it["qty"], it["unit"], base, lo, hi,
                       it.get("imported", False), it.get("spec", ""), n, src, conf)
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

    def _queries(self, items: List[Dict[str, Any]]) -> List[Tuple[str, str]]:
        """(معرّف البند، الاستعلام): الإنجليزية لكل بند، والمحلية للبنود المحلية، بحد أقصى MAX_QUERIES."""
        local_cats = {"construction", "land", "rent", "preop"}
        qs: List[Tuple[str, str]] = []
        for it in items:
            if it["query_en"]:
                qs.append((it["id"], it["query_en"]))
        for it in items:
            if it["query_local"] and (it["category"] in local_cats or not it["query_en"]):
                qs.append((it["id"], it["query_local"]))
        return qs[:MAX_QUERIES]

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
            raw = self.gateway.generate_with_failover(
                prompt=(f"المشروع: {project_idea}\nالموقع: {location}\nرأس المال المذكور: {capital_text or 'غير محدد'}\n"
                        f"نموذج العمل: {plan.get('business_model', '')}\nأرقام العميل: {known_figures or 'لا يوجد'}"),
                system_prompt=ITEMS_PROMPT, tracker=tracker)
            scale, items = parse_items(_parse_json(raw))
        except Exception as exc:  # noqa: BLE001
            logger.error("تعذر تحديد بنود رأس المال: %s", exc)
            return None
        if not items:
            return None

        # بحث مخصص لسعر كل بند؛ النتائج الجديدة تُرقّم بعد مقتطفات الملف الحالية
        seen = {f.get("url") for f in existing}
        new: List[Dict[str, Any]] = []
        per_item: Dict[str, List[int]] = {it["id"]: [] for it in items}
        for iid, q in self._queries(items):
            try:
                res = self.market._execute_search(q, tracker=tracker)["results"]
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر البحث عن سعر «%s»: %s", q[:40], exc)
                continue
            for r in res[:4]:
                if r["url"] in seen:
                    n = next((i for i, f in enumerate(existing + new, 1) if f.get("url") == r["url"]), None)
                    if n:
                        per_item[iid].append(n)
                    continue
                seen.add(r["url"])
                host = r["url"].split("/")[2] if "://" in r["url"] else ""
                new.append({**r, "topic": "capex_prices",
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
        try:
            raw = self.gateway.generate_with_failover(
                prompt=f"المشروع: {project_idea}\nالموقع: {location}\nالحجم: {scale}\n\n" + "\n\n".join(blocks),
                system_prompt=PRICE_PROMPT, tracker=tracker)
            priced = _parse_json(raw)
        except Exception as exc:  # noqa: BLE001
            logger.error("تعذر تسعير بنود رأس المال: %s", exc)
            return None
        bd = price_items(items, priced, all_f, scale)
        bd.findings = new
        if not bd._lines():
            return None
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
