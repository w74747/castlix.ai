"""
opportunity_scan.py — تقرير «استكشاف الفرص في دولة»: يحدد فرص المشاريع في أي دولة انطلاقاً من ثرواتها
ومواردها الطبيعية وموادها الخام المتاحة ومؤشراتها الاقتصادية، من مصادر رسمية قدر الإمكان.

التسلسل:
  1. ملف الدولة الرسمي (utils/country_profile): البنك الدولي، Comtrade، FAOSTAT، توقعات IMF.
     ومنه إشارات آلية: فجوات القيمة المضافة (خام يُصدَّر ومصنّعه يُستورد) وأكبر الواردات.
  2. بحث موجّه في مواقع الجهات الرسمية والدولية: USGS (المعادن)، EITI (الصناعات الاستخراجية)،
     IFC والبنك الدولي (تشخيص القطاع الخاص)، IMF (المادة الرابعة)، UNCTAD (سياسات الاستثمار)،
     IRENA (الطاقة المتجددة)، وجهة ترويج الاستثمار والخطة الوطنية للدولة.
  3. وكيل الفرص: قائمة طويلة من 8 إلى 12 فرصة، لكل منها درجات على خمسة معايير ودرجة مخاطر، مع إحالات.
  4. الترتيب بقاعدة ثابتة (أوزان معلنة)، والفرصة بلا دليل موثق تُخفَّض درجتها: النموذج يقترح ولا يرتب.
  5. كتّاب الفصول بالتوازي (الموارد، الاقتصاد والتجارة، الممكنات والقيود)، ثم الملخص التنفيذي.
     كل رقم بإحالة [n] إلى مقتطف موجود، والإحالات غير الموجودة تُحذف آلياً.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from agents.study_team import StudyTeam, check_citations
from utils.country_data import official_domains
from utils.country_profile import GAP_MIN_USD, fmt_value
from utils.llm_gateway import LLMGateway, ask_json

logger = logging.getLogger("CastlixOpportunityScan")

# المعيار ← (الوصف، الوزن). الأوزان معلنة في التقرير ومجموعها 1
CRITERIA: List[tuple] = [
    ("resource", "توفر المورد أو المادة الخام محلياً", 0.25),
    ("demand", "حجم الطلب المحلي أو التصديري", 0.25),
    ("value_gap", "فجوة قيمة مضافة أو إحلال واردات", 0.20),
    ("enablers", "جاهزية البنية التحتية والطاقة والعمالة", 0.15),
    ("policy", "الأولوية الحكومية والحوافز", 0.15),
]
RISK_PENALTY = 4.0          # كل درجة مخاطر فوق 3 تخصم 4 نقاط من 100
NO_EVIDENCE_CAP = 55.0      # فرصة بلا أي إحالة لا تتجاوز هذه الدرجة
MAX_OPPORTUNITIES = 12

SCAN_RULES = """قواعد إلزامية:
- اكتب بالعربية الفصحى بأسلوب بيوت الخبرة: كل فقرة تبدأ بالاستنتاج ثم الدليل.
- الحقيقة رقم أو معلومة وردت في مقتطف، وتتبعها إحالة لرقم المقتطف بين قوسين مربعين مثل [4]. لا تُحِل إلى رقم غير موجود.
- الاستنتاج تفسيرك أو ربطك بين الحقائق: ابدأ جملته بكلمة «استنتاج:» حرفياً، ولا يحمل رقماً جديداً لم يرد في المقتطفات.
- ما لا تجده في المقتطفات اكتب عنه «تعذّر التحقق» مع تحديد ما تعذّر التحقق منه. لا تملأ الفراغ برقم تقديري،
  ولا تخترع احتياطيات أو أسماء شركات أو جهات أو قوانين أو حوافز.
- المقتطفات الموسومة «(رسمي)» من جهات رسمية أو منظمات دولية: قدّمها على غيرها، وإن تعارض رقمان فاعرضهما وأشر للتعارض.
- المقتطفات الموسومة «⚠ بيانات قديمة (سنة)» أقدم من سنتين: اذكر سنة الرقم صراحة.
- هذا مسح أولي للفرص لا دراسة جدوى: لا تستخدم «مجدٍ» أو «نوصي بالاستثمار». الفرص «مرشحة للدراسة» وترتيبها يأتي من مصفوفة التقييم.
- التنسيق: فقرات قصيرة، و"### " للعناوين الفرعية، و"- " للنقاط. بلا جداول Markdown وبلا رموز تعبيرية."""

OPPORTUNITY_PROMPT = f"""أنت شريك في بيت خبرة استراتيجي (بمنهجية ماكنزي) تعدّ مسحاً لفرص المشاريع في دولة.
انطلق من ثروات الدولة ومواردها الطبيعية وموادها الخام المتاحة (معادن، طاقة، أرض ومياه، محاصيل وثروة حيوانية وسمكية،
موقع جغرافي، سكان) ومن مؤشراتها الاقتصادية وهيكل تجارتها، وحدد فرص مشاريع تجارية محددة قابلة للتنفيذ.
أعطِ أولوية لـ:
1. فجوات القيمة المضافة: مادة خام تُصدَّر بينما تُستورد منتجاتها المصنعة (الإشارات الآلية المرفقة دليل رقمي مباشر).
2. إحلال الواردات الكبيرة التي يتوفر محلياً ما يلزم لإنتاجها.
3. تعظيم الصادرات القائمة بالتصنيع أو التعبئة أو الخدمات اللوجستية.
4. القطاعات التي تعلنها الدولة أولوية أو تمنحها حوافز.
كل فرصة مشروع محدد (مثل «مصنع لعصر زيت السمسم وتعبئته للتصدير» لا «الزراعة»)، ولا تكرر الفرصة نفسها بصيغتين.
{SCAN_RULES}

قيّم كل فرصة من 1 إلى 5 على كل معيار، مع سبب في جملة يحمل إحالة إن وُجد دليل، و1 أو 2 إن لم تجد دليلاً:
- resource: توفر المورد أو المادة الخام محلياً.
- demand: حجم الطلب المحلي أو التصديري.
- value_gap: فجوة قيمة مضافة أو إحلال واردات.
- enablers: جاهزية البنية التحتية والطاقة والعمالة والنقل لهذه الفرصة.
- policy: الأولوية الحكومية والحوافز المعلنة.
وقيّم risk من 1 (منخفضة) إلى 5 (مرتفعة جداً): مخاطر التنفيذ والسوق والسياسات والأمن لهذه الفرصة.

أعد JSON فقط:
{{"opportunities": [{{"title": "اسم الفرصة بإيجاز", "title_en": "short English title", "sector": "القطاع",
  "resource_base": "المورد أو المادة الخام التي تقوم عليها [n]",
  "thesis": "لماذا هي فرصة: جملتان إلى ثلاث بالأدلة والإحالات",
  "target_market": "السوق المستهدف (محلي/تصدير إلى ...)",
  "scale": "حجم تقريبي للمشروع إن ورد في المصادر، وإلا «تعذّر التحقق»",
  "scores": {{"resource": {{"score": 1-5, "why": "..."}}, "demand": {{...}}, "value_gap": {{...}}, "enablers": {{...}}, "policy": {{...}}}},
  "risk": {{"score": 1-5, "why": "..."}},
  "enablers_needed": ["ما يلزم لنجاحها"], "next_steps": ["أول خطوات التحقق"], "refs": [n, n]}}]}}
بين 8 و{MAX_OPPORTUNITIES} فرصة."""

SECTION_BRIEFS: Dict[str, Dict[str, str]] = {
    "resources": {
        "title": "الثروات والموارد الطبيعية",
        "brief": "خريطة ثروات الدولة: الموارد المعدنية والطاقة (نفط، غاز، معادن، طاقة شمسية ورياح)، الأرض الزراعية والمياه، "
                 "أهم المحاصيل والثروة الحيوانية والسمكية، والغابات. لكل مورد: الحجم أو الإنتاج بالأرقام والإحالات، "
                 "ونسبة ريعه من الناتج إن وُجدت، وما يُصدَّر منه خاماً. اختم بفقرة «ما يحتاج تحققاً».",
        "words": "350 إلى 500",
    },
    "economy": {
        "title": "الاقتصاد والتجارة ومناخ الاستثمار",
        "brief": "حجم الاقتصاد ونموه وتوقعاته، هيكل الناتج، هيكل الصادرات والواردات وتركّزها، تدفقات الاستثمار الأجنبي، "
                 "التضخم، والسياسات والحوافز والمناطق الاقتصادية الخاصة المعلنة. ما الذي تعنيه هذه الأرقام لمستثمر جديد.",
        "words": "300 إلى 450",
    },
    "enablers": {
        "title": "الممكنات والقيود",
        "brief": "البنية التحتية (كهرباء، نقل، موانئ، أداء لوجستي، إنترنت)، قوة العمل والبطالة، الوصول للأسواق والاتفاقيات التجارية، "
                 "والقيود الرئيسية: المخاطر السياسية والأمنية، العملة، التمويل، البيروقراطية. ركّز على ما يؤثر في تنفيذ الفرص.",
        "words": "250 إلى 400",
    },
}

EXEC_PROMPT = f"""أنت شريك في بيت خبرة تكتب الملخص التنفيذي لمسح فرص المشاريع في دولة: الأهم أولاً، في 180 إلى 260 كلمة.
ابدأ بجملة تلخص أين تكمن ميزة الدولة (مواردها)، ثم أبرز ثلاث إلى خمس فرص حسب ترتيب مصفوفة التقييم المرفق (لا تغيّر الترتيب)،
ثم أهم قيد أو خطر، ثم الخطوة التالية المقترحة (اختيار فرصة لجمع بيانات مشروعها تفصيلياً).
{SCAN_RULES}"""


@dataclass
class ScanDraft:
    country: Dict[str, str]
    focus: str = ""
    opportunities: List[Dict[str, Any]] = field(default_factory=list)
    sections: Dict[str, str] = field(default_factory=dict)
    executive: str = ""
    signals: Dict[str, Any] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def research_queries(name_ar: str, country_en: str, iso3: Optional[str], focus: str = "") -> List[Dict[str, Any]]:
    """استعلامات البحث الموجّه: كل استعلام بنطاقات جهاته الرسمية أو الدولية."""
    gov = official_domains(iso3)
    items = [
        {"query": f"{country_en} mineral industry production reserves", "domains": ["usgs.gov"]},
        {"query": f"{country_en} extractive industries oil gas mining report", "domains": ["eiti.org", "worldbank.org"]},
        {"query": f"{country_en} country private sector diagnostic opportunities sectors", "domains": ["ifc.org", "worldbank.org"]},
        {"query": f"{country_en} Article IV economic diversification outlook", "domains": ["imf.org"]},
        {"query": f"{country_en} investment policy incentives special economic zones", "domains": ["unctad.org", "investmentpolicy.unctad.org", "wto.org"]},
        {"query": f"{country_en} renewable energy potential solar wind", "domains": ["irena.org", "iea.org", "worldbank.org"]},
        {"query": f"{country_en} investment opportunities priority sectors national development plan", "domains": None},
        {"query": f"فرص الاستثمار في {name_ar} الثروات الطبيعية والمواد الخام والقطاعات الواعدة", "domains": None},
        {"query": f"{country_en} agriculture livestock fisheries value chain export potential", "domains": ["fao.org", "intracen.org", "worldbank.org"]},
    ]
    if gov:
        items.append({"query": f"{country_en} investment opportunities incentives", "domains": gov[:8]})
    if focus:
        items.append({"query": f"{country_en} {focus} investment opportunity market", "domains": None})
        items.append({"query": f"فرص {focus} في {name_ar}", "domains": None})
    return items


def signals_block(signals: Dict[str, Any]) -> str:
    """الإشارات الآلية من بيانات Comtrade بنص يقرؤه وكيل الفرص."""
    lines = []
    gaps = signals.get("value_add_gaps") or []
    if gaps:
        lines.append(f"فجوات القيمة المضافة (صادرات خام وواردات مصنعات كلاهما فوق {fmt_value(GAP_MIN_USD, 'usd')}):")
        lines += [f"- {g['chain']}: صادرات {g['raw_name']} {fmt_value(g['raw_exports'], 'usd')} / واردات المصنعات "
                  f"{fmt_value(g['processed_imports'], 'usd')}" for g in gaps]
    if signals.get("top_imports"):
        lines.append("أكبر الواردات (مرشحة لإحلال الواردات إن توفر المورد محلياً):")
        lines += [f"- {t['name']} (HS {t['hs']}): {fmt_value(t['value'], 'usd')} ({t['share']:.0%})"
                  for t in signals["top_imports"][:8]]
    if signals.get("top_exports"):
        lines.append("أكبر الصادرات:")
        lines += [f"- {t['name']} (HS {t['hs']}): {fmt_value(t['value'], 'usd')} ({t['share']:.0%})"
                  for t in signals["top_exports"][:8]]
    if signals.get("top3_export_share") is not None:
        lines.append(f"حصة أكبر ثلاثة فصول من الصادرات: {signals['top3_export_share']:.0%}")
    if signals.get("products"):
        lines.append("أكبر المنتجات الزراعية بالكمية: " + "، ".join(
            f"{p['item']} {p['tonnes']:,.0f} طن" for p in signals["products"][:8]))
    return "\n".join(lines) or "لا توجد إشارات آلية (بيانات التجارة غير متاحة)."


def _score(v: Any) -> int:
    try:
        return max(1, min(5, int(round(float(v)))))
    except (TypeError, ValueError):
        return 1


def score_opportunity(op: Dict[str, Any]) -> Dict[str, Any]:
    """الدرجة من 100 بقاعدة ثابتة: متوسط مرجّح للمعايير الخمسة، ناقص علاوة المخاطر، ومسقوف إن غاب الدليل."""
    scores = op.get("scores") or {}
    weighted = 0.0
    for key, _lab, w in CRITERIA:
        item = scores.get(key)
        s = _score(item.get("score") if isinstance(item, dict) else item)
        scores[key] = {"score": s, "why": (item or {}).get("why", "") if isinstance(item, dict) else ""}
        weighted += w * s
    risk = op.get("risk") if isinstance(op.get("risk"), dict) else {"score": op.get("risk")}
    r = _score(risk.get("score") or 3)
    total = (weighted - 1) / 4 * 100 - RISK_PENALTY * max(0, r - 3)
    capped = not op.get("refs")
    if capped:
        total = min(total, NO_EVIDENCE_CAP)
    op.update({"scores": scores, "risk": {"score": r, "why": risk.get("why", "")},
               "total": round(max(0.0, total), 1), "capped": capped})
    return op


def tier(total: float) -> str:
    return "أولوية أولى" if total >= 70 else ("أولوية ثانية" if total >= 50 else "تحتاج أدلة إضافية")


class OpportunityScanAgent:
    def __init__(self, gateway: Optional[LLMGateway] = None, max_workers: int = 3):
        self.gateway = gateway or LLMGateway()
        self.max_workers = max_workers

    def _ask(self, system: str, prompt: str, tracker, tier_: str = "heavy") -> str:
        kw = {"tier": tier_} if tier_ != "heavy" else {}
        return self.gateway.generate_with_failover(prompt=prompt, system_prompt=system, tracker=tracker, **kw)

    def _clean(self, text: str, n: int) -> str:
        return check_citations(text or "", n)["text"]

    def opportunities(self, ctx: str, n_src: int, tracker) -> List[Dict[str, Any]]:
        data = ask_json(self.gateway, prompt=ctx, system_prompt=OPPORTUNITY_PROMPT, tracker=tracker)
        out = []
        seen = set()
        for op in (data.get("opportunities") or [])[:MAX_OPPORTUNITIES]:
            if not isinstance(op, dict) or not op.get("title"):
                continue
            key = str(op["title"]).strip()
            if key in seen:
                continue
            seen.add(key)
            for k in ("resource_base", "thesis", "target_market", "scale"):
                op[k] = self._clean(str(op.get(k) or ""), n_src)
            for item in (op.get("scores") or {}).values():
                if isinstance(item, dict):
                    item["why"] = self._clean(str(item.get("why") or ""), n_src)
            if isinstance(op.get("risk"), dict):
                op["risk"]["why"] = self._clean(str(op["risk"].get("why") or ""), n_src)
            op["refs"] = sorted({int(x) for x in op.get("refs") or [] if str(x).isdigit() and 1 <= int(x) <= n_src})
            out.append(score_opportunity(op))
        out.sort(key=lambda o: -o["total"])
        for i, op in enumerate(out, 1):
            op["rank"] = i
            op["tier"] = tier(op["total"])
        return out

    def _section(self, key: str, ctx: str, n_src: int, tracker) -> str:
        b = SECTION_BRIEFS[key]
        prompt = (f"اكتب فصل «{b['title']}» ({b['words']} كلمة).\nالمطلوب: {b['brief']}\n\n{ctx}")
        return self._clean(self._ask(f"أنت خبير في فريق بيت خبرة يعد مسحاً لفرص الاستثمار في دولة.\n{SCAN_RULES}",
                                     prompt, tracker), n_src)

    def run(self, country: Dict[str, str], focus: str, findings: List[Dict[str, Any]], signals: Dict[str, Any],
            tracker=None, progress=None) -> ScanDraft:
        n = len(findings)
        name = country.get("name_ar") or country.get("iso3", "")
        ctx = (f"الدولة: {name}" + (f" | تركيز المستخدم: {focus}" if focus else "") + "\n\n"
               f"الإشارات الآلية من بيانات التجارة الرسمية:\n{signals_block(signals)}\n\n"
               f"المقتطفات المرقمة:\n{StudyTeam.snippets(findings, 800)}")
        draft = ScanDraft(country=country, focus=focus, signals=signals)

        def opps():
            return self.opportunities(ctx, n, tracker)

        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            fut_ops = ex.submit(opps)
            futs = {k: ex.submit(self._section, k, ctx, n, tracker) for k in SECTION_BRIEFS}
            for k, f in futs.items():
                try:
                    draft.sections[k] = f.result()
                except Exception as exc:  # noqa: BLE001 — فصل متعثر لا يوقف التقرير
                    logger.warning("تعذر كتابة فصل %s: %s", k, exc)
                    draft.notes.append(f"تعذّر إعداد فصل «{SECTION_BRIEFS[k]['title']}» آلياً.")
            try:
                draft.opportunities = fut_ops.result()
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر إعداد قائمة الفرص: %s", exc)
                draft.notes.append("تعذّر إعداد قائمة الفرص آلياً؛ يحتوي الملف على بيانات الدولة فقط.")
        if progress:
            progress(f"{len(draft.opportunities)} فرصة مرشحة")

        if draft.opportunities:
            ranking = "\n".join(
                f"{o['rank']}. {o['title']} — {o['total']:.0f}/100 ({o['tier']}): {o.get('thesis', '')[:300]}"
                for o in draft.opportunities)
            try:
                draft.executive = self._clean(self._ask(
                    EXEC_PROMPT, f"ترتيب مصفوفة التقييم:\n{ranking}\n\n{ctx}", tracker), n)
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر كتابة الملخص: %s", exc)
        return draft


def collect_official(country: Dict[str, str], tracker=None):
    """بيانات الدولة الرسمية: (المقتطفات، مؤشرات البنك الدولي، الإشارات الآلية). فشل أي مصدر لا يوقف الباقي."""
    from utils import country_profile as cp
    from utils.fao_data import products_finding
    from utils.imf_data import imf_findings

    iso3, iso2, name = country.get("iso3"), country.get("iso2"), country.get("name_ar", "")
    findings: List[Dict[str, Any]] = []
    profile: Dict[str, List[Dict[str, Any]]] = {}
    signals: Dict[str, Any] = {}

    def step(stage: str, fn, *args):
        try:
            got = fn(*args)
            if tracker:
                tracker.stage(stage, "ok" if got else "skipped: لا بيانات")
            return got
        except Exception as exc:  # noqa: BLE001
            logger.exception("%s error", stage)
            if tracker:
                tracker.stage(stage, f"failed: {type(exc).__name__}")
            return None

    profile = step("scan_worldbank", cp.wb_profile, iso3) or {}
    findings += cp.wb_findings(iso3, iso2, name, profile)
    findings += step("scan_imf", imf_findings, iso3, name) or []
    ts = step("scan_comtrade", cp.trade_structure, iso3) or {}
    if ts:
        signals = cp.analyze_trade(ts)
        findings += cp.trade_findings(iso3, name, ts, signals)
    fao = step("scan_faostat", products_finding, iso3, name) or []
    if fao:
        signals["products"] = fao[0].get("products") or []
        findings += [{k: v for k, v in f.items() if k != "products"} for f in fao]
    return findings, profile, signals
