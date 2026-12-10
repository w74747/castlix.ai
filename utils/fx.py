"""
fx.py — أسعار الصرف إلى الدولار لكل العملات، بدل الجدول الثابت ذي العملات الأربع.

الترتيب:
  1. سعر حي يومي من ExchangeRate-API (open.er-api.com، مجاني بلا مفتاح، أكثر من 160 عملة)، مخزن مؤقتاً يوماً.
  2. إن تعذر: أسعار الربط الرسمية الثابتة التي تعلنها البنوك المركزية (عملات الخليج والأردن وجيبوتي)،
     والفرنك الأفريقي (XAF/XOF) مربوط رسمياً باليورو بسعر 655.957، فيُحسب باليورو إن توفر سعره.
  3. غير ذلك: لا يُخمَّن سعر، وتعود None فيعرف المستدعي أن التحويل «غير متوفر».

كل سعر يعود مع مصدره وتاريخه.
"""
from __future__ import annotations

import datetime as _dt
import logging
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

from utils import data_cache

logger = logging.getLogger("CastlixFX")

LIVE_URL = "https://open.er-api.com/v6/latest/USD"
LIVE_SOURCE = "ExchangeRate-API (open.er-api.com)، سعر يومي"

# عملات مربوطة بالدولار رسمياً: وحدات العملة لكل دولار، والجهة التي تعلن الربط
PEGS: Dict[str, Tuple[float, str]] = {
    "SAR": (3.75, "البنك المركزي السعودي (ساما): ربط ثابت 3.75 ريال للدولار"),
    "AED": (3.6725, "مصرف الإمارات المركزي: ربط ثابت 3.6725 درهم للدولار"),
    "OMR": (0.3845, "البنك المركزي العماني: ربط ثابت 0.3845 ريال للدولار"),
    "QAR": (3.64, "مصرف قطر المركزي: ربط ثابت 3.64 ريال للدولار"),
    "BHD": (0.376, "مصرف البحرين المركزي: ربط ثابت 0.376 دينار للدولار"),
    "JOD": (0.709, "البنك المركزي الأردني: ربط ثابت 0.709 دينار للدولار"),
    "DJF": (177.721, "البنك المركزي في جيبوتي: ربط ثابت 177.721 فرنك للدولار"),
}
# الفرنك الأفريقي مربوط باليورو: 655.957 فرنكاً لليورو (BEAC وBCEAO)
EUR_PEGS: Dict[str, Tuple[float, str]] = {
    "XAF": (655.957, "بنك دول وسط أفريقيا (BEAC): ربط ثابت 655.957 فرنك لليورو"),
    "XOF": (655.957, "البنك المركزي لدول غرب أفريقيا (BCEAO): ربط ثابت 655.957 فرنك لليورو"),
}

# عملة كل دولة (ISO3 ← رمز العملة)
COUNTRY_CCY: Dict[str, str] = {
    "OMN": "OMR", "SAU": "SAR", "ARE": "AED", "QAT": "QAR", "KWT": "KWD", "BHR": "BHD", "EGY": "EGP",
    "JOR": "JOD", "MAR": "MAD", "TUN": "TND", "DZA": "DZD", "IRQ": "IQD", "YEM": "YER", "SDN": "SDG",
    "LBY": "LYD", "LBN": "LBP", "TUR": "TRY", "PAK": "PKR", "IND": "INR", "NGA": "NGN", "ETH": "ETB",
    "KEN": "KES", "TZA": "TZS", "SOM": "SOS", "DJI": "DJF", "MRT": "MRU", "CHN": "CNY", "USA": "USD",
    "GBR": "GBP", "DEU": "EUR",
    "TCD": "XAF", "CMR": "XAF", "NER": "XOF", "MLI": "XOF", "BFA": "XOF", "SEN": "XOF",
}

# أسماء العملات في النص الحر ← الرمز. الأطول أولاً حتى لا يسبق «ريال» «ريال سعودي»
NAMES: List[Tuple[str, str]] = [
    (r"ريال\s*عماني|ر\.?\s?ع\b|\bomr\b", "OMR"), (r"ريال\s*سعودي|\bsar\b", "SAR"),
    (r"ريال\s*قطري|\bqar\b", "QAR"), (r"ريال\s*يمني|\byer\b", "YER"),
    (r"درهم\s*إماراتي|درهم\s*اماراتي|\baed\b", "AED"), (r"درهم\s*مغربي|\bmad\b", "MAD"),
    (r"دينار\s*كويتي|\bkwd\b", "KWD"), (r"دينار\s*بحريني|\bbhd\b", "BHD"), (r"دينار\s*أردني|دينار\s*اردني|\bjod\b", "JOD"),
    (r"دينار\s*جزائري|\bdzd\b", "DZD"), (r"دينار\s*تونسي|\btnd\b", "TND"), (r"دينار\s*عراقي|\biqd\b", "IQD"),
    (r"دينار\s*ليبي|\blyd\b", "LYD"), (r"جنيه\s*مصري|\begp\b", "EGP"), (r"جنيه\s*سوداني|\bsdg\b", "SDG"),
    (r"جنيه\s*(?:إسترليني|استرليني)|\bgbp\b|£", "GBP"), (r"ليرة\s*تركية|\btry\b", "TRY"),
    (r"ليرة\s*لبنانية|\blbp\b", "LBP"), (r"فرنك\s*(?:غرب|bceao)|\bxof\b", "XOF"),
    (r"فرنك|سيفا|cfa|\bxaf\b|fcfa", "XAF"), (r"نيرة|نايرا|\bngn\b", "NGN"), (r"شلن\s*كيني|\bkes\b", "KES"),
    (r"بير\s*إثيوبي|\betb\b", "ETB"), (r"روبية\s*هندية|\binr\b", "INR"), (r"روبية\s*باكستانية|\bpkr\b", "PKR"),
    (r"يوان|\bcny\b|\brmb\b", "CNY"), (r"يورو|\beur\b|€", "EUR"), (r"دولار|\busd\b|\$", "USD"),
    (r"درهم", "AED"), (r"ريال", "OMR"),
]
AMBIGUOUS = {"درهم": "AED", "ريال": "OMR"}


def _live() -> Optional[Dict[str, Any]]:
    if os.getenv("CASTLIX_OFFLINE") == "1":
        return None

    def fetch() -> Optional[Dict[str, Any]]:
        try:
            r = requests.get(LIVE_URL, timeout=15)
            r.raise_for_status()
            data = r.json()
            if data.get("result") != "success" or not isinstance(data.get("rates"), dict):
                return None
            return {"rates": {k: float(v) for k, v in data["rates"].items() if v},
                    "date": str(data.get("time_last_update_utc") or _dt.date.today().isoformat())[:16]}
        except (requests.RequestException, ValueError, TypeError) as exc:
            logger.warning("تعذر جلب أسعار الصرف الحية: %s", exc)
            return None

    return data_cache.cached("fx_live", ["USD"], data_cache.DAY, fetch)


def per_usd(ccy: str) -> Optional[Tuple[float, str]]:
    """(وحدات العملة لكل دولار، المصدر والتاريخ) أو None إن لم يتوفر سعر موثق."""
    ccy = (ccy or "").upper()
    if ccy == "USD":
        return 1.0, "الدولار الأمريكي"
    live = _live()
    if live and ccy in live["rates"]:
        return live["rates"][ccy], f"{LIVE_SOURCE} ({live['date']})"
    if ccy in PEGS:
        return PEGS[ccy]
    if ccy in EUR_PEGS and live and "EUR" in live["rates"]:
        k, src = EUR_PEGS[ccy]
        return k * live["rates"]["EUR"], f"{src} × سعر اليورو من {LIVE_SOURCE} ({live['date']})"
    return None


def to_usd(amount: float, ccy: str) -> Optional[Tuple[float, str]]:
    """(المبلغ بالدولار، المصدر) أو None إن لم يتوفر سعر صرف موثق للعملة."""
    got = per_usd(ccy)
    if not got:
        return None
    rate, src = got
    return amount / rate, src


def detect(text: str) -> Tuple[str, bool]:
    """(رمز العملة، هل الاسم ملتبس) من نص حر؛ الدولار إن لم تُذكر عملة."""
    low = (text or "").lower()
    for pat, code in NAMES:
        m = re.search(pat, low)
        if m:
            return code, m.group(0).strip() in AMBIGUOUS
    return "USD", False


def rates_note(iso3_list: Iterable[Optional[str]], extra: Iterable[str] = ()) -> str:
    """سطر أسعار الصرف لعملات الدول المعنية، يُعطى للنماذج اللغوية كي لا تحوّل العملات من ذاكرتها."""
    codes: List[str] = []
    for iso3 in iso3_list:
        c = COUNTRY_CCY.get(iso3 or "")
        if c and c not in codes and c != "USD":
            codes.append(c)
    for c in extra:
        if c and c.upper() not in codes and c.upper() != "USD":
            codes.append(c.upper())
    parts = []
    for c in codes:
        got = per_usd(c)
        if got:
            parts.append(f"1 دولار = {got[0]:,.4g} {c} ({got[1]})")
        else:
            parts.append(f"{c}: سعر صرف موثق غير متوفر، فلا تحوّل أرقام هذه العملة")
    if not parts:
        return ""
    return "أسعار الصرف المعتمدة (استخدمها وحدها في التحويل، واذكرها في rationale):\n" + "\n".join(parts)
