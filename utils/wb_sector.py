"""
wb_sector.py — مؤشرات قطاعية رسمية من البنك الدولي (World Development Indicators، واجهة مجانية بلا مفتاح).

المؤشرات تُختار حسب قطاع المشروع من utils/sector_sources.py. كثير منها منقول عن جهات متخصصة:
ITU (الاتصالات)، مؤشر الأداء اللوجستي LPI، UNCTAD (الموانئ والملاحة)، ILO (العمالة).
كل قيمة بسنتها، والأقدم من سنتين يوسم بتنبيه (utils/data_age).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from utils.country_data import WB_PAGE, _wb_value
from utils.data_age import is_stale, stale_tag


def _fmt(v: float, unit: str) -> str:
    if unit == "%":
        return f"{v:.1f}%"
    txt = f"{v:,.2f}" if abs(v) < 100 else f"{v:,.0f}"
    return f"{txt} {unit}".strip()


def sector_indicators(iso3: Optional[str], indicators: List[tuple]) -> List[Dict[str, Any]]:
    """أحدث قيمة لكل مؤشر مع سنته."""
    out = []
    if not iso3:
        return out
    for code, label, unit in indicators:
        got = _wb_value(iso3, code, 1)
        if not got:
            continue
        val, year = got
        try:
            y = int(str(year)[:4])
        except ValueError:
            y = None
        out.append({"code": code, "label": label, "unit": unit, "value": float(val), "year": y})
    return out


def wb_sector_findings(iso3: Optional[str], iso2: Optional[str], name_ar: str, indicators: List[tuple],
                       labels: List[str]) -> List[Dict[str, Any]]:
    """مقتطف رسمي واحد بمؤشرات القطاع للدولة."""
    rows = sector_indicators(iso3, indicators)
    if not rows:
        return []
    parts = []
    for r in rows:
        tag = f" {stale_tag(r['year'])}" if is_stale(r["year"]) else ""
        parts.append(f"{r['label']}: {_fmt(r['value'], r['unit'])} ({r['year'] or '—'}){tag}")
    years = [r["year"] for r in rows if r["year"]]
    return [{
        "url": WB_PAGE.format(ind=rows[0]["code"], iso2=(iso2 or "").lower() or iso3),
        "official": True, "topic": "wb_sector", "year": max(years) if years else None,
        "title": f"البنك الدولي — مؤشرات {('، '.join(labels) or 'القطاع')} في {name_ar or iso3}",
        "content": (f"مؤشرات التنمية العالمية من البنك الدولي لـ {name_ar or iso3} (أحدث سنة متاحة لكل مؤشر): "
                    + "؛ ".join(parts) + "."),
    }]
