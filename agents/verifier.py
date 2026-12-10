"""
agents/verifier.py — وكيل التدقيق: يطابق كل رقم في الفرضيات مع مصدره قبل إصدار الملف.

لكل فرضية:
  * مصدرها واجهة رسمية (البنك الدولي، IMF، Damodaran، جدول الضرائب) ← «من مصدر رسمي مباشر».
  * مدخل العميل أو ملف العميل ← «مقدّم من العميل».
  * تحيل إلى مقتطف [n] ← نبحث عن الرقم نصاً في المقتطف (مع السماح بالنسب المئوية والفواصل والآلاف/الملايين).
    إن لم يوجد حرفياً يحكم نموذج لغوي: هل الرقم مشتق من المقتطف (تحويل عملة أو وحدة) أم لا يدعمه؟
    غير المدعوم تُخفض ثقته إلى Low ويُذكر ذلك في الملف.
  * تقدير تحليلي ← «تقدير بلا مصدر» (لا يُطابق).
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("CastlixVerifier")

LABELS = {
    "price": "سعر بيع الوحدة", "var_cost": "التكلفة المتغيرة للوحدة", "capacity": "الطاقة الإنتاجية",
    "util_y1": "الاستغلال في السنة 1", "util_step": "الزيادة السنوية في الاستغلال", "fixed_opex": "المصروفات الثابتة",
    "price_growth": "نمو السعر", "nwc_pct": "رأس المال العامل", "capex": "النفقات الرأسمالية",
    "inflation": "التضخم", "interest": "سعر الفائدة", "tax": "ضريبة الدخل", "wacc": "معدل الخصم",
}
STATUS_AR = {
    "matched": "مطابق للمصدر", "derived": "مشتق من المصدر", "unsupported": "غير مدعوم بالمصدر",
    "official": "من مصدر رسمي مباشر", "client": "مقدّم من العميل", "estimate": "تقدير بلا مصدر",
    "unchecked": "لم يُتحقق منه", "breakdown": "مجموع بنود مسعّرة (كل بند مدقق)",
    "mix": "مرجح من مزيج منتجات", "raw": "مبني من ثمن المادة الخام",
    "missing": "غير متوفر (لا مصدر منشور)",
}
_OFFICIAL_HINTS = ("البنك الدولي", "worldbank", "صندوق النقد", "imf.org", "Damodaran", "pwc.com")
_REF = re.compile(r"^\s*\[(\d{1,3})\]")
_NUM = re.compile(r"(\d[\d,٬]*(?:[.٫]\d+)?)\s*(%|٪|مليار|مليون|ألف|الف|billion|million|thousand|bn|mn|[kKmM]\b)?")
_SCALE = {"مليار": 1e9, "billion": 1e9, "bn": 1e9, "مليون": 1e6, "million": 1e6, "mn": 1e6, "m": 1e6,
          "ألف": 1e3, "الف": 1e3, "thousand": 1e3, "k": 1e3}

VERIFY_PROMPT = """أنت مدقق بيانات. لكل بند أدناه: قيمة فرضية في نموذج مالي ومقتطف المصدر الذي نُسبت إليه.
احكم هل المقتطف يدعم القيمة:
- "derived": القيمة مشتقة مباشرة من أرقام المقتطف (تحويل عملة أو وحدة، أو متوسط، أو نسبة منه) بحساب معقول.
- "unsupported": المقتطف لا يحتوي ما يدعم القيمة، أو يتحدث عن سلعة/دولة/سنة مختلفة.
أجب بـ JSON فقط: {"items": [{"id": "price", "status": "derived|unsupported", "note": "سبب مختصر بالعربية"}]}"""


@dataclass
class VerificationReport:
    rows: List[Dict[str, Any]] = field(default_factory=list)

    def count(self, *statuses: str) -> int:
        return sum(1 for r in self.rows if r["status"] in statuses)

    @property
    def checked(self) -> int:
        return self.count("matched", "derived", "unsupported")

    def summary(self) -> str:
        return (f"دُقق {self.checked} رقماً منسوباً لمقتطفات: {self.count('matched')} مطابق، "
                f"{self.count('derived')} مشتق، {self.count('unsupported')} غير مدعوم. "
                f"{self.count('official')} من مصادر رسمية مباشرة، {self.count('client')} من العميل، "
                f"{self.count('estimate')} تقدير بلا مصدر، {self.count('missing')} غير متوفر. "
                f"{sum(1 for r in self.rows if (r.get('cross') or {}).get('status') == 'agree')} رقماً أكده مصدر ثانٍ مستقل.")

    def to_dict(self) -> Dict[str, Any]:
        return {"rows": self.rows, "summary": self.summary()}


def numbers_in(text: str) -> List[float]:
    """كل الأرقام في النص بقيمتها الفعلية (1.2 مليون ← 1200000، 15% ← 15)."""
    out: List[float] = []
    for m in _NUM.finditer(text or ""):
        raw = m.group(1).replace(",", "").replace("٬", "").replace("٫", ".")
        try:
            v = float(raw)
        except ValueError:
            continue
        unit = (m.group(2) or "").lower()
        out.append(v * _SCALE.get(unit, 1.0))
    return out


def _close(a: float, b: float, tol: float = 0.02) -> bool:
    if a == b:
        return True
    return abs(a - b) <= tol * max(abs(a), abs(b))


def literal_match(value: float, text: str) -> bool:
    """هل القيمة (أو صيغتها المئوية) موجودة في النص ضمن هامش 2%؟"""
    cands = [value]
    if 0 < abs(value) < 1.5:          # نسبة كسرية: 0.15 قد تُكتب 15%
        cands.append(value * 100)
    return any(_close(c, n) for c in cands for n in numbers_in(text))


def _classify(key: str, ov: Dict[str, Any], findings: List[Dict[str, Any]]) -> Tuple[str, Optional[int]]:
    src = str(ov.get("source") or "")
    m = _REF.match(src)
    if m:
        n = int(m.group(1))
        if 1 <= n <= len(findings):
            f = findings[n - 1]
            if f.get("client"):
                return "client", n
            return ("matched" if literal_match(float(ov["base"]), f.get("content") or "") else "pending"), n
    if src.startswith("مدخل العميل"):
        return "client", None
    if src.startswith("مجموع") and ("بنداً مسعّراً" in src or "مصروفات ثابتة" in src):
        return "breakdown", None
    if src.startswith("غير متوفر"):
        return "missing", None
    if src.startswith("مزيج منتجات"):
        return "mix", None
    if src.startswith("تكلفة مبنية من ثمن المادة الخام"):
        return "raw", None
    if any(h in src for h in _OFFICIAL_HINTS):
        return "official", None
    if "تقدير" in src or not src:
        return "estimate", None
    return "unchecked", None


def verify_overrides(
    overrides: Dict[str, Dict[str, Any]],
    findings: List[Dict[str, Any]],
    tracker=None,
    gateway=None,
) -> Tuple[Dict[str, Dict[str, Any]], List[str], VerificationReport]:
    """يدقق الفرضيات ويعيد (الفرضيات بعد خفض ثقة غير المدعوم، ملاحظات، التقرير)."""
    report = VerificationReport()
    pending: List[Dict[str, Any]] = []
    for key, ov in overrides.items():
        if not isinstance(ov, dict) or "base" not in ov:
            continue
        status, n = _classify(key, ov, findings)
        row = {"id": key, "label": LABELS.get(key, key), "value": ov["base"], "ref": n,
               "status": status, "note": "", "evidence": ov.get("evidence"), "cross": ov.get("cross_check")}
        report.rows.append(row)
        if status == "pending":
            pending.append(row)

    # بنود المصروفات الثابتة الموثقة: كل مبلغ منسوب لمقتطف يُطابق بمصدره
    overrides = dict(overrides)
    for i, line in enumerate((overrides.get("fixed_opex") or {}).get("breakdown") or []):
        if not line.get("ref"):
            continue
        key = f"fix:{i}"
        overrides[key] = {"base": line["amount"], "source": f"[{line['ref']}] {line.get('rationale', '')}",
                          "unit": "USD/سنة", "_mix": True}
        status, n = _classify(key, overrides[key], findings)
        row = {"id": key, "label": f"المصروفات الثابتة: {line['item']}", "value": line["amount"], "ref": n,
               "status": status, "note": "", "evidence": line.get("evidence")}
        report.rows.append(row)
        if status == "pending":
            pending.append(row)

    # أسعار منتجات المزيج: كل سعر منسوب لمقتطف يُطابق كأي فرضية (لا يغيّر الفرضيات، يظهر في جدول التدقيق)
    overrides = dict(overrides)
    for i, m in enumerate((overrides.get("price") or {}).get("mix") or []):
        if not m.get("ref"):
            continue
        key = f"mix:{i}"
        overrides[key] = {"base": m["price"], "source": f"[{m['ref']}] {m.get('rationale', '')}",
                          "unit": "USD", "_mix": True}
        status, n = _classify(key, overrides[key], findings)
        row = {"id": key, "label": f"سعر «{m['product']}» في المزيج", "value": m["price"], "ref": n,
               "status": status, "note": ""}
        report.rows.append(row)
        if status == "pending":
            pending.append(row)

    # سعر المادة الخام الذي بُنيت عليه التكلفة المتغيرة: يُطابق بمقتطفه كبقية الفرضيات
    raw = (overrides.get("var_cost") or {}).get("raw") or {}
    if raw.get("ref"):
        key = "raw:price"
        overrides[key] = {"base": raw["price"], "source": f"[{raw['ref']}] {raw.get('rationale', '')}",
                          "unit": "USD", "_mix": True}
        status, n = _classify(key, overrides[key], findings)
        row = {"id": key, "label": f"سعر المادة الخام «{raw.get('name', '')}»", "value": raw["price"], "ref": n,
               "status": status, "note": ""}
        report.rows.append(row)
        if status == "pending":
            pending.append(row)

    if pending:
        verdicts = _ask_llm(pending, overrides, findings, tracker, gateway)
        for row in pending:
            v = verdicts.get(row["id"])
            if v:
                row["status"], row["note"] = v
            else:
                row["status"], row["note"] = "unchecked", "تعذر التحقق آلياً"

    notes: List[str] = []
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in overrides.items()
           if not (isinstance(v, dict) and v.get("_mix"))}
    for row in report.rows:
        if row["status"] == "unsupported" and row["id"].startswith("fix:"):
            notes.append(f"التدقيق: {row['label']} لا يدعمه المقتطف [{row['ref']}]؛ خُفضت ثقة المصروفات الثابتة.")
            if "fixed_opex" in out:
                out["fixed_opex"]["confidence"] = "Low"
            continue
        if row["status"] == "unsupported" and row["id"].startswith(("mix:", "raw:")):
            notes.append(f"التدقيق: {row['label']} لا يدعمه المقتطف [{row['ref']}]؛ راجعه قبل الاعتماد.")
            # سعر منتج رئيسي في المزيج (20% أو أكثر من الكمية) بلا دعم من مصدره: ثقة السعر المرجح منخفضة
            if row["id"].startswith("mix:") and "price" in out:
                mix = (out["price"].get("mix") or [])
                i = int(row["id"].split(":")[1])
                if i < len(mix) and mix[i].get("share", 0) >= 0.2 and out["price"].get("confidence") != "Low":
                    out["price"]["confidence"] = "Low"
                    out["price"]["source"] = f"{out['price'].get('source', '')} | ⚠ التدقيق: {row['label']} لا يدعمه مصدره"
                    notes.append("التدقيق: خُفضت ثقة سعر البيع المرجح إلى منخفضة لأن سعر منتج رئيسي فيه غير مدعوم بمصدره.")
            continue
        if row["status"] == "unsupported":
            ov = out[row["id"]]
            ov["confidence"] = "Low"
            ov["source"] = f"{ov.get('source', '')} | ⚠ التدقيق: المقتطف [{row['ref']}] لا يدعم الرقم ({row['note']})"
            notes.append(f"التدقيق: «{row['label']}» نُسب إلى المقتطف [{row['ref']}] الذي لا يدعمه؛ خُفضت ثقته إلى منخفضة.")
    return out, notes, report


def _ask_llm(rows: List[Dict[str, Any]], overrides: Dict[str, Dict[str, Any]], findings: List[Dict[str, Any]],
             tracker, gateway) -> Dict[str, Tuple[str, str]]:
    if gateway is None:
        try:
            from utils.llm_gateway import LLMGateway
            gateway = LLMGateway()
        except Exception:  # noqa: BLE001
            return {}
    if not gateway.available_any():
        return {}
    items = []
    for r in rows:
        ov, f = overrides[r["id"]], findings[r["ref"] - 1]
        items.append(f"- id: {r['id']} | الفرضية: {r['label']} | القيمة: {ov['base']} {ov.get('unit', '')}\n"
                     f"  تبرير المحلل: {str(ov.get('source', ''))[:300]}\n"
                     f"  المقتطف [{r['ref']}] {f.get('title', '')}: {(f.get('content') or '')[:1200]}")
    try:
        from utils.llm_gateway import ask_json
        data = ask_json(gateway, prompt="\n\n".join(items), system_prompt=VERIFY_PROMPT, tracker=tracker)
    except Exception as exc:  # noqa: BLE001
        logger.warning("تعذر تدقيق الفرضيات بالنموذج اللغوي: %s", exc)
        return {}
    out: Dict[str, Tuple[str, str]] = {}
    for it in data.get("items") or []:
        st = it.get("status")
        if it.get("id") and st in ("derived", "unsupported"):
            out[str(it["id"])] = (st, str(it.get("note") or "")[:200])
    return out
