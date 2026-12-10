"""
report_pdf.py — يبني التقرير المفصل لبيانات المشروع كملف PDF عربي أنيق بخلفية بيضاء وألوان فاتحة.

الاتجاه من اليمين لليسار يُعالَج يدوياً: نلفّ السطور على النص المنطقي، ثم نرتّب كل سطر بصرياً
(تشكيل الحروف عبر arabic_reshaper وخوارزمية الاتجاه عبر python-bidi). الخط Tajawal مضمّن في الملف
فيظهر التقرير بالشكل نفسه على أي جهاز.
"""
from __future__ import annotations

import datetime as _dt
import html
import io
import re
import unicodedata
from urllib.parse import unquote
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import arabic_reshaper
from bidi.algorithm import get_display
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Flowable, Frame, KeepTogether, NextPageTemplate,
                                PageBreak, PageTemplate, Spacer, Table, TableStyle)

import config_branding as brand
from utils.text_fix import fix_mojibake  # noqa: F401  (يُعاد تصديره)
from agents.study_team import SECTIONS
from utils.sector_sources import classify, source_plan

BODY_SECTIONS = ("market", "technical", "legal", "hr", "value_chain")

# ---------------------------------------------------------------------------
# الهوية: ألوان فاتحة على ورق أبيض دائماً
# ---------------------------------------------------------------------------
INK = HexColor("#3B4350")        # نص المتن: رمادي أردوازي مريح، ليس أسود
HEAD = HexColor("#2C4A6E")       # العناوين: كحلي متوسط
GOLD = HexColor("#B08D57")       # الوسوم الصغيرة والأرقام
GOLD_LINE = HexColor("#E6D9C3")
GOLD_PALE = HexColor("#FBF7F0")
BLUE_PALE = HexColor("#EEF3F9")
BLUE_SOFT = HexColor("#DCE6F2")
ROW_ALT = HexColor("#F8FAFC")
BORDER = HexColor("#E3E8EF")
MUTED = HexColor("#7A8494")
GREEN, GREEN_PALE = HexColor("#2E7D5B"), HexColor("#EAF6EF")
AMBER, AMBER_PALE = HexColor("#A86A12"), HexColor("#FDF5E6")
ROSE, ROSE_PALE = HexColor("#B4474B"), HexColor("#FCEEEE")
CONCL = HexColor("#8A6A2F")      # وسم «استنتاج:» (ذهبي أغمق ليُقرأ داخل المتن)

VERDICT_COLORS = {"GO": (GREEN, GREEN_PALE), "CONDITIONAL": (AMBER, AMBER_PALE), "NO_GO": (ROSE, ROSE_PALE)}
CONF_AR = {"High": "مرتفعة", "Medium": "متوسطة", "Low": "منخفضة", "Policy": "قرار المستثمر"}

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
FONT, FONT_BOLD, FONT_MED = "Tajawal", "Tajawal-Bold", "Tajawal-Medium"
_fonts_ready = False


def _register_fonts() -> None:
    global _fonts_ready
    if _fonts_ready:
        return
    pdfmetrics.registerFont(TTFont(FONT, str(FONT_DIR / "Tajawal-Regular.ttf")))
    pdfmetrics.registerFont(TTFont(FONT_BOLD, str(FONT_DIR / "Tajawal-Bold.ttf")))
    pdfmetrics.registerFont(TTFont(FONT_MED, str(FONT_DIR / "Tajawal-Medium.ttf")))
    # Tajawal لا يحوي بعض أشكال العرض المنفصلة (Isolated)؛ نعيدها للحرف الأصلي الذي يُرسم منفصلاً أصلاً
    cmap = pdfmetrics.getFont(FONT).face.charToGlyph
    for c in list(range(0xFB50, 0xFE00)) + list(range(0xFE70, 0xFEFD)):
        if c not in cmap:
            parts = unicodedata.decomposition(chr(c)).split()
            if parts and parts[0].startswith("<"):
                _FALLBACK[c] = "".join(chr(int(x, 16)) for x in parts[1:])
    _fonts_ready = True


_FALLBACK: Dict[int, str] = {}


def _shape(s: str) -> str:
    return arabic_reshaper.reshape(s).translate(_FALLBACK)


# ---------------------------------------------------------------------------
# تنظيف النص القادم من الوكلاء والبحث
# ---------------------------------------------------------------------------
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍⃣]")
_TAGS = re.compile(r"<[^>]+>")


def clean(text: Any) -> str:
    s = html.unescape(_TAGS.sub("", str(text or "")))
    s = _EMOJI.sub("", fix_mojibake(s))
    return s.replace("‏", "").replace("‎", "").replace("\t", " ")


def short_title(project: str, plan: Optional[Dict[str, Any]] = None, limit: int = 70) -> str:
    """اسم مختصر للمشروع: من وكيل التخطيط إن وجد، وإلا أول جملة من الوصف."""
    t = clean((plan or {}).get("project_title") or "").strip()
    if not t:
        t = re.split(r"[.:؛\n]|\s\(|،\s*(?:يتفق|ويستطيع|مصادر)", clean(project).strip(), maxsplit=1)[0].strip()
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0] + "…"
    return t or "مشروع جديد"


# ---------------------------------------------------------------------------
# محرك النص من اليمين لليسار
# ---------------------------------------------------------------------------
_AR = re.compile("[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]")
_LTR = re.compile(r"[A-Za-z0-9À-ɏ]")
_BOLD = re.compile(r"\*\*(.+?)\*\*")


_REFTOK = re.compile(r"[(\[]?\[\d{1,3}\][)\].,،:;؛]*")   # إحالة مثل [2]. تتبع اتجاه ما حولها


class _Tok:
    __slots__ = ("raw", "font", "size", "color", "w", "kind")

    def __init__(self, raw: str, font: str, size: float, color):
        self.raw, self.font, self.size, self.color = raw, font, size, color
        self.kind = "R" if _AR.search(raw) else ("N" if _REFTOK.fullmatch(raw) or not _LTR.search(raw) else "L")
        self.w = pdfmetrics.stringWidth(_shape(raw), font, size)


def _tokens(text: str, font: str, bold_font: str, size: float, color, bold_color=None) -> List[_Tok]:
    out: List[_Tok] = []
    pos = 0
    segs: List[Tuple[str, bool]] = []
    for m in _BOLD.finditer(text):
        segs.append((text[pos:m.start()], False))
        segs.append((m.group(1), True))
        pos = m.end()
    segs.append((text[pos:], False))
    words: List[Tuple[str, bool]] = [(w, b) for seg, b in segs for w in seg.replace("**", "").split()]
    i = 0
    while i < len(words):
        w, b = words[i]
        core = w.strip("«»\"'()[]:،,.؛")
        if core == "استنتاج" and (w.endswith(":") or (i + 1 < len(words) and words[i + 1][0].startswith(":"))):
            # وسم الاستنتاج: ذهبي عريض يميّزه عن الحقائق الموثقة بإحالات
            out.append(_Tok(w, bold_font, size, CONCL))
        elif core in ("تعذّر", "تعذر") and i + 1 < len(words) and words[i + 1][0].startswith("التحقق"):
            out.append(_Tok(w, bold_font, size, ROSE))
            out.append(_Tok(words[i + 1][0], bold_font, size, ROSE))
            i += 1
        else:
            out.append(_Tok(w, bold_font if b else font, size, (bold_color or color) if b else color))
        i += 1
    return out


def _split_long(tok: _Tok, width: float) -> List[_Tok]:
    if tok.w <= width:
        return [tok]
    parts, cur = [], ""
    for ch in tok.raw:
        if cur and pdfmetrics.stringWidth(cur + ch, tok.font, tok.size) > width:
            parts.append(cur)
            cur = ""
        cur += ch
    if cur:
        parts.append(cur)
    return [_Tok(p, tok.font, tok.size, tok.color) for p in parts]


def _wrap(toks: List[_Tok], width: float) -> List[List[_Tok]]:
    lines: List[List[_Tok]] = []
    cur: List[_Tok] = []
    cur_w = 0.0
    for t0 in toks:
        for t in _split_long(t0, width):
            sp = pdfmetrics.stringWidth(" ", t.font, t.size)
            add = t.w + (sp if cur else 0)
            if cur and cur_w + add > width:
                lines.append(cur)
                cur, cur_w = [t], t.w
            else:
                cur.append(t)
                cur_w += add
    if cur:
        lines.append(cur)
    return lines


def _line_width(line: List[_Tok]) -> float:
    return sum(t.w for t in line) + sum(pdfmetrics.stringWidth(" ", t.font, t.size) for t in line[1:])


# مصادر الملف (رقم الإحالة ← المصدر) والإحالات المرسومة في الصفحة الحالية، لتذييل كل صفحة بمصادرها
_SRC: Dict[int, Dict[str, Any]] = {}
_PAGE_REFS: set = set()
_REF = re.compile(r"\[(\d{1,3})\]")


def _refs_in(raw: str) -> List[int]:
    return [int(n) for n in _REF.findall(raw) if int(n) in _SRC]


def _draw_line(canv, line: List[_Tok], right_x: float, y: float) -> None:
    """يرسم سطراً منطقياً مرتباً بصرياً بدءاً من الحافة اليمنى."""
    if not line:
        return
    has_ref = False
    for t in line:
        r = _refs_in(t.raw)
        if r:
            _PAGE_REFS.update(r)
            has_ref = True
    if not has_ref and len({(t.font, t.size, str(t.color)) for t in line}) == 1:
        t = line[0]
        vis = get_display(_shape(" ".join(x.raw for x in line)), base_dir="R")
        canv.setFont(t.font, t.size)
        canv.setFillColor(t.color)
        canv.drawRightString(right_x, y, vis)
        return
    # خطوط مختلطة (غامق داخل السطر): نجمع الكلمات اللاتينية المتتالية في كتلة واحدة من اليسار لليمين
    kinds = [t.kind for t in line]
    for i, k in enumerate(kinds):
        if k == "N":
            left = next((kinds[j] for j in range(i - 1, -1, -1) if kinds[j] != "N"), "R")
            right = next((kinds[j] for j in range(i + 1, len(kinds)) if kinds[j] != "N"), "R")
            kinds[i] = "L" if left == right == "L" else "R"
    runs: List[Tuple[str, List[_Tok]]] = []
    for t, k in zip(line, kinds):
        if k == "L" and runs and runs[-1][0] == "L":
            runs[-1][1].append(t)
        else:
            runs.append((k, [t]))
    x = right_x
    for k, toks in runs:
        sp = pdfmetrics.stringWidth(" ", toks[0].font, toks[0].size)
        if k == "R":
            t = toks[0]
            x -= t.w
            canv.setFont(t.font, t.size)
            canv.setFillColor(t.color)
            canv.drawString(x, y, get_display(_shape(t.raw), base_dir="R"))
            r = _refs_in(t.raw)
            if r and _SRC[r[0]].get("url"):
                canv.linkURL(_SRC[r[0]]["url"], (x, y - 2, x + t.w, y + t.size), relative=1)
        else:
            total = _line_width(toks)
            x -= total
            xx = x
            for t in toks:
                canv.setFont(t.font, t.size)
                canv.setFillColor(t.color)
                canv.drawString(xx, y, get_display(t.raw, base_dir="L"))
                r = _refs_in(t.raw)
                if r and _SRC[r[0]].get("url"):   # رقم الإحالة قابل للنقر ويفتح المصدر
                    canv.linkURL(_SRC[r[0]]["url"], (xx, y - 2, xx + t.w, y + t.size), relative=1)
                xx += t.w + sp
        x -= sp


def draw_rtl(canv, text: str, right_x: float, y: float, font: str = FONT, size: float = 9, color=INK) -> float:
    """سطر واحد على اللوحة مباشرة (الغلاف والتذييل). يعيد عرض السطر."""
    toks = _tokens(clean(text), font, FONT_BOLD, size, color)
    _draw_line(canv, toks, right_x, y)
    return _line_width(toks)


class RTLText(Flowable):
    """فقرة عربية قابلة للالتفاف والانقسام بين الصفحات، مع دعم **غامق** والنقاط والترقيم."""

    def __init__(self, text: str, size: float = 10.5, font: str = FONT, color=INK, bold_font: str = FONT_BOLD,
                 bold_color=None, leading: Optional[float] = None, align: str = "right", space_before: float = 0,
                 space_after: float = 5, indent: float = 0, bullet: Optional[str] = None, bullet_color=GOLD,
                 on_draw: Optional[Callable[[int], None]] = None, _lines=None):
        super().__init__()
        self.text = clean(text)
        self.size, self.font, self.color = size, font, color
        self.bold_font, self.bold_color = bold_font, bold_color
        self.leading = leading or size * 1.65
        self.align, self.indent = align, indent
        self.spaceBefore, self.spaceAfter = space_before, space_after
        self.bullet, self.bullet_color = bullet, bullet_color
        self.on_draw = on_draw
        self._lines = _lines
        self._avail = 0.0

    def _bullet_room(self) -> float:
        if self.bullet is None:
            return 0
        return self.size * 1.9 if self.bullet != "•" else self.size * 1.2

    def wrap(self, aw, ah):
        self._avail = aw
        if self._lines is None:
            toks = _tokens(self.text, self.font, self.bold_font, self.size, self.color, self.bold_color)
            self._lines = _wrap(toks, max(aw - self.indent - self._bullet_room(), 20))
        self.height = max(len(self._lines), 1) * self.leading
        self.width = aw
        return aw, self.height

    def split(self, aw, ah):
        self.wrap(aw, ah)
        n = int(ah // self.leading)
        if n <= 0 or n >= len(self._lines) or len(self._lines) < 4 or n < 2:
            return []
        n = min(n, len(self._lines) - 2)  # لا نترك سطراً يتيماً
        kw = dict(size=self.size, font=self.font, color=self.color, bold_font=self.bold_font,
                  bold_color=self.bold_color, leading=self.leading, align=self.align, indent=self.indent,
                  bullet_color=self.bullet_color)
        a = RTLText("", space_before=self.spaceBefore, space_after=0, bullet=self.bullet,
                    on_draw=self.on_draw, _lines=self._lines[:n], **kw)
        b = RTLText("", space_after=self.spaceAfter, bullet=None, _lines=self._lines[n:], **kw)
        b.indent = self.indent + self._bullet_room()
        return [a, b]

    def draw(self):
        c = self.canv
        if self.on_draw:
            self.on_draw(c.getPageNumber())
        right = self._avail - self.indent
        y = self.height - self.size * 1.05
        if self.bullet is not None:
            if self.bullet == "•":
                c.setFillColor(self.bullet_color)
                c.circle(right - self.size * 0.3, y + self.size * 0.33, self.size * 0.17, stroke=0, fill=1)
            else:
                r = self.size * 0.72
                cx, cy = right - r, y + self.size * 0.33
                c.setFillColor(GOLD_PALE)
                c.setStrokeColor(GOLD)
                c.setLineWidth(0.6)
                c.circle(cx, cy, r, stroke=1, fill=1)
                c.setFillColor(GOLD)
                c.setFont(FONT_BOLD, self.size * 0.78)
                c.drawCentredString(cx, cy - self.size * 0.27, self.bullet)
            right -= self._bullet_room()
        for line in self._lines:
            if self.align == "center":
                lw = _line_width(line)
                _draw_line(c, line, (self._avail + lw) / 2, y)
            elif self.align == "left":
                _draw_line(c, line, _line_width(line), y)
            else:
                _draw_line(c, line, right, y)
            y -= self.leading


# ---------------------------------------------------------------------------
# مكونات التصميم
# ---------------------------------------------------------------------------
class Rule(Flowable):
    def __init__(self, color=GOLD_LINE, thickness: float = 0.7, space: float = 6, width_frac: float = 1.0):
        super().__init__()
        self.color, self.thickness, self.space, self.frac = color, thickness, space, width_frac

    def wrap(self, aw, ah):
        self.width = aw
        return aw, self.space * 2

    def draw(self):
        self.canv.setStrokeColor(self.color)
        self.canv.setLineWidth(self.thickness)
        self.canv.line(self.width * (1 - self.frac), self.space, self.width, self.space)


def P(text, **kw) -> RTLText:
    return RTLText(text, **kw)


def label(text: str) -> RTLText:
    return RTLText(text, size=8.5, font=FONT_BOLD, color=GOLD, space_after=1)


def rtl_table(rows: Sequence[Sequence[Any]], weights: Sequence[float], width: float, header: bool = True,
              size: float = 9, zebra: bool = True, header_bg=BLUE_PALE, first_bold: bool = False) -> Table:
    """جدول من اليمين لليسار: العمود الأول منطقياً يظهر في أقصى اليمين."""
    total = float(sum(weights))
    widths = [width * w / total for w in weights][::-1]
    data = []
    for r_i, row in enumerate(rows):
        cells = []
        for c_i, v in enumerate(row):
            if isinstance(v, (Flowable, list)):
                cells.append(v)
                continue
            is_head = header and r_i == 0
            bold = is_head or (first_bold and c_i == 0)
            cells.append(RTLText(str(v if v is not None else "—"), size=size, space_after=0,
                                 font=FONT_BOLD if bold else FONT, color=HEAD if bold else INK,
                                 leading=size * 1.5))
        data.append(cells[::-1])
    t = Table(data, colWidths=widths, repeatRows=1 if header else 0)
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, BORDER),
    ]
    if header:
        style += [("BACKGROUND", (0, 0), (-1, 0), header_bg), ("LINEBELOW", (0, 0), (-1, 0), 0.9, BLUE_SOFT)]
    if zebra:
        for i in range(1 if header else 0, len(data)):
            if (i - (1 if header else 0)) % 2 == 1:
                style.append(("BACKGROUND", (0, i), (-1, i), ROW_ALT))
    t.setStyle(TableStyle(style))
    return t


def callout(title: str, body: List[Flowable], width: float, bg=GOLD_PALE, accent=GOLD) -> Table:
    inner: List[Flowable] = []
    if title:
        inner.append(RTLText(title, size=9, font=FONT_BOLD, color=accent, space_after=3))
    inner += body
    t = Table([[inner]], colWidths=[width])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), bg),
        ("LINEAFTER", (0, 0), (-1, -1), 2.2, accent),
        ("LEFTPADDING", (0, 0), (-1, -1), 12), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return t


def kpi_cards(items: List[Tuple[str, str]], width: float) -> Table:
    """بطاقات مؤشرات: الرقم كبير والوصف صغير تحته."""
    gap = 6
    n = len(items)
    cw = (width - gap * (n - 1)) / n
    cells = []
    for lab, val in items:
        cells.append([RTLText(val, size=15, font=FONT_BOLD, color=HEAD, space_after=0, align="center", leading=20),
                      RTLText(lab, size=8, color=MUTED, space_after=0, align="center", leading=11)])
    row, widths = [], []
    for i, c in enumerate(cells[::-1]):
        if i:
            row.append("")
            widths.append(gap)
        row.append(c)
        widths.append(cw)
    t = Table([row], colWidths=widths)
    st = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 9),
          ("BOTTOMPADDING", (0, 0), (-1, -1), 8), ("LEFTPADDING", (0, 0), (-1, -1), 4),
          ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
    for i in range(0, len(row), 2):
        st += [("BACKGROUND", (i, 0), (i, 0), BLUE_PALE), ("LINEABOVE", (i, 0), (i, 0), 1.6, GOLD)]
    t.setStyle(TableStyle(st))
    return t


class TornadoChart(Flowable):
    """مخطط الحساسية: أعمدة أفقية حول صافي القيمة الحالية في سيناريو الأساس."""

    def __init__(self, items: List[Dict[str, Any]], base: float):
        super().__init__()
        self.items = [i for i in items if i.get("low") is not None and i.get("high") is not None][:8]
        self.base = base or 0.0

    def wrap(self, aw, ah):
        self.width = aw
        self.height = 22 * len(self.items) + 26
        return aw, self.height

    def draw(self):
        c = self.canv
        if not self.items:
            return
        label_w = self.width * 0.32
        chart_w = self.width - label_w - 10
        lo = min(min(i["low"], i["high"]) for i in self.items + [{"low": self.base, "high": self.base}])
        hi = max(max(i["low"], i["high"]) for i in self.items + [{"low": self.base, "high": self.base}])
        span = (hi - lo) or 1.0

        def X(v):
            return 4 + (v - lo) / span * (chart_w - 8)

        y = self.height - 22
        for it in self.items:
            draw_rtl(c, it.get("label", ""), self.width, y + 4, FONT, 8.5, INK)
            a, b = sorted((it["low"], it["high"]))
            if a < self.base:
                c.setFillColor(ROSE_PALE)
                c.setStrokeColor(HexColor("#E8B7B9"))
                c.rect(X(a), y, X(min(b, self.base)) - X(a), 13, stroke=1, fill=1)
            if b > self.base:
                c.setFillColor(GREEN_PALE)
                c.setStrokeColor(HexColor("#A9D8BF"))
                c.rect(X(max(a, self.base)), y, X(b) - X(max(a, self.base)), 13, stroke=1, fill=1)
            y -= 22
        c.setStrokeColor(GOLD)
        c.setLineWidth(1)
        c.line(X(self.base), 14, X(self.base), self.height - 4)
        c.setFont(FONT, 7.5)
        c.setFillColor(MUTED)
        c.drawString(4, 2, _money(lo))
        c.drawRightString(chart_w - 4, 2, _money(hi))
        c.drawCentredString(X(self.base), 2, _money(self.base))


# ---------------------------------------------------------------------------
# تحويل نص الوكلاء (Markdown بسيط) إلى عناصر
# ---------------------------------------------------------------------------
_NUM = re.compile(r"^(\d{1,2})[.)]\s+(.*)$")


def _norm(t: str) -> str:
    return re.sub(r"[\W_]+", "", t)


def render_markdown(text: str, width: float, skip_title: str = "") -> List[Flowable]:
    out: List[Flowable] = []
    lines = clean(text).splitlines()
    # الكاتب يكرر أحياناً عنوان الفصل في أول سطر؛ نحذفه
    first = next((i for i, x in enumerate(lines) if x.strip()), None)
    if skip_title and first is not None and lines[first].strip().startswith("#") \
            and _norm(lines[first].lstrip("#").replace("**", "")) == _norm(skip_title):
        lines = lines[first + 1:]
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or re.fullmatch(r"[-_=*]{3,}", line):
            continue
        if line.startswith("|"):
            block = [line]
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i].strip())
                i += 1
            rows = [[c.strip() for c in r.strip("|").split("|")] for r in block
                    if not re.fullmatch(r"[\s|:\-]+", r)]
            if rows:
                n = max(len(r) for r in rows)
                rows = [r + [""] * (n - len(r)) for r in rows]
                out += [rtl_table(rows, [1.0] * n, width, size=8.5), Spacer(1, 8)]
            continue
        if line.startswith("#"):
            level = len(line) - len(line.lstrip("#"))
            txt = line.lstrip("#").strip().replace("**", "")
            out.append(CondPageBreak(60))
            if level <= 2:
                out.append(RTLText(txt, size=12.5, font=FONT_BOLD, color=HEAD, space_before=8, space_after=4))
            else:
                out.append(RTLText(txt, size=11, font=FONT_BOLD, color=GOLD, space_before=6, space_after=3))
            continue
        if line.startswith(">"):
            out += [callout("", [RTLText(line.lstrip("> ").strip(), size=10, space_after=0)], width), Spacer(1, 6)]
            continue
        if line.startswith(("- ", "• ", "* ", "· ")):
            out.append(RTLText(line[2:].strip(), size=10.5, bullet="•", space_after=3, bold_color=HEAD))
            continue
        m = _NUM.match(line)
        if m:
            out.append(RTLText(m.group(2), size=10.5, bullet=m.group(1), space_after=4, bold_color=HEAD))
            continue
        out.append(RTLText(line, size=10.5, space_after=6, bold_color=HEAD))
    return out


# ---------------------------------------------------------------------------
# تنسيق القيم
# ---------------------------------------------------------------------------
# القيم السالبة بين قوسين (العرف المحاسبي): علامة الناقص تنتقل لطرف الرقم الآخر داخل النص العربي
def _neg(txt: str, v: float) -> str:
    return f"({txt})" if v < 0 else txt


def _money(v: Optional[float]) -> str:
    return "—" if v is None else _neg(f"{abs(v):,.0f}", v)


def _usd(v: Optional[float]) -> str:
    return "—" if v is None else f"{_money(v)} دولار"


def _pct(v: Optional[float]) -> str:
    return "—" if v is None else _neg(f"{abs(v):.1%}", v)


AR_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر",
             "نوفمبر", "ديسمبر"]


def ar_date(d: Optional[_dt.date] = None) -> str:
    d = d or _dt.date.today()
    return f"{d.day} {AR_MONTHS[d.month - 1]} {d.year}"


def _val(a: Dict[str, Any], key: str) -> str:
    v = a.get(key)
    if v is None:
        return "—"
    return {"pct": _pct, "usd": _money}.get(a.get("fmt"), lambda x: f"{x:,.2f}" if isinstance(x, float) else str(x))(v)


# ---------------------------------------------------------------------------
# القالب: الغلاف والتذييل
# ---------------------------------------------------------------------------
PAGE_W, PAGE_H = A4
FOOTNOTE_H = 60          # مساحة محجوزة أسفل كل صفحة لمصادرها
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 50, 54, 58 + FOOTNOTE_H


class _Doc(BaseDocTemplate):
    def __init__(self, buf, meta: Dict[str, Any]):
        super().__init__(buf, pagesize=A4, leftMargin=MARGIN_X, rightMargin=MARGIN_X, topMargin=MARGIN_TOP,
                         bottomMargin=MARGIN_BOTTOM, title=meta["title"], author="Castlix",
                         subject=meta.get("subtitle", "التقرير المفصل"), creator="Castlix")
        self.meta = meta
        frame = Frame(MARGIN_X, MARGIN_BOTTOM, PAGE_W - 2 * MARGIN_X, PAGE_H - MARGIN_TOP - MARGIN_BOTTOM, id="body",
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates([PageTemplate("cover", [frame], onPage=self._cover, onPageEnd=self._clear_refs),
                               PageTemplate("body", [frame], onPage=self._footer, onPageEnd=self._footnotes)])

    @staticmethod
    def _clear_refs(c, doc):
        _PAGE_REFS.clear()

    def _footnotes(self, c, doc):
        """تذييل الصفحة بالمصادر المستشهد بها فيها: الرقم والعنوان والموقع، وكلها روابط قابلة للنقر."""
        refs = sorted(_PAGE_REFS)
        _PAGE_REFS.clear()
        if not refs:
            return
        c.saveState()
        width = PAGE_W - 2 * MARGIN_X
        right = PAGE_W - MARGIN_X
        size, leading = 6.8, 8.6
        top = 52 + FOOTNOTE_H - 6
        c.setStrokeColor(GOLD)
        c.setLineWidth(0.6)
        c.line(right - 70, top + 4, right, top + 4)
        max_lines = int((FOOTNOTE_H - 10) // leading)
        per_item = width if len(refs) <= max_lines else width / 2 - 8
        items = []
        for n in refs:
            f = _SRC[n]
            host = (f.get("url") or "").split("/")[2].replace("www.", "") if "://" in (f.get("url") or "") else ""
            label = (f"[{n}] " + ("رسمي · " if f.get("official") else "")
                     + (f"بيانات قديمة {f.get('data_year')} · " if f.get("stale") else "") + clean(f.get("title", "")))
            label = re.sub(r"\s+", " ", label).strip()
            tail = f" — {host}" if host else ""
            while label and _line_width(_tokens(label + tail, FONT, FONT_BOLD, size, INK)) > per_item:
                label = label.rsplit(" ", 1)[0] + "…" if " " in label.strip("…") else label[:-2] + "…"
            items.append((label + tail, f.get("url") or ""))
        y, x = top - leading + 2, right
        lines_used = 1
        for text, url in items:
            toks = _tokens(text, FONT, FONT_BOLD, size, HEAD)
            w = _line_width(toks)
            if x - w < MARGIN_X - 0.5:
                lines_used += 1
                if lines_used > max_lines:
                    draw_rtl(c, "… وبقية مصادر هذه الصفحة في سجل الفرضيات.", right, y - leading, FONT, size, MUTED)
                    break
                y -= leading
                x = right
            _draw_line(c, toks, x, y)
            if url:
                c.linkURL(url, (x - w, y - 2, x, y + size), relative=1)
            x -= w + 14
        _PAGE_REFS.clear()   # أرقام التذييل نفسه لا تُحسب على الصفحة التالية
        c.restoreState()

    def _footer(self, c, doc):
        c.saveState()
        y = 34
        c.setStrokeColor(GOLD_LINE)
        c.setLineWidth(0.6)
        c.line(MARGIN_X, y + 12, PAGE_W - MARGIN_X, y + 12)
        right = PAGE_W - MARGIN_X
        c.setFont(FONT_BOLD, 8.5)
        c.setFillColor(HEAD)
        c.drawRightString(right, y, "Castlix")
        w = pdfmetrics.stringWidth("Castlix", FONT_BOLD, 8.5) + 6
        draw_rtl(c, f"{self.meta['short']}  ·  {self.meta['date']}", right - w, y, FONT, 7.5, MUTED)
        c.setFont(FONT, 8)
        c.setFillColor(MUTED)
        c.drawString(MARGIN_X, y, str(c.getPageNumber() - 1))
        c.restoreState()

    def _cover(self, c, doc):
        m = self.meta
        c.saveState()
        # ورق أبيض مع لمسات زخرفية فاتحة جداً
        c.setFillColor(white)
        c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
        for r, col in ((250, "#FBF8F2"), (190, "#F7F1E6"), (130, "#F2EADB")):
            c.setFillColor(HexColor(col))
            c.circle(70, PAGE_H - 60, r, stroke=0, fill=1)
        c.setFillColor(HexColor("#F3F6FA"))
        c.circle(PAGE_W + 40, 120, 210, stroke=0, fill=1)
        c.setFillColor(GOLD)
        c.rect(PAGE_W - MARGIN_X - 46, PAGE_H - 70, 46, 2.2, stroke=0, fill=1)

        right = PAGE_W - MARGIN_X
        c.setFont(FONT_BOLD, 20)
        c.setFillColor(HEAD)
        c.drawRightString(right, PAGE_H - 100, "Castlix")
        draw_rtl(c, "القلعة الرقمية  ·  جمع معلومات وبيانات السوق", right, PAGE_H - 118, FONT, 9, GOLD)

        # وسم الوثيقة
        tag = m.get("tag", "تقرير مفصل")
        tw = pdfmetrics.stringWidth(_shape(tag), FONT_BOLD, 8.5) + 22
        top = PAGE_H * 0.55
        c.setStrokeColor(GOLD)
        c.setFillColor(GOLD_PALE)
        c.setLineWidth(0.8)
        c.roundRect(right - tw, top, tw, 20, 3, stroke=1, fill=1)
        draw_rtl(c, tag, right - 11, top + 6.5, FONT_BOLD, 8.5, GOLD)

        # العنوان والوصف
        y = top - 18
        for line in _wrap(_tokens(m["short"], FONT_BOLD, FONT_BOLD, 26, HEAD), PAGE_W - 2 * MARGIN_X)[:3]:
            y -= 38
            _draw_line(c, line, right, y)
        y -= 28
        draw_rtl(c, m.get("subtitle", "التقرير المفصل"), right, y, FONT_MED, 15, GOLD)
        y -= 26
        desc = clean(m["project"])
        if len(desc) > 420:
            desc = desc[:420].rsplit(" ", 1)[0] + "…"
        for line in _wrap(_tokens(desc, FONT, FONT_BOLD, 9.5, MUTED), PAGE_W - 2 * MARGIN_X - 40)[:6]:
            y -= 16
            _draw_line(c, line, right, y)

        # شريط البيانات
        y = 150
        c.setStrokeColor(GOLD_LINE)
        c.line(MARGIN_X, y + 34, PAGE_W - MARGIN_X, y + 34)
        cols = [("الموقع", m["location"]), ("رأس المال", m["capital"]), ("تاريخ الإصدار", m["date"]),
                ("قراءة المؤشرات", m["verdict"])]
        cw = (PAGE_W - 2 * MARGIN_X) / len(cols)
        for i, (lab, val) in enumerate(cols):
            x = right - i * cw
            draw_rtl(c, lab, x, y + 16, FONT_BOLD, 7.5, GOLD)
            vc = VERDICT_COLORS.get(m["code"], (HEAD, None))[0] if lab == "قراءة المؤشرات" else HEAD
            # القيمة تلتف داخل عمودها (سطران كحد أقصى) فلا تتداخل مع العمود المجاور
            lines = _wrap(_tokens(clean(val), FONT_BOLD, FONT_BOLD, 10, vc), cw - 12)
            if len(lines) > 2:
                last = lines[1]
                while last and _line_width(last + [_Tok("…", FONT_BOLD, 10, vc)]) > cw - 12:
                    last = last[:-1]
                lines = [lines[0], last + [_Tok("…", FONT_BOLD, 10, vc)]]
            for k, line in enumerate(lines):
                _draw_line(c, line, x, y - k * 13)

        # إخلاء المسؤولية
        y = 92
        for line in _wrap(_tokens(clean(brand.DISCLAIMER_TEXT), FONT, FONT_BOLD, 7.5, MUTED), PAGE_W - 2 * MARGIN_X):
            _draw_line(c, line, right, y)
            y -= 12
        c.restoreState()


# ---------------------------------------------------------------------------
# بناء التقرير
# ---------------------------------------------------------------------------
# البيان ← (ما يلزم جمعه، من أين)
DATA_GAPS: Dict[str, Tuple[str, str]] = {
    "capex": ("عروض أسعار مكتوبة للمعدات والتركيب والإنشاءات", "موردو المعدات والمقاولون المحليون"),
    "price": ("أسعار شراء فعلية أو عروض شراء للمنتج", "المستوردون والموزعون في الأسواق المستهدفة"),
    "var_cost": ("أسعار المواد الخام والتغليف والطاقة للوحدة", "الموردون المحليون وأسواق الجملة"),
    "capacity": ("الطاقة الفعلية للخط المقترح بالوحدة المعتمدة", "مواصفات المورد الفنية"),
    "fixed_opex": ("الرواتب والإيجار والصيانة والتأمين سنوياً", "سوق العمل المحلي ومكاتب العقار"),
    "util_y1": ("حجم الطلب المؤكد في السنة الأولى", "خطابات نوايا أو عقود مبدئية مع المشترين"),
    "nwc_pct": ("أشهر التخزين وشروط السداد للموردين والعملاء", "ممارسات السوق والموردين"),
    "interest": ("سعر الفائدة وشروط التمويل المتاحة", "البنوك المحلية وجهات التمويل التنموي"),
    "tax": ("الشريحة الضريبية والإعفاءات المنطبقة", "هيئة الضرائب أو جهة الاستثمار"),
    "inflation": ("توقعات التضخم الرسمية", "البنك المركزي أو جهة الإحصاء"),
    "wacc": ("تكلفة التمويل والعائد المطلوب للشركاء", "الشركاء والبنوك"),
}


def _cited_refs(draft, assumptions: List[Dict[str, Any]], market_summary: str) -> set:
    """أرقام المصادر المستشهد بها فعلاً في النصوص والمخاطر والفرضيات."""
    texts = [market_summary or ""] + [a.get("source", "") for a in assumptions]
    if draft is not None:
        texts += list((draft.sections or {}).values()) + [draft.executive or ""]
    refs = {int(n) for t in texts for n in re.findall(r"\[(\d{1,3})\]", t or "")}
    if draft is not None:
        for r in draft.risks or []:
            refs |= {int(x) for x in r.get("refs", []) if str(x).isdigit()}
    return refs


def _fmt_base(r: Dict[str, Any], v: Optional[float], unit: str = "") -> str:
    if v is None:
        return "—"
    if r["kind"] == "pts":
        return f"{v:.1%}"
    txt = f"{v:,.2f}" if abs(v) < 1000 else f"{v:,.0f}"
    return f"{txt} {unit}".strip()


def _fmt_change(r: Dict[str, Any], key: str, unit: str = "") -> Any:
    c = r.get(key)
    if c is None:
        return "لا يبلغه"
    # الاتجاه بالكلمات لا بعلامة +/- (العلامة تنقلب داخل السطر العربي)
    mag = ("ارتفاع " if c > 0 else "انخفاض ") + (f"{abs(c) * 100:.1f} نقطة" if r["kind"] == "pts" else f"{abs(c):.0%}")
    return [RTLText(mag, size=9, font=FONT_BOLD, color=ROSE if abs(c) < (0.02 if r["kind"] == "pts" else 0.10) else HEAD,
                    space_after=0),
            RTLText(f"إلى {_fmt_base(r, r.get(key + '_value'), unit)}", size=8, color=MUTED, space_after=0)]


_REV_UNIT_KEY = {"price": "price", "volume": "capacity", "var_cost": "var_cost"}


def _reverse_block(reverse: List[Dict[str, Any]], assumptions: List[Dict[str, Any]], W: float) -> List[Flowable]:
    """جدول الحساسية العكسية وجمله التفسيرية."""
    from agents.finance_core import describe_reverse
    units = {a.get("key"): a.get("unit", "") for a in assumptions}
    out: List[Flowable] = [
        CondPageBreak(170),
        RTLText("الحساسية العكسية: كم يجب أن يتغير الافتراض حتى تتغير النتيجة؟", size=12.5, font=FONT_BOLD,
                color=HEAD, space_after=1),
        RTLText("لأهم 3 افتراضات أثراً: التغير اللازم في الافتراض وحده (مع ثبات البقية) حتى ينخفض صافي القيمة الحالية "
                "أو معدل العائد الداخلي 30%، وحتى يصل صافي القيمة الحالية إلى الصفر. كلما صغر التغير اللازم كانت النتيجة "
                "أكثر هشاشة أمام هذا الافتراض.", size=9, color=MUTED, space_after=6),
    ]
    negative = any(r.get("npv_negative") for r in reverse)
    head = ["الافتراض", "القيمة الحالية"] + (["التغير اللازم لبلوغ التعادل"] if negative else
                                            ["انخفاض NPV 30%", "انخفاض IRR 30%", "NPV = صفر"])
    rows: List[List[Any]] = [head]
    for r in reverse:
        u = "" if r["key"] in ("fixed", "capex") else units.get(_REV_UNIT_KEY.get(r["key"], ""), "")
        base = _fmt_base(r, r["base_value"], u) + (" (السنة 1)" if r["key"] == "volume" else "")
        cells = [_fmt_change(r, "npv_zero", u)] if negative else \
            [_fmt_change(r, k, u) for k in ("npv_drop", "irr_drop", "npv_zero")]
        rows.append([r["label"], base] + cells)
    out.append(rtl_table(rows, [1.8, 1.4] + ([2.4] if negative else [1.3, 1.3, 1.3]), W, size=8.5, first_bold=True))
    out.append(Spacer(1, 6))
    for r in reverse:
        which = ("npv_zero",) if r.get("npv_negative") else ("npv_drop", "npv_zero")
        out.append(RTLText("؛ و".join(describe_reverse(r, w) for w in which) + ".", size=9.5, bullet="•", space_after=3))
    out.append(Spacer(1, 10))
    return out


CHAPTER_DESC = {
    "exec": "التمويل المطلوب والربحية والاسترداد وما تستند إليه.",
    "overview": "تعريف المشروع ونموذج العمل والنطاق.",
    "market": "حجم السوق والمنافسون والأسعار وفرص الدخول.",
    "technical": "المتطلبات الفنية والتشغيلية والموقع.",
    "legal": "التراخيص والاشتراطات التنظيمية في بلد المشروع.",
    "hr": "الهيكل التنظيمي والكوادر وتكاليفها.",
    "financial": "السيناريوهات والحساسية ومؤشرات الربحية.",
    "value_chain": "المواد الخام المحلية والصناعات التحويلية الممكنة عليها.",
    "failure": "متى تنقلب المؤشرات إلى سلبية، بقيم حدية من النموذج.",
    "risks": "أهم المخاطر، والبيانات غير المتاحة التي قد تغيّر النتيجة.",
    "missing": "البيانات غير المتاحة التي قد تغيّر النتيجة لو عُرفت.",
    "reco": "قراءة المؤشرات والبيانات المطلوب استكمالها.",
    "appx": "سجل الفرضيات ومصادرها ونتيجة مطابقة الأرقام. مصادر كل صفحة في تذييلها.",
}


def _qty(v: float) -> str:
    """كمية بلا صيغة علمية: 10000 ← 10,000، و2.5 ← 2.5."""
    return f"{v:,.0f}" if float(v).is_integer() or abs(v) >= 100 else f"{v:,.2f}".rstrip("0").rstrip(".")


def _payback_card(m: Dict[str, Any]) -> Tuple[str, str]:
    """بطاقة الاسترداد: رقم محسوب داخل الأفق، أو تقدير موسوم بعده، أو «لا يُسترد»."""
    pb, est = m.get("payback"), m.get("payback_est")
    if pb is not None:
        return "فترة الاسترداد", f"{pb:.1f} سنة"
    if est is not None:
        return "فترة الاسترداد (تقديرية)", f"نحو {est:.1f} سنة"
    return "فترة الاسترداد", "لا يُسترد خلال 30 سنة"


def _mix_block(mix: Optional[List[Dict[str, Any]]], units: Dict[str, str], W: float) -> List[Flowable]:
    """جدول مزيج المنتجات: حصة كل منتج وسعره وتكلفته وهامشه، والمرجح الذي يدخل النموذج."""
    if not mix:
        return []
    out: List[Flowable] = [
        RTLText("مزيج المنتجات", size=12.5, font=FONT_BOLD, color=HEAD, space_after=1),
        RTLText(f"سعر البيع والتكلفة المتغيرة في النموذج مرجحان بحصة كل منتج من كمية المبيعات "
                f"(الأسعار {clean(units.get('price')) or 'بالدولار للوحدة'}). المنتجات ذات القيمة المضافة ترفع الهامش المرجح.",
                size=9, color=MUTED, space_after=6)]
    rows = [["المنتج", "الحصة", "السعر", "التكلفة المتغيرة", "الهامش", "المصدر"]]
    for m in mix:
        rows.append([clean(m["product"]), f"{m['share']:.0%}", _money(m["price"]), _money(m["var_cost"]),
                     _money(m["price"] - m["var_cost"]), f"[{m['ref']}]" if m.get("ref") else "تقدير"])
    p = sum(m["share"] * m["price"] for m in mix)
    v = sum(m["share"] * m["var_cost"] for m in mix)
    b = lambda t: RTLText(t, size=8.5, font=FONT_BOLD, color=HEAD, space_after=0)  # noqa: E731
    rows.append([b("المرجح (في النموذج)"), b("100%"), b(_money(p)), b(_money(v)), b(_money(p - v)), ""])
    out += [rtl_table(rows, [3.0, 0.8, 1.1, 1.3, 1.1, 0.9], W, size=8.5), Spacer(1, 12)]
    return out


def _capex_block(bd: Optional[Dict[str, Any]], W: float) -> List[Flowable]:
    """جدول تفصيل رأس المال بنداً بنداً (من agents/capex_agent)، مع إحالة كل سعر إلى مصدره."""
    if not bd or not bd.get("items"):
        return []
    t = bd.get("totals") or {}
    drives = bd.get("drives", True)
    intro = (f"قُدّر رأس المال بتسعير كل بند من بحث مخصص في أسعار السوق، على أساس الحجم: {clean(bd.get('scale')) or '—'}. "
             f"{float(bd.get('sourced_share') or 0):.0%} من قيمة البنود بأسعار منشورة. "
             + (f"بنود سعرها غير متوفر ولم تُجمع (تحتاج عروض أسعار): {clean('، '.join(bd['missing']))}. " if bd.get("missing") else "")
             + "المتفائل بأدنى الأسعار المرصودة، والمتشائم بأعلاها.")
    if not drives:
        intro += " رأس المال المعتمد في النموذج هو ما حدده العميل، وهذا الجدول للمقارنة وتوزيع البنود."
    out: List[Flowable] = [RTLText("تفصيل النفقات الرأسمالية", size=12.5, font=FONT_BOLD, color=HEAD, space_after=1),
                           RTLText(intro, size=9, color=MUTED, space_after=6)]
    rows = [["البند", "الكمية", "سعر الوحدة", "الإجمالي", "النطاق", "الثقة", "المصدر"]]
    for it in bd["items"]:
        kind = it.get("kind", "item")
        qty = f"{it['qty']:.0%}" if kind in ("landed", "contingency") else f"{_qty(it['qty'])} {clean(it.get('unit', ''))}"
        price = "غير متوفر" if kind == "missing" else ("—" if kind != "item" else _money(it.get("unit_price")))
        ref = f"[{it['ref']}]" if it.get("ref") else {"item": "تقدير", "missing": "عرض سعر", "landed": "WITS" if "WITS" in str(
            it.get("source", "")) else "غير متوفر", "contingency": "هيكلي"}.get(kind, "معياري")
        name = clean(it["name"]) + (f" ({clean(it['spec'])})" if it.get("spec") else "")
        rows.append([name, qty, price, _money(it.get("total")),
                     f"من {_money(it.get('total_low'))} إلى {_money(it.get('total_high'))}",
                     CONF_AR.get(it.get("confidence", "Low"), it.get("confidence", "")), ref])
    rows.append([RTLText("الإجمالي", size=8.5, font=FONT_BOLD, color=HEAD, space_after=0), "", "",
                 RTLText(_money(t.get("base")), size=8.5, font=FONT_BOLD, color=HEAD, space_after=0),
                 f"من {_money(t.get('low'))} إلى {_money(t.get('high'))}", "", ""])
    out.append(rtl_table(rows, [2.7, 1.1, 1.0, 1.1, 1.9, 0.95, 0.75], W, size=8))
    if float(bd.get("rent_monthly") or 0) > 0:
        r = float(bd["rent_monthly"])
        ref = f" [{bd['rent_ref']}]" if bd.get("rent_ref") else ""
        out.append(RTLText(f"الإيجار الشهري المسعّر {_money(r)} دولار{ref} ({_money(r * 12)} دولار سنوياً) "
                           "يدخل ضمن المصروفات الثابتة، ولا يدخل رأس المال إلا تأمينه ومقدّمه.",
                           size=9, color=MUTED, space_before=4))
    out.append(Spacer(1, 12))
    return out


def _market_figures_block(figs: List[Dict[str, Any]], W: float) -> List[Flowable]:
    """جدول أرقام حجم السوق الموثقة (نفسها في التقرير المبدئي)، كل رقم بسنته ومصدره."""
    if not figs:
        return []
    rows = [["المؤشر", "القيمة", "السنة", "المصدر"]]
    for f in figs:
        rows.append([clean(f.get("label", "")), clean(f.get("value", "")), clean(f.get("year") or "—"),
                     f"[{f['ref']}]" if f.get("ref") else "—"])
    return [RTLText("أرقام السوق الرئيسية", size=12.5, font=FONT_BOLD, color=HEAD, space_after=1),
            RTLText("أرقام حجم السوق والطلب كما وردت في مصادرها، وكل رقم طوبق آلياً مع نص المصدر المحال إليه.",
                    size=9, color=MUTED, space_after=6),
            rtl_table(rows, [3.2, 1.6, 0.8, 0.8], W, size=9, first_bold=True), Spacer(1, 12)]


def build_project_pdf(
    project: str,
    location: str,
    capital: str,
    draft=None,                               # StudyDraft أو None إن لم يتوفر نموذج لغوي
    metrics: Optional[Dict[str, Any]] = None,
    scenarios: Optional[Dict[str, Dict[str, Any]]] = None,
    tornado: Optional[List[Dict[str, Any]]] = None,
    assumptions: Optional[List[Dict[str, Any]]] = None,
    findings: Optional[List[Dict[str, Any]]] = None,
    market_summary: str = "",
    notes: Optional[List[str]] = None,
    recommendation: Optional[Dict[str, str]] = None,
    verification: Optional[Dict[str, Any]] = None,   # تقرير وكيل التدقيق (agents/verifier.py)
    reverse: Optional[List[Dict[str, Any]]] = None,  # الحساسية العكسية (agents/finance_core.reverse_sensitivity)
    failure: Optional[List[Dict[str, Any]]] = None,  # شروط فشل المشروع (agents/finance_core.failure_conditions)
) -> bytes:
    _register_fonts()
    metrics, scenarios = metrics or {}, scenarios or {}
    tornado, assumptions, findings, notes = tornado or [], assumptions or [], findings or [], notes or []
    reverse = reverse or []
    failure = failure or list(getattr(draft, "failure", None) or []) if draft else (failure or [])
    from agents.study_team import fallback_missing
    missing = list(getattr(draft, "missing_info", None) or []) if draft else []
    if not missing:
        missing = fallback_missing(assumptions, reverse)
    _SRC.clear()
    _SRC.update({i: f for i, f in enumerate(findings, 1)})
    _PAGE_REFS.clear()
    plan = (getattr(draft, "plan", None) or {}) if draft else {}
    sections = (getattr(draft, "sections", None) or {}) if draft else {}
    market_figures = list(((getattr(draft, "teaser", None) or {}) if draft else {}).get("market") or [])
    reco = (draft.recommendation if draft else None) or recommendation or {"verdict": "يتطلب مراجعة", "code": "CONDITIONAL"}
    code = reco.get("code", "CONDITIONAL")
    vcol, vbg = VERDICT_COLORS.get(code, (HEAD, BLUE_PALE))

    meta = {
        "project": project, "short": short_title(project, plan), "location": clean(location) or "—",
        "capital": clean(capital) or "تقدير آلي", "date": ar_date(),
        "verdict": reco["verdict"], "code": code, "title": "",
        "subtitle": "التقرير المفصل · بيانات المشروع وأرقامه", "tag": "تقرير مفصل",
    }
    meta["title"] = f"التقرير المفصل — {meta['short']}"
    W = PAGE_W - 2 * MARGIN_X

    # الفصول المتاحة فعلاً (لا نعرض فصلاً فارغاً)
    chapters: List[Tuple[str, str]] = [("exec", "ملخص البيانات")]
    for k in BODY_SECTIONS:
        if sections.get(k) or (k == "market" and market_summary):
            chapters.append((k, SECTIONS[k]["title"]))
    chapters.append(("financial", SECTIONS["financial"]["title"]))
    if failure:
        chapters.append(("failure", "شروط فشل المشروع"))
    if draft is not None or missing:
        chapters.append(("risks", "المخاطر والمعلومات الناقصة"))
    chapters.append(("appx", "الملاحق"))

    def build(pages: Dict[str, int]) -> bytes:
        story: List[Flowable] = [NextPageTemplate("body"), PageBreak()]
        num = {k: i for i, (k, _) in enumerate(chapters, 1)}

        def chapter(key: str, title: str, intro: str = "") -> None:
            story.append(PageBreak())

            def rec(p, key=key):
                pages.setdefault(key, p - 1)

            story.append(RTLText(f"القسم {num[key]:02d}", size=8.5, font=FONT_BOLD, color=GOLD, space_after=0,
                                 on_draw=rec))
            story.append(RTLText(title, size=19, font=FONT_BOLD, color=HEAD, space_after=2, leading=28))
            if intro:
                story.append(RTLText(intro, size=10, color=MUTED, space_after=0))
            story.append(Rule(space=7))

        # ---- المحتويات ----
        story.append(label("المحتويات"))
        story.append(RTLText("ما الذي يحتويه هذا الملف", size=19, font=FONT_BOLD, color=HEAD, leading=28,
                             space_after=2))
        story.append(RTLText("التقرير المفصل: يجمع بيانات المشروع وأرقامه الدقيقة ويرتبها لاستخدامها في إعداد الدراسة، "
                             "ويرافقه تقرير مبدئي مختصر للتعريف بالمشروع لدى المستثمرين. الأرقام المالية بالدولار الأمريكي، وكل فرضية مرتبطة "
                             "بمصدرها ودرجة الثقة بها في الملحق.", size=10, color=MUTED))
        story.append(Spacer(1, 8))
        toc_rows = []
        for i, (k, t) in enumerate(chapters, 1):
            toc_rows.append([
                RTLText(f"{i:02d}", size=10, font=FONT_BOLD, color=GOLD, space_after=0),
                [RTLText(t, size=11, font=FONT_BOLD, color=HEAD, space_after=0),
                 RTLText(CHAPTER_DESC.get(k, ""), size=8.5, color=MUTED, space_after=0)],
                RTLText(str(pages.get(k, "")), size=10, color=MUTED, space_after=0, align="left"),
            ])
        toc = rtl_table(toc_rows, [0.6, 8, 0.8], W, header=False, zebra=False)
        if len(chapters) > 10:  # فصل إضافي: نضغط المسافات كي يبقى «قبل أن تقرأ» في صفحة المحتويات
            toc.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        story.append(toc)
        story.append(Spacer(1, 10))
        story.append(callout("قبل أن تقرأ", [
            RTLText("هذا الملف تجميع أولي آلي للبيانات من البحث المكتبي والمصادر الرسمية المتاحة، وليس دراسة جدوى. "
                    "كل رقم في البيانات المالية مصنّف بدرجة ثقة: **مرتفعة** إن جاء من مصدر رسمي، و**متوسطة** إن جاء من مصدر بحث، "
                    "و**منخفضة** إن كان تقديراً بلا مصدر. البيانات منخفضة الثقة تحتاج تحققاً ميدانياً قبل استخدامها.",
                    size=9.5, space_after=4, bold_color=HEAD),
            RTLText("الحقيقة تتبعها إحالة رقمية لمصدرها، وما يبدأ بـ استنتاج: تفسير للحقائق لا معلومة من مصدر، "
                    "و تعذّر التحقق تعني أن المعلومة غير متاحة، فلم يوضع مكانها رقم تقديري.",
                    size=9.5, space_after=0, bold_color=HEAD)], W))

        # ---- 01 الملخص التنفيذي ----
        chapter("exec", "ملخص البيانات", "أهم ما تقوله البيانات المجمّعة.")
        verdict_body = [RTLText(reco["verdict"], size=16, font=FONT_BOLD, color=vcol, space_after=2, leading=24)]
        if reco.get("conditions"):
            verdict_body.append(RTLText(reco["conditions"], size=9.5, space_after=0))
        verdict_body.append(RTLText("تُحسب آلياً بقاعدة ثابتة: صافي قيمة حالية موجب، وعائد داخلي أعلى من معدل الخصم، "
                                    "وتغطية دين 1.2x أو أكثر، ونتيجة لا تعتمد كلياً على ما بعد السنة 5، وتوثيق نصف الفرضيات "
                                    "على الأقل. وصف للأرقام لا توصية استثمارية.", size=8, color=MUTED, space_before=3,
                                    space_after=0))
        story += [callout("قراءة المؤشرات", verdict_body, W, bg=vbg, accent=vcol), Spacer(1, 10)]
        total_inv = metrics.get("total_investment") or metrics.get("capex")
        story += [kpi_cards([
            ("الاحتياج التمويلي (دولار)", _money(total_inv)),
            ("صافي القيمة الحالية 5 سنوات", _money(metrics.get("npv_explicit"))),
            ("العائد الداخلي 5 سنوات", _pct(metrics.get("irr_explicit"))),
            _payback_card(metrics),
        ], W), Spacer(1, 12)]
        if draft is not None and draft.executive:
            story += render_markdown(draft.executive, W)
        story.append(Spacer(1, 6))
        story.append(rtl_table([
            ["المؤشر", "القيمة في سيناريو الأساس"],
            ["النفقات الرأسمالية (معدات ومبانٍ وتأسيس)", _usd(metrics.get("capex"))],
            ["رأس المال العامل الأولي (مخزون وذمم قبل البيع)", _usd(metrics.get("initial_wc"))],
            ["إجمالي الاحتياج التمويلي", _usd(total_inv)],
            ["صافي القيمة الحالية شاملاً القيمة النهائية (بافتراض الاستمرار)", _usd(metrics.get("npv_tv"))],
            ["صافي القيمة الحالية خلال 5 سنوات فقط", _usd(metrics.get("npv_explicit"))],
            ["معدل العائد الداخلي شاملاً القيمة النهائية", _pct(metrics.get("irr_tv"))],
            ["معدل العائد الداخلي خلال 5 سنوات فقط", _pct(metrics.get("irr_explicit"))],
            ["حصة القيمة النهائية من صافي القيمة الحالية", _pct(metrics.get("tv_share"))],
            ["أدنى نسبة تغطية لخدمة الدين", "—" if metrics.get("min_dscr") is None
             else _neg(f"{abs(metrics['min_dscr']):.2f}x", metrics["min_dscr"])],
            ["هامش EBITDA في السنة 3", _pct(metrics.get("ebitda_margin_y3"))],
            ["استغلال الطاقة اللازم لتعادل EBITDA", _pct(metrics.get("break_even_util"))],
        ], [2.2, 1.4], W, first_bold=True))

        # ---- تعريف المشروع (جدول مختصر ضمن الملخص، بلا صفحة مستقلة) ----
        story += [Spacer(1, 10), CondPageBreak(110),
                  RTLText("تعريف المشروع", size=12.5, font=FONT_BOLD, color=HEAD, space_after=4),
                  rtl_table([
                      ["البند", "الوصف"],
                      ["الموقع", meta["location"]], ["رأس المال المذكور", meta["capital"]],
                      ["القطاع", plan.get("sector") or "—"], ["نموذج العمل", plan.get("business_model") or "—"],
                  ], [1, 3], W, first_bold=True, size=9)]

        # ---- الفصول المتخصصة ----
        for k in BODY_SECTIONS:
            if k not in num:
                continue
            chapter(k, SECTIONS[k]["title"])
            if k == "market":
                story += _market_figures_block(market_figures, W)
            if sections.get(k):
                story += render_markdown(sections[k], W, skip_title=SECTIONS[k]["title"])
            else:
                story += render_markdown(market_summary, W)

        # ---- المالية ----
        chapter("financial", SECTIONS["financial"]["title"], "ثلاثة سيناريوهات وتحليل حساسية على جدول البيانات المالية المرفق.")
        story += _capex_block(metrics.get("capex_breakdown"), W)
        story += _mix_block(metrics.get("product_mix"), metrics.get("units") or {}, W)
        story.append(RTLText("مقارنة السيناريوهات", size=12.5, font=FONT_BOLD, color=HEAD, space_after=4))
        rows = [["المؤشر", "متشائم", "أساس", "متفائل"]]
        for lab, key, f in (("صافي القيمة الحالية (دولار)", "npv_tv", _money), ("معدل العائد الداخلي", "irr_tv", _pct),
                            ("إيراد السنة 5 (دولار)", "revenue_y5", _money),
                            ("EBITDA السنة 5 (دولار)", "ebitda_y5", _money)):
            rows.append([lab] + [f((scenarios.get(s) or {}).get(key)) for s in ("Downside", "Base", "Upside")])
        story += [rtl_table(rows, [2, 1, 1, 1], W, first_bold=True), Spacer(1, 12)]
        if tornado:
            story.append(KeepTogether([
                RTLText("تحليل الحساسية", size=12.5, font=FONT_BOLD, color=HEAD, space_after=1),
                RTLText("أثر تغيير كل متغير بنسبة 10% صعوداً وهبوطاً على صافي القيمة الحالية (دولار). "
                        "الخط الذهبي هو سيناريو الأساس.", size=9, color=MUTED, space_after=6),
                TornadoChart(tornado, metrics.get("npv_tv") or 0.0),
            ]))
            story.append(Spacer(1, 12))
        annual = metrics.get("annual") or []
        if annual:
            u = metrics.get("units") or {}
            story.append(RTLText("الجدول السنوي (سيناريو الأساس)", size=12.5, font=FONT_BOLD, color=HEAD, space_after=1))
            story.append(RTLText(f"الكمية بوحدة {u.get('volume') or '—'}، والسعر {u.get('price') or '—'}. المبالغ بالدولار.",
                                 size=9, color=MUTED, space_after=6))
            head = ["البند"] + [f"السنة {r['year']}" for r in annual]
            rows = [head]
            for lab, key, f in (("الاستغلال", "util", lambda v: f"{v:.0%}"), ("الكمية", "volume", _money),
                                ("السعر", "price", lambda v: f"{v:,.2f}"), ("الإيراد", "revenue", _money),
                                ("التكلفة المتغيرة", "var_cost", _money), ("المصروفات الثابتة", "fixed", _money),
                                ("EBITDA", "ebitda", _money), ("صافي الربح", "ni", _money),
                                ("التدفق النقدي الحر", "fcf", _money),
                                ("تغطية خدمة الدين", "dscr", lambda v: "—" if v is None else _neg(f"{abs(v):.2f}x", v))):
                rows.append([lab] + [f(r.get(key)) if r.get(key) is not None or key == "dscr" else "—" for r in annual])
            story += [rtl_table(rows, [1.6] + [1] * len(annual), W, size=8.5, first_bold=True), Spacer(1, 6)]
            ts = metrics.get("tv_share")
            if metrics.get("tv_dependent"):
                story.append(callout("تنبيه", [RTLText(
                    f"صافي القيمة الحالية خلال 5 سنوات سالب ({_usd(metrics.get('npv_explicit'))})، "
                    "فالنتيجة الموجبة كلها تأتي من القيمة النهائية، أي من افتراض استمرار المشروع ونموه بعد السنة 5.",
                    size=9.5, space_after=0)], W, bg=AMBER_PALE, accent=AMBER))
                story.append(Spacer(1, 10))
            elif ts is not None:
                story.append(RTLText(
                    f"القيمة النهائية (استمرار المشروع بعد السنة 5) تمثل {ts:.0%} من صافي القيمة الحالية، "
                    f"وصافي القيمة الحالية خلال 5 سنوات فقط {_usd(metrics.get('npv_explicit'))}. "
                    "كلما ارتفعت هذه النسبة زاد اعتماد النتيجة على افتراضات بعيدة المدى.",
                    size=9.5, color=MUTED, space_after=10))
        if sections.get("financial"):
            story += render_markdown(sections["financial"], W, skip_title=SECTIONS["financial"]["title"])

        # ---- شروط فشل المشروع ----
        if "failure" in num:
            chapter("failure", "شروط فشل المشروع",
                    "الظروف التي تنقلب عندها المؤشرات إلى سلبية، محسوبة من النموذج المالي نفسه بفرضيات الأساس.")
            sev_ar = {"high": "قريب", "medium": "متوسط", "low": "بعيد"}
            sev_col = {"high": ROSE, "medium": AMBER, "low": MUTED}
            rows = [["#", "الشرط", "القرب من الحد"]]
            for i, c in enumerate(failure[:6], 1):
                sv = c.get("severity", "medium")
                rows.append([str(i), clean(c.get("text", "")),
                             RTLText(sev_ar.get(sv, sv), size=8.5, font=FONT_BOLD, color=sev_col.get(sv, INK),
                                     space_after=0)])
            story.append(rtl_table(rows, [0.4, 6.0, 1.2], W, size=9))
            story.append(Spacer(1, 8))
            story.append(RTLText("«قريب» يعني أن تغيراً أقل من 10% في افتراض واحد (أو أقل من نقطتين في معدل الخصم) يكفي لبلوغ الحد. "
                                 "كل حد محسوب مع ثبات بقية الافتراضات؛ اجتماع أكثر من تغير معاً يبلغ الحد أسرع. "
                                 "يمكن إعادة حسابها بتعديل ورقة INPUTS في ملف Excel.", size=9, color=MUTED))

        # ---- المخاطر ----
        if "risks" in num:
            chapter("risks", "المخاطر والمعلومات الناقصة")
            if draft is not None and draft.risks:
                story.append(rtl_table([["الخطر", "الفئة", "الاحتمال", "الأثر", "التخفيف"]] + [
                    [r.get("risk", "") + ("  " + " ".join(f"[{x}]" for x in r.get("refs", [])) if r.get("refs") else ""),
                     r.get("category", ""), r.get("likelihood", ""), r.get("impact", ""), r.get("mitigation", "")]
                    for r in draft.risks], [3, 1, 0.9, 0.9, 3.2], W, size=8.5))
            elif draft is not None:
                story.append(RTLText("تعذّر إعداد مصفوفة المخاطر آلياً؛ تتطلب إعداداً يدوياً.", color=MUTED))

        # ---- المعلومات الناقصة (في فصل المخاطر نفسه) ----
        if missing and "risks" in num:
            story += [Spacer(1, 12), CondPageBreak(120),
                      RTLText("المعلومات الناقصة التي قد تغيّر النتيجة", size=12.5, font=FONT_BOLD, color=HEAD, space_after=2),
                      RTLText("بيانات لم تتوفر في المصادر المتاحة، مرتبة من الأكثر أثراً.", size=9, color=MUTED, space_after=6)]
            imp_col = {"مرتفع": ROSE, "متوسط": AMBER, "منخفض": MUTED}
            rows = [["المعلومة الناقصة", "الأثر المحتمل", "لماذا قد تغيّر النتيجة", "كيف تُستكمل"]]
            for it in missing:
                imp = str(it.get("impact") or "متوسط")
                rows.append([RTLText(clean(it.get("item", "")), size=8.5, font=FONT_MED, color=HEAD, space_after=0),
                             RTLText(imp, size=8.5, font=FONT_BOLD, color=imp_col.get(imp, INK), space_after=0),
                             clean(it.get("why", "")), clean(it.get("how", ""))])
            story.append(rtl_table(rows, [2.2, 0.9, 3.2, 2.2], W, size=8.5))
            story.append(Spacer(1, 8))
            story.append(RTLText("أرسل أي معلومة من هذه في المحادثة أو ارفع ملفاً بها لتُعتمد في الإصدار التالي من الملف.",
                                 size=9.5, color=MUTED))

        # ---- الملاحق ----
        chapter("appx", "الملاحق")
        story.append(RTLText("ملحق أ: سجل الفرضيات ومصادرها", size=12.5, font=FONT_BOLD, color=HEAD, space_after=4))
        if assumptions:
            story.append(rtl_table([["الرمز", "الفرضية", "الوحدة", "أساس", "متشائم", "متفائل", "الثقة", "المصدر"]] + [
                [a["id"], a["label"], a["unit"], _val(a, "base"), _val(a, "down"), _val(a, "up"),
                 CONF_AR.get(a["confidence"], a["confidence"]), a["source"]] for a in assumptions
            ], [0.95, 2, 0.9, 0.9, 0.9, 0.9, 0.8, 2.1], W, size=7.5))
        market_a = [a for a in assumptions if a.get("confidence") != "Policy"]
        documented = sum(1 for a in market_a if a.get("confidence") != "Low")
        official = sum(1 for f in findings if f.get("official"))
        story.append(RTLText(f"الفرضيات السوقية الموثقة بمصدر: {documented} من {len(market_a)} "
                             "(الافتراضات الهيكلية مثل نسبة الدين ومدته قرار للمستثمر لا تُحسب). "
                             f"المصادر الرسمية: {official} من {len(findings)}.", size=9, color=MUTED, space_before=4))
        refs = source_plan(plan.get("sector_keys_resolved") or classify(project, plan))["refs"]
        if refs:   # المصادر المرجعية لقطاع المشروع: جدول مضغوط بلا روابط
            story += [Spacer(1, 8), CondPageBreak(60),
                      RTLText("مراجع قطاع المشروع للتحقق اليدوي", size=10.5, font=FONT_BOLD, color=HEAD, space_after=3),
                      rtl_table([["المصدر", "ما يقدمه"]] + [[n, w] for n, _u, w in refs], [1.6, 3], W, size=7.5)]
        stale = [f for f in findings if f.get("stale")]
        if stale:
            story += [Spacer(1, 8), callout("تنبيه قِدم البيانات", [RTLText(
                f"{len(stale)} من مصادر الملف بياناتها أقدم من سنتين، ووُسمت بعبارة «بيانات قديمة» في التذييلات: "
                + "، ".join(f"[{i}] ({f.get('data_year')})" for i, f in enumerate(findings, 1) if f.get("stale"))
                + ". يُنصح بتحديثها من المصدر قبل الاعتماد عليها.", size=9.5, space_after=0)], W, bg=AMBER_PALE, accent=AMBER)]
        # مطابقة الأرقام بمصادرها: تُعرض فقط الأرقام التي تحتاج انتباه القارئ (غير مدعومة أو تقدير أو لم يُتحقق منها)
        if verification and verification.get("rows"):
            from agents.verifier import STATUS_AR
            flagged = [r for r in verification["rows"] if r.get("status") in ("unsupported", "estimate", "unchecked")]

            def _fmt(v: Any) -> str:
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    return str(v)
                return _pct(v) if 0 < abs(v) < 1.5 and v != int(v) else f"{v:,.0f}"

            story += [Spacer(1, 12), CondPageBreak(80),
                      RTLText("ملحق ب: أرقام تحتاج انتباهاً عند المطابقة بمصادرها", size=12.5, font=FONT_BOLD,
                              color=HEAD, space_after=2),
                      RTLText(verification.get("summary", ""), size=9, color=MUTED, space_after=5)]
            if flagged:
                rows = [["الفرضية", "القيمة", "نتيجة التدقيق", "الإحالة", "ملاحظة"]]
                for r in flagged:
                    rows.append([r["label"], _fmt(r["value"]), STATUS_AR.get(r["status"], r["status"]),
                                 f"[{r['ref']}]" if r.get("ref") else "—", r.get("note") or "—"])
                story.append(rtl_table(rows, [1.8, 1.0, 1.4, 0.8, 2.5], W, size=8))
            else:
                story.append(RTLText("كل الأرقام المنسوبة إلى مصادر طابقت مصادرها.", size=9.5))
        if notes:
            story += [Spacer(1, 12), CondPageBreak(80),
                      RTLText("ملحق ج: ملاحظات على البيانات المستخدمة", size=12.5, font=FONT_BOLD, color=HEAD,
                              space_after=4)]
            story += [RTLText(n, size=8.5, bullet="•", space_after=2) for n in notes]

        buf = io.BytesIO()
        _Doc(buf, meta).build(story)
        return buf.getvalue()

    pages: Dict[str, int] = {}
    build(pages)          # تمريرة أولى لمعرفة أرقام الصفحات
    final = dict(pages)
    return build(final)


# اسم قديم للتوافق
build_feasibility_pdf = build_project_pdf
