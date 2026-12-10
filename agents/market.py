"""
agents/market.py — وكيل أبحاث السوق لمشروع جديد (مسح المنافسين والأسعار والطلب).

يعتمد على Tavily API للبحث الحي و LLM Gateway لصياغة التقرير التسويقي المنظم.
"""
import datetime as _dt
import logging
import os
from typing import Any, Dict, List, Optional

import config
from utils import balance
import requests

from utils import data_cache
from utils.country_data import GLOBAL_DOMAINS, official_domains, resolve_country
from utils.llm_gateway import LLMGateway
from utils.telegram_text import esc
from utils.text_fix import fix_mojibake

logger = logging.getLogger("CastlixMarketAgent")
EXA_URL = "https://api.exa.ai/search"
SERPAPI_URL = "https://serpapi.com/search.json"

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


# محاور البحث التي تُقيَّد بالنتائج الحديثة (أسعار وتكاليف): الأقدم منها لا يصلح أساساً لرقم سعر
FRESH_TOPICS = {"pricing", "cost_structure"}

# أسئلة البحث الموجّه لكل فرضية ناقصة (جولة سد الفجوات)
GAP_QUERIES: Dict[str, List[str]] = {
    "price": ["{idea} wholesale price {country} {year}", "سعر {idea} بالجملة {country} {year}"],
    "var_cost": ["{idea} production cost per unit raw material energy packaging", "تكلفة إنتاج {idea} للوحدة"],
    "capacity": ["{idea} plant typical production capacity tons per day", "الطاقة الإنتاجية لمصنع {idea}"],
    "util_y1": ["{idea} plant capacity utilization rate first year", "{idea} industry capacity utilization {country}"],
    "util_step": ["{idea} industry capacity utilization ramp-up years"],
    "fixed_opex": ["{country} industrial electricity tariff per kWh {year}", "{country} average monthly wage factory worker {year}",
                   "إيجار مستودع صناعي للمتر المربع {country} {year}"],
    "nwc_pct": ["{idea} industry inventory days receivable days working capital"],
    "capex": ["{idea} plant setup cost investment {country}"],
    "price_growth": ["{idea} price trend forecast {year}"],
}


def fresh_since(today: Optional[_dt.date] = None) -> str:
    """تاريخ بداية نافذة الحداثة للأسعار (YYYY-MM-DD)."""
    t = today or _dt.date.today()
    try:
        return t.replace(year=t.year - config.PRICE_MAX_AGE_YEARS).isoformat()
    except ValueError:   # 29 فبراير
        return t.replace(year=t.year - config.PRICE_MAX_AGE_YEARS, day=28).isoformat()


class MarketResearchAgent:
    def __init__(self):
        self.gateway = LLMGateway()
        self.tavily = (
            TavilyClient(api_key=config.TAVILY_API_KEY)
            if (TavilyClient and config.TAVILY_API_KEY)
            else None
        )
        self.exa_key = config.EXA_API_KEY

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

    def local_competitors(self, project_idea: str, location: str, tracker=None) -> List[Dict[str, Any]]:
        """المنافسون المحليون من خرائط Google عبر SerpApi: الاسم والتقييم وعدد المراجعات والعنوان.

        طلب واحد لكل مشروع (الباقة المجانية 250 شهرياً)، والنتيجة مخزنة 7 أيام.
        """
        key = config.SERPAPI_API_KEY
        if not key or os.getenv("CASTLIX_OFFLINE") == "1":
            return []
        idea = " ".join((project_idea or "").split()[:6])
        q = f"{idea} {location}".strip()
        params = {"engine": "google_maps", "type": "search", "q": q, "hl": "ar"}

        def fetch() -> List[Dict[str, Any]]:
            if tracker and hasattr(tracker, "add_serpapi"):
                tracker.add_serpapi(1)
            try:
                r = requests.get(SERPAPI_URL, params={**params, "api_key": key}, timeout=40)
                r.raise_for_status()
                data = r.json()
            except (requests.RequestException, ValueError) as exc:
                logger.error("خطأ أثناء استعلام SerpApi عن «%s»: %s", q[:40], exc)
                resp = getattr(exc, "response", None)
                balance.check_error("serpapi", f"{exc} {resp.text[:200] if resp is not None else ''}",
                                    resp.status_code if resp is not None else None)
                return []
            if data.get("error"):
                logger.warning("SerpApi: %s", data["error"])
                balance.check_error("serpapi", data["error"])
                return []
            return [{k: x.get(k) for k in ("title", "rating", "reviews", "type", "address", "price", "website")}
                    for x in (data.get("local_results") or [])[:12] if x.get("title")]

        places = data_cache.cached("serpapi_maps", params, 7 * data_cache.DAY, fetch) or []
        if not places:
            return []
        lines = []
        for x in places:
            bits = [str(x["title"])]
            if x.get("type"):
                bits.append(str(x["type"]))
            if x.get("rating"):
                bits.append(f"تقييم {x['rating']}" + (f" من {int(x['reviews']):,} مراجعة" if x.get("reviews") else ""))
            if x.get("price"):
                bits.append(f"فئة السعر {x['price']}")
            if x.get("address"):
                bits.append(str(x["address"]))
            lines.append(" — ".join(bits))
        rated = [x for x in places if x.get("reviews")]
        summary = f"عدد النتائج المعروضة {len(places)} منشأة"
        if rated:
            top = max(rated, key=lambda x: x["reviews"])
            summary += f"، وأكثرها مراجعات «{top['title']}» ({int(top['reviews']):,} مراجعة)"
        return [{
            "url": "https://www.google.com/maps/search/" + requests.utils.quote(q),
            "title": f"خرائط Google — منشآت قائمة: {q}",
            "content": (f"قائمة منشآت قائمة على خرائط Google لعبارة «{q}» ({summary}). "
                        "هذه نتائج بحث وليست حصراً للسوق: " + "؛ ".join(lines))[:2500],
            "engine": "serpapi", "topic": "competitors_local", "official": False,
        }]

    @property
    def can_search(self) -> bool:
        return bool(self.tavily or self.exa_key)

    def _exa_search(self, query: str, include_domains: Optional[List[str]] = None, tracker=None,
                    fresh: bool = False) -> List[Dict[str, str]]:
        """بحث Exa (بحث دلالي بنتائج أحدث ونص الصفحة)، يُضاف لنتائج Tavily عند ضبط EXA_API_KEY.
        fresh: نتائج منشورة خلال PRICE_MAX_AGE_YEARS فقط (لأسئلة الأسعار والتكاليف)."""
        if not self.exa_key:
            return []
        body: Dict[str, Any] = {"query": query, "numResults": 5, "type": "auto",
                                "contents": {"text": {"maxCharacters": 1500}}}
        if include_domains:
            body["includeDomains"] = include_domains
        if fresh:
            body["startPublishedDate"] = fresh_since() + "T00:00:00.000Z"

        def fetch() -> List[Dict[str, str]]:
            if tracker and hasattr(tracker, "add_exa"):
                tracker.add_exa(1)
            try:
                r = requests.post(EXA_URL, json=body, timeout=30,
                                  headers={"x-api-key": self.exa_key, "Content-Type": "application/json"})
                r.raise_for_status()
                out = []
                for x in r.json().get("results") or []:
                    url, text = (x.get("url") or "").strip(), (x.get("text") or "").strip()
                    if url and text:
                        item = {"url": url, "title": fix_mojibake((x.get("title") or url).strip()),
                                "content": text[:1500], "engine": "exa"}
                        if x.get("publishedDate"):
                            item["published_date"] = str(x["publishedDate"])[:10]
                        out.append(item)
                return out
            except (requests.RequestException, ValueError) as exc:
                logger.error("خطأ أثناء استعلام Exa عن «%s»: %s", query[:40], exc)
                resp = getattr(exc, "response", None)
                balance.check_error("exa", f"{exc} {resp.text[:200] if resp is not None else ''}",
                                    resp.status_code if resp is not None else None)
                return []

        return data_cache.cached("exa", body, 3 * data_cache.DAY, fetch) or []

    def _execute_search(self, query: str, tracker=None, include_domains: Optional[List[str]] = None,
                        fresh: bool = False) -> Dict[str, Any]:
        """بحث Tavily ثم Exa (إن ضُبط) مع دمج النتائج بلا تكرار روابط. النتائج مخزنة مؤقتاً 3 أيام.
        fresh: لأسئلة الأسعار والتكاليف، نتائج منشورة خلال PRICE_MAX_AGE_YEARS فقط."""
        tav = self._tavily_search(query, tracker, include_domains, fresh=fresh)["results"]
        seen = {r["url"] for r in tav}
        extra = [r for r in self._exa_search(query, include_domains, tracker, fresh=fresh) if r["url"] not in seen]
        return {"results": tav + extra}

    def _tavily_search(self, query: str, tracker=None, include_domains: Optional[List[str]] = None,
                       fresh: bool = False) -> Dict[str, Any]:
        """تنفيذ بحث عبر Tavily مع معالجة الأخطاء وتسجيل التكلفة."""
        if not self.tavily:
            return {"results": []}
        include_domains = include_domains or (config.MARKET_INCLUDE_DOMAINS or None)
        key = [query, config.MARKET_SEARCH_DEPTH, include_domains] + ([fresh_since()] if fresh else [])
        hit = data_cache.get("tavily", key)
        if hit is not None:
            return hit

        try:
            depth = config.MARKET_SEARCH_DEPTH
            include_domains = include_domains or (config.MARKET_INCLUDE_DOMAINS or None)

            kw: Dict[str, Any] = {"start_date": fresh_since()} if fresh else {}
            res = self.tavily.search(
                query=query,
                search_depth=depth,
                include_domains=include_domains,
                max_results=5,
                **kw,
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
                    item = {"url": url, "title": fix_mojibake((r.get("title") or url).strip()), "content": content[:1500]}
                    if r.get("published_date"):
                        item["published_date"] = str(r["published_date"])[:32]
                    results.append(item)
            if results:
                data_cache.put("tavily", key, {"results": results}, 3 * data_cache.DAY)
            return {"results": results}

        except Exception as exc:
            logger.error(f"خطأ أثناء استعلام Tavily عن «{query[:40]}»: {exc}")
            balance.check_error("tavily", exc)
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

    def sector_search(
        self, items: List[Dict[str, Any]], existing: List[Dict[str, Any]], tracker=None
    ) -> List[Dict[str, Any]]:
        """بحث موجّه في مواقع الجهات المتخصصة بقطاع المشروع (utils/sector_sources.sector_queries)."""
        from utils.sector_sources import is_official
        seen = {f["url"] for f in existing}
        out: List[Dict[str, Any]] = []
        for it in items:
            for r in self._execute_search(it["query"], tracker=tracker, include_domains=it.get("domains"),
                                          fresh=bool(it.get("fresh")))["results"]:
                if r["url"] in seen:
                    continue
                seen.add(r["url"])
                out.append({**r, "topic": "sector", "official": is_official(r["url"])})
        return out

    def shopping_prices(self, query: str, tracker=None, limit: int = 6) -> List[Dict[str, Any]]:
        """أسعار معروضة فعلاً للبيع من Google Shopping عبر SerpApi: السعر والبائع والرابط. مخزنة 7 أيام."""
        key = config.SERPAPI_API_KEY
        if not key or os.getenv("CASTLIX_OFFLINE") == "1":
            return []
        params = {"engine": "google_shopping", "q": query[:200], "hl": "en", "gl": "us"}

        def fetch() -> List[Dict[str, Any]]:
            if tracker and hasattr(tracker, "add_serpapi"):
                tracker.add_serpapi(1)
            try:
                r = requests.get(SERPAPI_URL, params={**params, "api_key": key}, timeout=40)
                r.raise_for_status()
                data = r.json()
            except (requests.RequestException, ValueError) as exc:
                logger.error("خطأ أثناء بحث Google Shopping عن «%s»: %s", query[:40], exc)
                resp = getattr(exc, "response", None)
                balance.check_error("serpapi", f"{exc} {resp.text[:200] if resp is not None else ''}",
                                    resp.status_code if resp is not None else None)
                return []
            if data.get("error"):
                balance.check_error("serpapi", data["error"])
                return []
            today = _dt.date.today().isoformat()
            out = []
            for x in (data.get("shopping_results") or [])[:limit]:
                link = x.get("product_link") or x.get("link") or ""
                price = x.get("price") or (f"${x['extracted_price']:,.2f}" if x.get("extracted_price") else "")
                if not link or not price:
                    continue
                out.append({"url": link, "title": fix_mojibake(str(x.get("title") or ""))[:150],
                            "content": f"{x.get('title', '')}: price {price} from {x.get('source') or 'seller'} "
                                       f"(Google Shopping listing, retrieved {today}).",
                            "engine": "serpapi_shopping", "topic": "capex_shopping", "published_date": today})
            return out

        return data_cache.cached("serpapi_shopping", params, 7 * data_cache.DAY, fetch) or []

    def deep_read(self, urls: List[str], query: str = "", tracker=None) -> Dict[str, str]:
        """قراءة الصفحات كاملة (Tavily Extract) بدل المقتطف القصير: يعيد {الرابط: النص المتعلق بالسؤال}.
        يُستخدم لصفحات يستشهد بها Grok (فلا نعتمد على ملخصه) ولأهم نتائج جولة سد الفجوات."""
        urls = [u for u in dict.fromkeys(urls) if u.startswith("http")][:10]
        if not urls or not self.tavily:
            return {}
        key = [urls, query]
        hit = data_cache.get("tavily_extract", key)
        if hit is not None:
            return hit
        try:
            kw: Dict[str, Any] = {"query": query, "chunks_per_source": 3} if query else {}
            res = self.tavily.extract(urls=urls, **kw)
            if tracker and hasattr(tracker, "add_tavily"):
                tracker.add_tavily(credits=max(1.0, len(urls) / 5), calls=1)
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذرت قراءة الصفحات كاملة: %s", exc)
            return {}
        out = {r["url"]: str(r.get("raw_content") or "")[:4000]
               for r in (res or {}).get("results") or [] if r.get("url") and r.get("raw_content")}
        if out:
            data_cache.put("tavily_extract", key, out, 7 * data_cache.DAY)
        return out

    def social_research(self, project_idea: str, location: str, tracker=None) -> List[Dict[str, Any]]:
        """وسائل التواصل: منشورات X مباشرة، وصفحات الويب التي استشهد بها Grok تُقرأ من مصدرها الأصلي."""
        from utils.social_search import social_findings
        found = social_findings(project_idea, location, tracker)
        return self._resolve_reads(found, project_idea, tracker)

    def _resolve_reads(self, found: List[Dict[str, Any]], query: str, tracker=None) -> List[Dict[str, Any]]:
        """مقتطفات needs_read (روابط استشهد بها Grok): نص الصفحة الأصلي بدل ملخص النموذج، وإلا تُحذف."""
        need = [f["url"] for f in found if f.get("needs_read")]
        pages = self.deep_read(need, query, tracker) if need else {}
        out = []
        for f in found:
            if f.get("needs_read"):
                text = pages.get(f["url"])
                if not text:
                    continue
                f = {**f, "content": text[:2500], "needs_read": False, "engine": "grok+read"}
            out.append(f)
        return out

    def gap_search(self, missing: List[str], project_idea: str, location: str,
                   existing: List[Dict[str, Any]], tracker=None) -> List[Dict[str, Any]]:
        """جولة سد الفجوات: لكل فرضية «غير متوفرة» بحث موجّه حديث، ثم قراءة أهم الصفحات كاملة،
        ثم سؤال Grok (X والويب). يعيد المقتطفات الجديدة فقط."""
        from utils.country_data import COUNTRY_EN, resolve_country
        from utils.social_search import grok_search
        c = resolve_country(location) or {}
        country = COUNTRY_EN.get(c.get("iso3", ""), location)
        idea = " ".join((project_idea or "").split()[:6])
        year = _dt.date.today().year
        seen = {f.get("url") for f in existing}
        out: List[Dict[str, Any]] = []
        for key in missing:
            for tmpl in GAP_QUERIES.get(key, [])[:2]:
                q = tmpl.format(idea=idea, country=country, year=year)
                fresh = key in ("price", "var_cost", "fixed_opex", "capex")
                for r in self._execute_search(q, tracker=tracker, fresh=fresh)["results"][:3]:
                    if r["url"] in seen:
                        continue
                    seen.add(r["url"])
                    out.append({**r, "topic": f"gap:{key}"})
        # قراءة الصفحات كاملة: الرقم كثيراً ما يكون خارج المقتطف القصير
        pages = self.deep_read([f["url"] for f in out], f"{idea} {' '.join(missing)} price cost rate", tracker)
        for f in out:
            if pages.get(f["url"]):
                f["content"] = pages[f["url"]][:2500]
        # Grok: سؤال واحد عن كل الأرقام الناقصة
        labels = {"price": "سعر البيع", "var_cost": "تكلفة الإنتاج للوحدة", "capacity": "الطاقة الإنتاجية النموذجية",
                  "util_y1": "نسبة استغلال الطاقة", "fixed_opex": "الأجور وتعرفة الكهرباء وإيجار المقر",
                  "nwc_pct": "أيام المخزون والتحصيل", "capex": "تكلفة إنشاء المشروع"}
        asked = "، ".join(labels.get(k, k) for k in missing)
        try:
            grok = grok_search(f"{asked} لمشروع {idea} في {location}", tracker)
            for f in self._resolve_reads(grok, idea, tracker):
                if f["url"] not in seen:
                    seen.add(f["url"])
                    out.append({**f, "topic": "gap:grok", "official": False})
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر سؤال Grok في جولة سد الفجوات: %s", exc)
        from utils.sector_sources import is_official
        for f in out:
            f["official"] = bool(f.get("official")) or is_official(f["url"])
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

        if not self.can_search:
            logger.warning("لا يوجد محرك بحث مهيأ (Tavily أو Exa)؛ تخطي البحث الحي.")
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
            fresh = q_item["topic"] in FRESH_TOPICS
            _collect(q_item["topic"], self._execute_search(q_item["en"], tracker=tracker, fresh=fresh))
            if config.MARKET_BILINGUAL:
                _collect(q_item["topic"], self._execute_search(q_item["ar"], tracker=tracker, fresh=fresh))

        # 1-ب. جولة المصادر الرسمية: الجهات الحكومية للدولة والمنظمات الدولية
        country = resolve_country(location)
        official = official_domains(country["iso3"] if country else None)
        for topic, q in (
            ("official_market", f"{project_idea} {location} statistics production imports consumption"),
            ("official_ar", f"إحصاءات {project_idea} {location}"),
        ):
            _collect(topic, self._execute_search(q, tracker=tracker, include_domains=official))

        # 1-ج. المنافسون المحليون من خرائط Google (SerpApi) إن ضُبط مفتاحه
        try:
            for r in self.local_competitors(project_idea, location, tracker):
                if r["url"] not in seen_urls:
                    seen_urls.add(r["url"])
                    findings.append(r)
        except Exception as exc:  # noqa: BLE001
            logger.error("تعذر جلب المنافسين المحليين: %s", exc)

        # 1-د. وسائل التواصل الاجتماعي: Grok (منشورات X والويب) وSerpApi (إنستغرام وتيك توك وفيسبوك...)
        try:
            for r in self.social_research(project_idea, location, tracker):
                if r["url"] not in seen_urls:
                    seen_urls.add(r["url"])
                    findings.append(r)
        except Exception as exc:  # noqa: BLE001
            logger.error("تعذر البحث في وسائل التواصل: %s", exc)

        official_set = set(official)
        for f in findings:
            host = f["url"].split("/")[2] if "://" in f["url"] else ""
            f["official"] = any(host == d or host.endswith("." + d) for d in official_set) or host.endswith(".gov")

        combined_text = "\n\n".join(
            f"[{i}] ({f['topic']}{' | رسمي' if f['official'] else ''}{' | تواصل اجتماعي' if f.get('social') else ''}) "
            f"{f['title']} — {f['url']}\n{f['content']}"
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
