"""
finance_core.py — النواة الحسابية للنموذج المالي (نسخة بايثون مطابقة لمنطق ملف الإكسيل).

الغرض:
  1) حساب جداول الحساسية والسيناريوهات التي تُكتب كقيم في ورقة Sensitivity.
  2) تغذية العرض التقديمي وملخص تليجرام بأرقام حقيقية بدلاً من أرقام مختلقة.
  3) الاختبار: تتم مقارنة نتائج هذه النواة بنتائج الإكسيل بعد إعادة حسابه (tests/).

أي تعديل على منطق الصيغ في finance.py يجب أن يُعكس هنا، واختبار التطابق سيكشف أي اختلاف.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional

HORIZON = 5  # عدد سنوات التشغيل الصريحة (السنة 0 = الاستثمار)


@dataclass(frozen=True)
class Params:
    """القيم الفعّالة لسيناريو واحد (ما يظهر في عمود Active في سجل الفرضيات)."""
    capex: float          # إجمالي النفقات الرأسمالية (دولار) — تُصرف في السنة 0
    capacity: float       # الطاقة الإنتاجية السنوية (وحدات)
    util_y1: float        # نسبة استغلال الطاقة في السنة 1
    util_step: float      # الزيادة السنوية في الاستغلال (نقاط مئوية)
    util_max: float       # سقف الاستغلال
    price: float          # سعر بيع الوحدة في السنة 1
    price_growth: float   # نمو السعر السنوي
    var_cost: float       # التكلفة المتغيرة للوحدة في السنة 1
    fixed_opex: float     # المصروفات الثابتة السنوية في السنة 1
    inflation: float      # تضخم التكاليف
    wacc: float           # معدل الخصم
    debt_share: float     # نسبة التمويل بالدين من CapEx
    interest: float       # سعر الفائدة
    tenor: int            # مدة السداد (سنوات) — أقساط أصل متساوية
    tax: float            # معدل ضريبة الدخل
    dep_life: int         # العمر الإنتاجي للإهلاك (قسط ثابت)
    nwc_pct: float        # رأس المال العامل كنسبة من الإيراد
    terminal_g: float     # نمو القيمة النهائية (Gordon)
    grace: int = 1        # فترة سماح (فوائد فقط) قبل بدء سداد أصل الدين


def irr(cashflows: List[float], lo: float = -0.95, hi: float = 10.0) -> Optional[float]:
    """معدل العائد الداخلي بالتنصيف. يعيد None إن لم يوجد تغيّر إشارة."""
    def f(r: float) -> float:
        return sum(cf / (1.0 + r) ** t for t, cf in enumerate(cashflows))

    f_lo, f_hi = f(lo), f(hi)
    if f_lo == 0:
        return lo
    if f_hi == 0:
        return hi
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2.0
        f_mid = f(mid)
        if abs(f_mid) < 1e-9:
            return mid
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2.0


def run_model(p: Params) -> Dict:
    """ينفّذ النموذج ويعيد السلاسل الزمنية (فهرس 0..5) والمؤشرات."""
    n = HORIZON
    z = lambda: [0.0] * (n + 1)  # noqa: E731

    util, vol, price, rev, vcu, varc, fixed = z(), z(), z(), z(), z(), z(), z()
    ebitda, dep, ebit = z(), z(), z()
    d_open, repay, d_close, interest = z(), z(), z(), z()
    ebt, tax, ni = z(), z(), z()
    nwc, dnwc, capex, utax = z(), z(), z(), z()
    fcf, tv, fcf_tv = z(), z(), z()
    cfads, ds, eq = z(), z(), z()
    dscr: List[Optional[float]] = [None] * (n + 1)

    debt0 = p.capex * p.debt_share
    d_close[0] = debt0
    capex[0] = p.capex
    # رأس المال العامل للسنة الأولى (مخزون الخام والذمم) يُموَّل قبل بدء البيع، فهو جزء من الاستثمار الأولي:
    # يظهر في السنة 0 ضمن الاحتياج التمويلي، فلا تنهار تغطية خدمة الدين في السنة 1 بسببه.
    rev1 = p.capacity * min(p.util_max, p.util_y1) * p.price
    nwc[0] = rev1 * p.nwc_pct
    dnwc[0] = nwc[0]
    fcf[0] = -p.capex - dnwc[0]
    eq[0] = -p.capex - dnwc[0] + debt0

    for t in range(1, n + 1):
        util[t] = min(p.util_max, p.util_y1 + (t - 1) * p.util_step)
        vol[t] = p.capacity * util[t]
        price[t] = p.price * (1 + p.price_growth) ** (t - 1)
        rev[t] = vol[t] * price[t]
        vcu[t] = p.var_cost * (1 + p.inflation) ** (t - 1)
        varc[t] = vol[t] * vcu[t]
        fixed[t] = p.fixed_opex * (1 + p.inflation) ** (t - 1)
        ebitda[t] = rev[t] - varc[t] - fixed[t]
        dep[t] = p.capex / p.dep_life if t <= p.dep_life else 0.0
        ebit[t] = ebitda[t] - dep[t]

        d_open[t] = d_close[t - 1]
        repay[t] = min(d_open[t], debt0 / p.tenor) if p.grace < t <= p.grace + p.tenor else 0.0
        d_close[t] = d_open[t] - repay[t]
        interest[t] = d_open[t] * p.interest

        ebt[t] = ebit[t] - interest[t]
        tax[t] = max(0.0, ebt[t]) * p.tax
        ni[t] = ebt[t] - tax[t]

        nwc[t] = rev[t] * p.nwc_pct
        dnwc[t] = nwc[t] - nwc[t - 1]
        utax[t] = max(0.0, ebit[t]) * p.tax
        fcf[t] = ebitda[t] - utax[t] - dnwc[t]

        cfads[t] = ebitda[t] - tax[t] - dnwc[t]
        ds[t] = interest[t] + repay[t]
        dscr[t] = (cfads[t] / ds[t]) if ds[t] != 0 else None
        eq[t] = cfads[t] - interest[t] - repay[t]

    # القيمة النهائية لا تكون سالبة: المالك يوقف مشروعاً يخسر بدل تشغيله إلى ما لا نهاية
    tv[n] = max(0.0, fcf[n] * (1 + p.terminal_g) / (p.wacc - p.terminal_g)) if p.wacc > p.terminal_g else 0.0
    for t in range(n + 1):
        fcf_tv[t] = fcf[t] + tv[t]

    df = [1.0 / (1 + p.wacc) ** t for t in range(n + 1)]
    npv_explicit = sum(fcf[t] * df[t] for t in range(n + 1))
    pv_tv_total = sum(tv[t] * df[t] for t in range(n + 1))
    npv_tv = npv_explicit + pv_tv_total

    # فترة الاسترداد (على التدفق بدون قيمة نهائية) مع استيفاء خطي داخل السنة
    cum = [fcf[0]]
    for t in range(1, n + 1):
        cum.append(cum[-1] + fcf[t])
    payback: Optional[float] = None
    for t in range(1, n + 1):
        if cum[t - 1] < 0 <= cum[t]:
            payback = (t - 1) + (-cum[t - 1]) / fcf[t]
            break
    # إن لم يُسترد رأس المال خلال الأفق: تقدير بامتداد تدفق السنة الأخيرة ثابتاً بلا نمو (تقدير متحفظ)،
    # حتى لا تظهر كل النتائج «أكثر من 5 سنوات» دون رقم. None إن كان التدفق الأخير غير موجب أو تجاوز 30 سنة.
    payback_est: Optional[float] = payback
    if payback is None and fcf[n] > 0 and cum[n] < 0:
        est = n + (-cum[n]) / fcf[n]
        payback_est = est if est <= 30 else None

    dscr_vals = [d for d in dscr[1:] if d is not None]
    margin_y3 = ebitda[3] / rev[3] if rev[3] else 0.0
    be_units = (p.fixed_opex / (p.price - p.var_cost)) if p.price > p.var_cost else None
    be_util = (be_units / p.capacity) if (be_units is not None and p.capacity) else None

    return {
        "series": {
            "util": util, "vol": vol, "price": price, "rev": rev, "varc": varc, "fixed": fixed,
            "ebitda": ebitda, "dep": dep, "ebit": ebit, "interest": interest, "repay": repay,
            "d_close": d_close, "tax": tax, "ni": ni, "fcf": fcf, "tv": tv, "cfads": cfads,
            "ds": ds, "dscr": dscr, "eq": eq, "cum": cum,
        },
        "metrics": {
            "npv_explicit": npv_explicit,
            "npv_tv": npv_tv,
            # حصة القيمة النهائية من NPV (حتى 100%)، و tv_dependent = الموجب كله من القيمة النهائية
            "tv_share": min(1.0, pv_tv_total / npv_tv) if npv_tv > 0 else None,
            "tv_dependent": npv_explicit < 0 < npv_tv,
            "irr_explicit": irr(fcf),
            "irr_tv": irr(fcf_tv),
            "irr_equity": irr(eq),
            "payback": payback,  # None => أكثر من 5 سنوات
            "payback_est": payback_est,  # مثل payback، وبعد الأفق تقدير بامتداد تدفق السنة 5
            "min_dscr": min(dscr_vals) if dscr_vals else None,
            "avg_dscr": (sum(dscr_vals) / len(dscr_vals)) if dscr_vals else None,
            "ebitda_margin_y3": margin_y3,
            "revenue_y1": rev[1],
            "revenue_y5": rev[5],
            "ebitda_y5": ebitda[5],
            "capex": p.capex,
            "initial_wc": nwc[0],
            "total_investment": p.capex + nwc[0],   # الاحتياج التمويلي: النفقات الرأسمالية + رأس المال العامل الأولي
            "break_even_util": be_util,
        },
    }


# ---------------------------------------------------------------------------
# الحساسية والسيناريوهات (تُكتب كقيم ثابتة في ورقة Sensitivity)
# ---------------------------------------------------------------------------
def scale(p: Params, *, price: float = 1.0, volume: float = 1.0, var_cost: float = 1.0,
          fixed: float = 1.0, capex: float = 1.0, wacc_shift: float = 0.0) -> Params:
    return replace(
        p,
        price=p.price * price,
        capacity=p.capacity * volume,
        var_cost=p.var_cost * var_cost,
        fixed_opex=p.fixed_opex * fixed,
        capex=p.capex * capex,
        wacc=p.wacc + wacc_shift,
    )


def grid_price_volume(p: Params, steps=(-0.2, -0.1, 0.0, 0.1, 0.2)) -> Dict:
    """شبكة NPV (شاملة القيمة النهائية): السعر (صفوف) × الحجم (أعمدة)."""
    rows = []
    for ps in steps:
        row = []
        for vs in steps:
            m = run_model(scale(p, price=1 + ps, volume=1 + vs))["metrics"]
            row.append(m["npv_tv"])
        rows.append(row)
    return {"steps": list(steps), "values": rows}


def tornado(p: Params, delta: float = 0.10) -> List[Dict]:
    """أثر تغيير ±delta في كل متغير على NPV (شاملة القيمة النهائية)، مرتبة تنازلياً بالأثر."""
    base = run_model(p)["metrics"]["npv_tv"]
    cases = [
        ("سعر البيع", dict(price=1 - delta), dict(price=1 + delta)),
        ("حجم المبيعات", dict(volume=1 - delta), dict(volume=1 + delta)),
        ("التكلفة المتغيرة", dict(var_cost=1 + delta), dict(var_cost=1 - delta)),
        ("المصروفات الثابتة", dict(fixed=1 + delta), dict(fixed=1 - delta)),
        ("النفقات الرأسمالية", dict(capex=1 + delta), dict(capex=1 - delta)),
        ("معدل الخصم (±1 نقطة)", dict(wacc_shift=+0.01), dict(wacc_shift=-0.01)),
    ]
    out = []
    for label, bad, good in cases:
        lo = run_model(scale(p, **bad))["metrics"]["npv_tv"]
        hi = run_model(scale(p, **good))["metrics"]["npv_tv"]
        out.append({"label": label, "low": lo, "high": hi, "base": base, "swing": abs(hi - lo)})
    out.sort(key=lambda r: r["swing"], reverse=True)
    return out


# ---------------------------------------------------------------------------
# الحساسية العكسية: كم يجب أن يتغير الافتراض حتى يتغير المؤشر بنسبة محددة؟
# ---------------------------------------------------------------------------
# (المفتاح، الاسم، طريقة التغيير): "mult" تغيير نسبي، "pts" إزاحة بالنقاط المئوية (معدل الخصم)
REVERSE_VARS = [
    ("price", "سعر البيع", "mult"),
    ("volume", "حجم المبيعات", "mult"),
    ("var_cost", "التكلفة المتغيرة للوحدة", "mult"),
    ("fixed", "المصروفات الثابتة", "mult"),
    ("capex", "النفقات الرأسمالية", "mult"),
    ("wacc", "معدل الخصم", "pts"),
]


def _apply(p: Params, key: str, c: float) -> Params:
    if key == "wacc":
        return scale(p, wacc_shift=c)
    return scale(p, **{key: 1.0 + c})


def _base_value(p: Params, key: str) -> float:
    return {"price": p.price, "volume": p.capacity * p.util_y1, "var_cost": p.var_cost,
            "fixed": p.fixed_opex, "capex": p.capex, "wacc": p.wacc}[key]


def _solve(f, target: float, sign: int, limit: float, steps: int = 300) -> Optional[float]:
    """أصغر تغيير c في الاتجاه sign (حتى limit) يبلغ عنده f(c) القيمة target. None إن لم يبلغها."""
    f0 = f(0.0)
    if f0 is None:
        return None
    prev_c, prev_v = 0.0, f0
    for k in range(1, steps + 1):
        c = sign * limit * k / steps
        v = f(c)
        if v is None:
            return None
        if (prev_v - target) * (v - target) <= 0:
            lo, hi, vlo = prev_c, c, prev_v
            for _ in range(60):
                mid = (lo + hi) / 2
                vm = f(mid)
                if vm is None:
                    return None
                if (vlo - target) * (vm - target) <= 0:
                    hi = mid
                else:
                    lo, vlo = mid, vm
            return (lo + hi) / 2
        prev_c, prev_v = c, v
    return None


def reverse_sensitivity(p: Params, top: int = 3, drop: float = 0.30) -> List[Dict]:
    """لأهم `top` افتراضات (بأثرها على NPV): التغير اللازم في الافتراض حتى ينخفض NPV أو IRR بنسبة `drop`،
    والتغير الذي يصل عنده NPV إلى الصفر (نقطة التعادل). إن كان NPV الأساس غير موجب يُحسب التغير اللازم
    في الاتجاه المعاكس لبلوغ الصفر."""
    base = run_model(p)["metrics"]
    npv0, irr0 = base["npv_tv"], base["irr_tv"]
    ranked = []
    for key, label, kind in REVERSE_VARS:
        d = 0.01 if kind == "pts" else 0.10
        lo = run_model(_apply(p, key, -d))["metrics"]["npv_tv"]
        hi = run_model(_apply(p, key, +d))["metrics"]["npv_tv"]
        ranked.append((abs(hi - lo), key, label, kind, -1 if lo < hi else 1))
    ranked.sort(reverse=True)

    out = []
    for swing, key, label, kind, adverse in ranked[:top]:
        if kind == "pts":
            limit = 0.40 if adverse > 0 else max(0.0, p.wacc - p.terminal_g - 0.0005)
        else:
            limit = 0.99 if adverse < 0 else 9.0

        def npv(c, key=key):
            return run_model(_apply(p, key, c))["metrics"]["npv_tv"]

        def irr_(c, key=key):
            return run_model(_apply(p, key, c))["metrics"]["irr_tv"]

        row: Dict = {"key": key, "label": label, "kind": kind, "base_value": _base_value(p, key),
                     "adverse": "up" if adverse > 0 else "down", "swing": swing,
                     "npv_drop": None, "irr_drop": None, "npv_zero": None, "npv_negative": npv0 <= 0}
        if npv0 > 0:
            row["npv_drop"] = _solve(npv, npv0 * (1 - drop), adverse, limit)
            row["npv_zero"] = _solve(npv, 0.0, adverse, limit)
        else:  # المشروع سالب أصلاً: كم يلزم من تحسن لبلوغ التعادل؟
            fav_limit = (max(0.0, p.wacc - p.terminal_g - 0.0005) if adverse > 0 else 0.40) if kind == "pts" \
                else (0.99 if adverse > 0 else 9.0)
            row["npv_zero"] = _solve(npv, 0.0, -adverse, fav_limit)
        if irr0 is not None and irr0 > 0:
            row["irr_drop"] = _solve(irr_, irr0 * (1 - drop), adverse, limit)
        for k in ("npv_drop", "irr_drop", "npv_zero"):
            c = row[k]
            row[k + "_value"] = None if c is None else (
                row["base_value"] + c if kind == "pts" else row["base_value"] * (1 + c))
        out.append(row)
    return out


# المفتاح ← (الوصف، النطاق الأدنى والأعلى للبحث كمضاعف للقيمة الحالية أو قيمة مطلقة)
BREAKEVEN_KEYS: Dict[str, str] = {
    "price": "سعر بيع الوحدة", "var_cost": "التكلفة المتغيرة للوحدة", "capacity": "الطاقة الإنتاجية",
    "util_y1": "الاستغلال في السنة 1", "util_step": "الزيادة السنوية في الاستغلال",
    "fixed_opex": "المصروفات الثابتة", "capex": "النفقات الرأسمالية", "nwc_pct": "رأس المال العامل",
    "interest": "سعر الفائدة",
}


def _bounds(p: Params, key: str) -> tuple:
    v = float(getattr(p, key))
    if key == "util_y1":
        return 0.01, max(0.01, p.util_max)
    if key == "util_step":
        return 0.0, 0.5
    if key == "nwc_pct":
        return 0.0, 1.0
    if key == "interest":
        return 0.0, 0.6
    if key == "var_cost":
        return 0.0, max(p.price, v) * 2
    return max(v / 50, 1e-9), max(v * 20, 1.0)


def breakeven(p: Params, key: str, steps: int = 80) -> Dict[str, Any]:
    """حد الجدوى لافتراض واحد: قيمته التي يصبح عندها صافي القيمة الحالية صفراً، مع بقاء الباقي كما هو.

    يعيد {"key", "value" (أو None)، "better": "higher"|"lower"، "status"}:
      status = "threshold" (وُجد الحد)، "always" (موجب في كل النطاق)، "never" (لا يصبح موجباً في النطاق).
    """
    lo, hi = _bounds(p, key)

    def npv(v: float) -> float:
        return run_model(replace(p, **{key: v}))["metrics"]["npv_tv"]

    a, b = npv(lo), npv(hi)
    better = "higher" if b >= a else "lower"
    if min(a, b) > 0:
        return {"key": key, "value": None, "better": better, "status": "always"}
    if max(a, b) <= 0:
        return {"key": key, "value": None, "better": better, "status": "never"}
    # أول تغيّر في الإشارة على شبكة منتظمة، ثم تنصيف
    prev_v, prev_n = lo, a
    for k in range(1, steps + 1):
        v = lo + (hi - lo) * k / steps
        n = npv(v)
        if prev_n * n <= 0:
            x0, x1, n0 = prev_v, v, prev_n
            for _ in range(50):
                mid = (x0 + x1) / 2
                nm = npv(mid)
                if n0 * nm <= 0:
                    x1 = mid
                else:
                    x0, n0 = mid, nm
            return {"key": key, "value": (x0 + x1) / 2, "better": better, "status": "threshold"}
        prev_v, prev_n = v, n
    return {"key": key, "value": None, "better": better, "status": "never"}


def payback_text(m: Dict[str, Any]) -> str:
    """نص فترة الاسترداد: داخل الأفق رقم محسوب، وبعده تقدير موسوم، وإلا «لا يُسترد»."""
    pb, est = m.get("payback"), m.get("payback_est")
    if pb is not None:
        return f"{pb:.1f} سنة"
    if est is not None:
        return f"نحو {est:.1f} سنة (تقدير بامتداد تدفق السنة {HORIZON})"
    return f"أكثر من {HORIZON} سنوات (لا يُسترد بتدفق السنة {HORIZON})"


def describe_reverse(r: Dict, which: str = "npv_drop", drop: float = 0.30) -> str:
    """جملة عربية تشرح نتيجة صف واحد من الحساسية العكسية."""
    c = r.get(which)
    target = {"npv_drop": f"ينخفض صافي القيمة الحالية {drop:.0%}", "irr_drop": f"ينخفض معدل العائد الداخلي {drop:.0%}",
              "npv_zero": "يصل صافي القيمة الحالية إلى الصفر"}[which]
    if r.get("npv_negative") and which == "npv_zero":
        target = "يرتفع صافي القيمة الحالية إلى الصفر"
    if c is None:
        return f"لا {target} بأي تغيّر معقول في {r['label']}"
    if r["kind"] == "pts":
        mag = f"{abs(c) * 100:.1f} نقطة مئوية"
    else:
        mag = f"{abs(c):.0%}" if abs(c) >= 0.01 else f"{abs(c):.1%}"
    verb = ("ارتفاع" if c > 0 else "انخفاض")
    return f"يكفي {verb} {r['label']} بمقدار {mag} حتى {target}"


def _fmt_threshold(v: float, kind: str, unit: str) -> str:
    if kind == "pts":
        return f"{v:.1%}"
    txt = f"{v:,.2f}" if abs(v) < 1000 else f"{v:,.0f}"
    return f"{txt} {unit}".strip()


def _money_neg(v: float) -> str:
    """المبلغ السالب بين قوسين (اتجاه علامة الطرح ينقلب داخل السطر العربي)."""
    return f"({abs(v):,.0f}) دولار" if v < 0 else f"{v:,.0f} دولار"


def failure_conditions(p: Params, scenarios: Optional[Dict[str, Dict[str, Any]]] = None,
                       units: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """شروط فشل المشروع: الظروف التي تنقلب عندها المؤشرات إلى سلبية، بقيم حدّية محسوبة من النموذج نفسه.

    لكل افتراض رئيسي: القيمة التي يصبح عندها صافي القيمة الحالية سالباً (مع ثبات البقية)، مرتبة من الأقرب
    (الأخطر) إلى الأبعد. ثم شروط تشغيلية: استغلال التعادل، تغطية خدمة الدين، الاعتماد على القيمة النهائية،
    والسيناريو المتشائم. كل شرط: text، severity (high|medium|low)، وللافتراضات key وthreshold وchange."""
    units = units or {}
    base = run_model(p)["metrics"]
    npv0 = base["npv_tv"]
    out: List[Dict[str, Any]] = []
    if npv0 <= 0:
        out.append({"key": "base", "severity": "high",
                    "text": f"صافي القيمة الحالية سالب بالفرضيات الحالية نفسها: {_money_neg(npv0)}. "
                            "المشروع لا يغطي تكلفة رأس المال ما لم تتحسن فرضياته."})
        # ما الذي يلزم كي يبلغ المشروع التعادل؟ التحسن اللازم في كل افتراض وحده (مع ثبات البقية)
        for r in reverse_sensitivity(p):
            c = r.get("npv_zero")
            if c is None:
                continue
            kind, key = r["kind"], r["key"]
            unit = "دولار" if key in ("fixed", "capex") else units.get(
                {"price": "price", "volume": "capacity", "var_cost": "var_cost"}.get(key, ""), "")
            mag = f"{abs(c) * 100:.1f} نقطة مئوية" if kind == "pts" else f"{abs(c):.0%}"
            name = r["label"] + (" في السنة الأولى" if key == "volume" else "")
            out.append({"key": f"needs_{key}", "severity": "high" if abs(c) > 0.25 else "medium",
                        "text": f"لا يبلغ صافي القيمة الحالية الصفر إلا إذا {'ارتفع' if c > 0 else 'انخفض'} {name} إلى "
                                f"{_fmt_threshold(r['npv_zero_value'], kind, unit)} ({'ارتفاع' if c > 0 else 'انخفاض'} "
                                f"{mag} عن الأساس) مع ثبات بقية الافتراضات."})
    else:
        rows = []
        for key, label, kind in REVERSE_VARS:
            d = 0.01 if kind == "pts" else 0.10
            lo = run_model(_apply(p, key, -d))["metrics"]["npv_tv"]
            hi = run_model(_apply(p, key, +d))["metrics"]["npv_tv"]
            adverse = -1 if lo < hi else 1
            if kind == "pts":
                limit = 0.40 if adverse > 0 else max(0.0, p.wacc - p.terminal_g - 0.0005)
            else:
                limit = 0.99 if adverse < 0 else 9.0
            c = _solve(lambda x, key=key: run_model(_apply(p, key, x))["metrics"]["npv_tv"], 0.0, adverse, limit)
            if c is None:
                continue
            bv = _base_value(p, key)
            value = bv + c if kind == "pts" else bv * (1 + c)
            unit = "" if key in ("fixed", "capex") else units.get({"price": "price", "volume": "capacity",
                                                                  "var_cost": "var_cost"}.get(key, ""), "")
            if key in ("fixed", "capex"):
                unit = "دولار"
            mag = f"{abs(c) * 100:.1f} نقطة مئوية" if kind == "pts" else f"{abs(c):.0%}"
            name = label + (" في السنة الأولى" if key == "volume" else "")
            closeness = abs(c) * (5 if kind == "pts" else 1)   # نقطة واحدة في معدل الخصم ≈ 5% في غيره
            sev = "high" if closeness < 0.10 else ("medium" if closeness < 0.25 else "low")
            rows.append((closeness, {
                "key": key, "label": label, "kind": kind, "change": c, "threshold": value, "severity": sev,
                "text": f"إذا {'ارتفع' if c > 0 else 'انخفض'} {name} إلى {_fmt_threshold(value, kind, unit)} "
                        f"({'ارتفاع' if c > 0 else 'انخفاض'} {mag} عن الأساس) مع ثبات بقية الافتراضات، "
                        "يصبح صافي القيمة الحالية سالباً.",
            }))
        out += [r for _, r in sorted(rows, key=lambda t: t[0])]
    be = base.get("break_even_util")
    if be is not None:
        if be > p.util_max:
            out.append({"key": "break_even", "severity": "high",
                        "text": f"حتى بأقصى استغلال مفترض للطاقة ({p.util_max:.0%}) لا تغطي الإيرادات المصروفات الثابتة "
                                f"(يلزم {be:.0%}): خسارة تشغيلية مستمرة."})
        else:
            out.append({"key": "break_even", "severity": "high" if be > 0.7 else "medium" if be > 0.5 else "low",
                        "text": f"إذا بقي استغلال الطاقة دون {be:.0%} (بأسعار وتكاليف السنة الأولى) تكون EBITDA سالبة، "
                                "أي خسارة تشغيلية قبل الإهلاك والفوائد."})
    dscr = base.get("min_dscr")
    if dscr is not None and dscr < 1.2:
        out.append({"key": "dscr", "severity": "high" if dscr < 1.0 else "medium",
                    "text": (f"التدفق النقدي لا يغطي خدمة الدين في سنة واحدة على الأقل (أدنى تغطية {dscr:.2f}x): "
                             "خطر تعثر في السداد ما لم يُعَد جدولة الدين أو تُخفَّض نسبته.") if dscr < 1.0 else
                            (f"أدنى تغطية لخدمة الدين {dscr:.2f}x أقل من 1.2x التي تطلبها البنوك عادة: "
                             "أي انخفاض إضافي في التدفق يضع المشروع تحت ضغط السداد.")})
    if base.get("tv_dependent"):
        out.append({"key": "terminal", "severity": "high",
                    "text": f"إذا توقف المشروع بعد السنة {HORIZON} (لا قيمة نهائية) يكون صافي القيمة الحالية سالباً "
                            f"بقيمة {_money_neg(base['npv_explicit'])}، فالنتيجة الموجبة تعتمد كلياً على الاستمرار بعدها."})
    down = ((scenarios or {}).get("Downside") or {}).get("npv_tv")
    if down is not None and down < 0 < npv0:
        out.append({"key": "downside", "severity": "medium",
                    "text": f"في السيناريو المتشائم (تراجع الافتراضات معاً) يصبح صافي القيمة الحالية سالباً: {_money_neg(down)}."})
    rank = {"high": 0, "medium": 1, "low": 2}
    return sorted(out, key=lambda c: rank.get(c.get("severity"), 1))   # ترتيب مستقر: الأقرب أولاً داخل كل درجة
