"""
agents/market.py — وكيل أبحاث السوق لمشروع جديد (مسح المنافسين والأسعار والطلب).

يعتمد على Tavily API للبحث الحي و LLM Gateway لصياغة التقرير التسويقي المنظم.
"""
import logging
import os
from typing import Any, Dict, List, Optional

import config
from utils.country_data import GLOBAL_DOMAINS, OFFICIAL_DOMAINS, resolve_country
from utils.llm_gateway import LLMGateway
from utils.telegram_text import esc
from utils.text_fix import fix_mojibake

logger = logging.getLogger("CastlixMarketAgent")

try:
    from tavily import TavilyClient
except ImportError:
    TavilyClient = None


SYSTEM_PROMPT = """أنت محلل بيانات سوق في منصة Castlix.
مهمتك ترتيب مخرجات البحث الحي حول مشروع معين في ملخص بيانات دقيق ومباشر، دون توصيات استثمارية ودون وصفه بدراسة جدوى.

قواعد الصياغة (الملخص يدخل في ملف بيانات المشروع):
1. لغة مهنية رصينة، وبحد أقصى 450 كلمة.
2. أربعة محاور بعناوين قصيرة في سطر مستقل: حجم السوق والطلب، المشهد التنافسي، الأسعار، الاستنتاجات وما يتطلب تحققاً ميدانياً.
3. نص عادي ونقاط تبدأ بـ "•" فقط: بلا جداول، وبلا رموز Markdown مثل # أو ** أو ---.
4. لا تختلق أرقاماً. كل رقم تذكره يجب أن يأتي من المقتطفات المرقمة، واكتب بعده رقم المصدر بين قوسين مثل [3].
5. إذا لم تجد رقماً لمحور ما فاكتب صراحة "لا تتوفر بيانات منشورة؛ يتطلب تحققاً ميدانياً".
6. قدّم المصادر الرسمية (حكومية، بنوك مركزية، منظمات دولية) على غيرها عند التعارض.
"""


class MarketResearchAgent:
    def __init__(self):
        self.gateway = LLMGateway()
        self.tavily = (
            TavilyClient(api_key=config.TAVILY_API_KEY)
            if (TavilyClient and config.TAVILY_API_KEY)
            else None
        )

    def _build_queries(self, project_idea: str, location: str) -> List[Dict[str, str]]:
        """بناء استعلامات بحث محددة ثنائية اللغة لتغطية محاور السوق."""
        queries = [
            {"topic": "competitors",
             "ar": f"المنافسون شركات {project_idea} {location}",
             "en": f"top competitors companies {project_idea} {location} market share"},
            {"topic": "pricing",
             "ar": f"أسعار بيع {project_idea} {location} للمستهلك والجملة",
             "en": f"average wholesale retail price {project_idea} {location}"},
            {"topic": "demand_and_size",
             "ar": f"حجم السوق والطلب والاستهلاك {project_idea} {location}",
             "en": f"market size demand growth {project_idea} {location} industry report"},
            {"topic": "cost_structure",
             "ar": f"تكاليف تشغيل وتأسيس مشروع {project_idea} تكلفة المواد الخام والعمالة {location}",
             "en": f"{project_idea} business operating costs capex raw material cost per unit benchmark"},
            {"topic": "capacity_benchmarks",
             "ar": f"الطاقة الإنتاجية النموذجية ونسبة الاستغلال {project_idea}",
             "en": f"{project_idea} typical production capacity utilization rate gross margin benchmark"},
            {"topic": "regulation",
             "ar": f"تراخيص واشتراطات تأسيس {project_idea} في {location} الجهات الحكومية",
             "en": f"license requirements regulations to open {project_idea} in {location}"},
        ]
        return queries

    def _execute_search(self, query: str, tracker=None, include_domains: Optional[List[str]] = None) -> Dict[str, Any]:
        """تنفيذ بحث عبر Tavily مع معالجة الأخطاء وتسجيل التكلفة."""
        if not self.tavily:
            return {"results": []}

        try:
            depth = config.MARKET_SEARCH_DEPTH
            include_domains = include_domains or (config.MARKET_INCLUDE_DOMAINS or None)

            res = self.tavily.search(
                query=query,
                search_depth=depth,
                include_domains=include_domains,
                max_results=5,
            )

            # احتساب الكريدتس بحسب عمق البحث (advanced = 2, basic = 1)
            credits_spent = 2.0 if depth == "advanced" else 1.0
            if tracker and hasattr(tracker, "add_tavily"):
                # تمرير المعاملات بأمان
                tracker.add_tavily(credits=credits_spent, calls=1)

            results = []
            min_score = float(os.getenv("MARKET_MIN_SCORE", "0.3"))
            for r in res.get("results", []):
                content = (r.get("content") or "").strip()
                url = (r.get("url") or "").strip()
                score = r.get("score")
                if isinstance(score, (int, float)) and score < min_score:
                    continue  # نتيجة ضعيفة الصلة بالاستعلام (مثل تقارير سلع أخرى)
                if content and url:
                    results.append({"url": url, "title": fix_mojibake((r.get("title") or url).strip()), "content": content[:1500]})
            return {"results": results}

        except Exception as exc:
            logger.error(f"خطأ أثناء استعلام Tavily عن «{query[:40]}»: {exc}")
            return {"results": []}

    def supplementary_search(
        self, queries: List[str], existing: List[Dict[str, Any]], tracker=None
    ) -> List[Dict[str, Any]]:
        """بحث تكميلي باستعلامات وكيل التخطيط؛ يعيد المقتطفات الجديدة فقط (بلا تكرار روابط)."""
        seen = {f["url"] for f in existing}
        out: List[Dict[str, Any]] = []
        for q in queries:
            for r in self._execute_search(q, tracker=tracker)["results"]:
                if r["url"] in seen:
                    continue
                seen.add(r["url"])
                host = r["url"].split("/")[2] if "://" in r["url"] else ""
                out.append({**r, "topic": "planner", "official": host.endswith(".gov") or ".gov." in host
                            or any(host.endswith(d) for d in GLOBAL_DOMAINS)})
        return out

    def conduct_research(
        self,
        project_idea: str,
        location: str,
        tracker=None
    ) -> Dict[str, Any]:
        """
        إجراء أبحاث السوق الميدانية والرقمية الشاملة وتوليد التقرير التنفيذي.
        """
        logger.info(f"بدء استعلامات مسح السوق لـ: {project_idea} في {location}")

        if not self.tavily:
            logger.warning("Tavily API غير مهيأ؛ تخطي البحث الحي.")
            return {
                "report_html": "⚠️ <b>أبحاث السوق:</b> لم يتم ضبط مفتاح Tavily API، تم تخطي المسح المباشر.",
                "structured_report": "لم يتم إجراء مسح سوق حي بسبب غياب مفتاح Tavily.",
                "sources": [],
                "findings": [],
            }

        queries = self._build_queries(project_idea, location)
        findings: List[Dict[str, str]] = []
        seen_urls = set()

        def _collect(topic: str, res: Dict[str, Any]) -> None:
            for r in res["results"]:
                if r["url"] in seen_urls:
                    continue
                seen_urls.add(r["url"])
                findings.append({**r, "topic": topic})

        # 1. جولات البحث العامة عبر المحاور
        for q_item in queries:
            _collect(q_item["topic"], self._execute_search(q_item["en"], tracker=tracker))
            if config.MARKET_BILINGUAL:
                _collect(q_item["topic"], self._execute_search(q_item["ar"], tracker=tracker))

        # 1-ب. جولة المصادر الرسمية: الجهات الحكومية للدولة والمنظمات الدولية
        country = resolve_country(location)
        official = (OFFICIAL_DOMAINS.get(country["iso3"], []) if country else []) + GLOBAL_DOMAINS
        for topic, q in (
            ("official_market", f"{project_idea} {location} statistics production imports consumption"),
            ("official_ar", f"إحصاءات {project_idea} {location}"),
        ):
            _collect(topic, self._execute_search(q, tracker=tracker, include_domains=official))

        official_set = set(official)
        for f in findings:
            host = f["url"].split("/")[2] if "://" in f["url"] else ""
            f["official"] = any(host == d or host.endswith("." + d) for d in official_set) or host.endswith(".gov")

        combined_text = "\n\n".join(
            f"[{i}] ({f['topic']}{' | رسمي' if f['official'] else ''}) {f['title']} — {f['url']}\n{f['content']}"
            for i, f in enumerate(findings, 1)
        ).strip()

        # 2. صياغة التقرير النهائي بالذكاء الاصطناعي
        user_prompt = (
            f"المشروع المستهدف: {project_idea}\n"
            f"النطاق الجغرافي: {location}\n\n"
            f"البيانات المستخرجة من محركات البحث:\n"
            f"{combined_text if combined_text else 'لم يتم العثور على بيانات كافية عبر الويب.'}\n\n"
            "المطلوب: صياغة تقرير مسح سوق مركز وشامل وفق القواعد المحددة."
        )

        try:
            structured_summary = self.gateway.generate_with_failover(
                prompt=user_prompt,
                system_prompt=SYSTEM_PROMPT,
                tracker=tracker,
            )
        except Exception as exc:
            logger.error(f"فشل صياغة ملخص السوق عبر النماذج اللغوية: {exc}")
            # لا نكتب استنتاجات بلا تحليل: نعرض المصادر الخام فقط ونصرّح بالتعذر
            structured_summary = (
                "تعذّرت صياغة ملخص السوق آلياً في هذه المحاولة. المصادر التي جُمعت مدرجة أدناه للمراجعة."
            )

        # 3. المصادر المرقمة (الرسمية أولاً) لتطابق الإحالات [n] في الملخص
        numbered = list(enumerate(findings, 1))
        numbered.sort(key=lambda t: (not t[1]["official"], t[0]))
        unique_sources = [{"n": n, "title": f["title"], "url": f["url"], "official": f["official"]} for n, f in numbered]
        sources_html = ""
        if unique_sources:
            links = [
                f'[{s_["n"]}] <a href="{esc(s_["url"])}">{esc(s_["title"][:50])}</a>{" 🏛" if s_["official"] else ""}'
                for s_ in unique_sources[:12]
            ]
            sources_html = "\n\n🔗 <b>أبرز المصادر (🏛 = رسمي):</b>\n" + "\n".join(links)

        report_html = (
            f"📊 <b>نتائج مسح ودراسة السوق ({esc(location)}):</b>\n\n"
            f"{esc(structured_summary)}"
            f"{sources_html}"
        )

        return {
            "report_html": report_html,
            "structured_report": structured_summary,
            "sources": unique_sources,
            "raw_text": combined_text,
            "findings": findings,
        }
