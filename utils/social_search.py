"""
social_search.py — البحث في وسائل التواصل الاجتماعي والويب الحي بمصادر مرقمة.

مصدران:
  1. Grok (xAI Responses API) بأداتي x_search و web_search: يبحث في منشورات X والويب ويعيد إجابة بإحالات
     url_citation لكل جملة. يحتاج XAI_API_KEY. التكلفة: نحو 5 دولارات لكل ألف منشور يُجلب، إضافة للتوكنز.
  2. SerpApi (المفتاح الموجود): بحث Google مقيد بمواقع المنصات (إنستغرام، تيك توك، فيسبوك، لينكدإن، يوتيوب، ريديت)
     لالتقاط إعلانات الأسعار ومراجعات العملاء والمنافسين النشطين.

المبدأ: منشورات وسائل التواصل مؤشر غير رسمي (social=True) لا يكفي وحده لاعتماد رقم بثقة أعلى من منخفضة.
وصفحات الويب التي يستشهد بها Grok تُقرأ من مصدرها الأصلي (deep_read في agents/market) حتى لا يُستشهد بملخص النموذج.
"""
from __future__ import annotations

import datetime as _dt
import logging
import os
import re
from typing import Any, Dict, List, Optional

import requests

import config
from utils import balance, data_cache
from utils.sourcing import host
from utils.text_fix import fix_mojibake

logger = logging.getLogger("CastlixSocialSearch")

XAI_URL = "https://api.x.ai/v1/responses"
SERPAPI_URL = "https://serpapi.com/search.json"
X_HOSTS = ("x.com", "twitter.com")

GROK_PROMPT = (
    "ابحث في منشورات X والويب عن معلومات حديثة وموثقة حول السؤال التالي، وأجب بجمل قصيرة كل منها فيها رقم أو حقيقة "
    "محددة مع إحالتها إلى مصدرها. لا تذكر رقماً بلا مصدر، ولا تخمّن. إن لم تجد شيئاً فقل ذلك صراحة.\n\nالسؤال: {q}"
)


def _offline() -> bool:
    return os.getenv("CASTLIX_OFFLINE") == "1"


def grok_enabled() -> bool:
    return bool(config.XAI_API_KEY) and config.SOCIAL_SEARCH and not _offline()


def parse_grok(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """يستخرج من رد Responses API قائمة {url, claim}: لكل مصدر مستشهد به الجملة التي استُشهد به فيها."""
    out: Dict[str, Dict[str, Any]] = {}
    for item in data.get("output") or []:
        if item.get("type") != "message":
            continue
        for c in item.get("content") or []:
            if c.get("type") != "output_text":
                continue
            text = c.get("text") or ""
            prev_end = 0
            for a in sorted(c.get("annotations") or [], key=lambda a: a.get("start_index") or 0):
                if a.get("type") != "url_citation" or not a.get("url"):
                    continue
                start = a.get("start_index")
                if isinstance(start, int) and prev_end <= start <= len(text):
                    # النص بين الإحالة السابقة وهذه الإحالة = الجملة المنسوبة إلى هذا المصدر
                    claim = re.sub(r"\[\[\d+\]\]\([^)]*\)", "", text[prev_end:start]).strip(" .\n-•*")
                    prev_end = max(prev_end, int(a.get("end_index") or start))
                else:
                    claim = ""
                url = a["url"]
                if url not in out:
                    out[url] = {"url": url, "claim": claim[:600]}
                elif claim and claim not in out[url]["claim"]:
                    out[url]["claim"] = (out[url]["claim"] + " | " + claim)[:600]
    return list(out.values())


def grok_search(question: str, tracker=None, days: int = 365, web: bool = True) -> List[Dict[str, Any]]:
    """بحث Grok في X (والويب). يعيد مقتطفات: منشورات X بمحتوى الجملة المستشهد بها (social=True)،
    وروابط الويب مع الادعاء (needs_read=True) لتُقرأ من مصدرها الأصلي."""
    if not grok_enabled():
        return []
    today = _dt.date.today()
    tools: List[Dict[str, Any]] = [{"type": "x_search", "from_date": (today - _dt.timedelta(days=days)).isoformat()}]
    if web:
        tools.append({"type": "web_search"})
    body = {"model": config.XAI_SEARCH_MODEL, "input": GROK_PROMPT.format(q=question), "tools": tools}

    def fetch() -> Optional[Dict[str, Any]]:
        try:
            r = requests.post(XAI_URL, json=body, timeout=120,
                              headers={"Authorization": f"Bearer {config.XAI_API_KEY}",
                                       "Content-Type": "application/json"})
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            logger.error("خطأ أثناء بحث Grok عن «%s»: %s", question[:40], exc)
            resp = getattr(exc, "response", None)
            balance.check_error("xai", f"{exc} {resp.text[:200] if resp is not None else ''}",
                                resp.status_code if resp is not None else None)
            return None

    key = [body["model"], question, days, web, today.isoformat()]
    hit = data_cache.get("grok_search", key)
    data = hit if hit is not None else fetch()
    if not data:
        return []
    if hit is None:
        data_cache.put("grok_search", key, data, 3 * data_cache.DAY)
        if tracker is not None:
            usage = data.get("usage") or {}
            det = usage.get("server_side_tool_usage_details") or {}
            if hasattr(tracker, "add_xai_search"):
                tracker.add_xai_search(1, int(det.get("x_posts_fetched") or 0))
            if hasattr(tracker, "add_llm"):
                tracker.add_llm(int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0),
                                model=body["model"])
    out = []
    for c in parse_grok(data):
        h = host(c["url"])
        is_x = any(h == d or h.endswith("." + d) for d in X_HOSTS)
        out.append({
            "url": c["url"], "title": f"منشور على X ({h})" if is_x else h,
            "content": c["claim"] or "", "engine": "grok", "social": is_x, "needs_read": not is_x,
            "published_date": today.isoformat() if is_x else None,
        })
    return [f for f in out if f["content"] or f["needs_read"]]


def serp_social(query: str, tracker=None, sites: Optional[List[str]] = None, limit: int = 8) -> List[Dict[str, Any]]:
    """بحث Google عبر SerpApi مقيد بمواقع وسائل التواصل. النتائج مخزنة 3 أيام."""
    key = config.SERPAPI_API_KEY
    if not key or _offline() or not config.SOCIAL_SEARCH:
        return []
    sites = sites or config.SOCIAL_SITES
    q = f"{query} (" + " OR ".join(f"site:{s}" for s in sites) + ")"
    params = {"engine": "google", "q": q, "num": 10, "tbs": "qdr:y"}

    def fetch() -> List[Dict[str, Any]]:
        if tracker and hasattr(tracker, "add_serpapi"):
            tracker.add_serpapi(1)
        try:
            r = requests.get(SERPAPI_URL, params={**params, "api_key": key}, timeout=40)
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as exc:
            logger.error("خطأ أثناء بحث المنصات عبر SerpApi: %s", exc)
            resp = getattr(exc, "response", None)
            balance.check_error("serpapi", f"{exc} {resp.text[:200] if resp is not None else ''}",
                                resp.status_code if resp is not None else None)
            return []
        if data.get("error"):
            balance.check_error("serpapi", data["error"])
            return []
        out = []
        for x in (data.get("organic_results") or [])[:limit]:
            link, snip = x.get("link") or "", (x.get("snippet") or "").strip()
            if link and snip:
                item = {"url": link, "title": fix_mojibake(str(x.get("title") or link))[:150],
                        "content": snip[:800], "engine": "serpapi_social", "social": True}
                if x.get("date"):
                    item["published_date"] = str(x["date"])[:32]
                out.append(item)
        return out

    return data_cache.cached("serpapi_social", params, 3 * data_cache.DAY, fetch) or []


def social_findings(project_idea: str, location: str, tracker=None) -> List[Dict[str, Any]]:
    """جولة وسائل التواصل لمشروع: آراء العملاء والأسعار المعلنة والمنافسون النشطون (عربي وإنجليزي)."""
    idea = " ".join((project_idea or "").split()[:6])
    out: List[Dict[str, Any]] = []
    seen = set()
    batches = [
        grok_search(f"ما أسعار {idea} المعلنة حالياً في {location}، ومن أبرز البائعين، وما شكاوى العملاء ورضاهم؟", tracker),
        serp_social(f"{idea} {location} سعر", tracker),
        serp_social(f"{idea} {location} price", tracker),
    ]
    for batch in batches:
        for f in batch:
            if f["url"] in seen:
                continue
            seen.add(f["url"])
            out.append({**f, "topic": "social", "official": False})
    return out
