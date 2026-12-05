"""
client_files.py — ملفات يرفعها العميل عن مشروعه (PDF، Word، Excel، CSV، نص، صور) لتُعتمد مصدراً للمعلومات.

تُقرأ الملفات وتُحوَّل إلى «مقتطفات» بنفس شكل نتائج البحث، مع العلامة client=True،
فتُستشهد في الملف باسم «ملف العميل» وتُعامل الأرقام المأخوذة منها بثقة مرتفعة.
"""
import base64
import csv
import io
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from utils.doc_parser import DocParseError, parse_financial_document, safe_filename

logger = logging.getLogger("CastlixClientFiles")

MAX_TEXT_PER_FILE = 24000      # ما يُحفظ من نص كل ملف
CHUNK_CHARS = 1100             # حجم المقتطف الواحد (يتسع له موجّه الوكلاء)
MAX_CHUNKS_PER_FILE = 6
MAX_FILES = 8

IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
SUPPORTED_HINT = "PDF أو Word أو Excel أو CSV أو نص أو صورة"

IMAGE_PROMPT = (
    "هذه صورة أرسلها صاحب مشروع عن مشروعه (قد تكون عرض سعر، جدولاً، مخططاً، أو صفحة من دراسة). "
    "انسخ كل ما فيها من نصوص وأرقام ووحدات كما هي، والجداول صفاً صفاً بفاصل |، دون تفسير أو إضافة."
)


def _docx_text(raw: bytes) -> str:
    import docx  # python-docx
    d = docx.Document(io.BytesIO(raw))
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for row in t.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1256", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def read_image(raw: bytes, media_type: str, gateway=None, tracker=None) -> str:
    """نسخ نص الصورة عبر Claude (رؤية). يتطلب ANTHROPIC_API_KEY."""
    if gateway is None:
        from utils.llm_gateway import LLMGateway
        gateway = LLMGateway()
    if not gateway.available("claude"):
        raise DocParseError("قراءة الصور تتطلب تفعيل Claude. أرسل الملف بصيغة PDF أو Word بدلاً منها.")
    from utils.llm_gateway import _track_claude, claude_model_for
    model = claude_model_for("light")   # نسخ نص الصورة مهمة منظمة: Sonnet يكفيها بنصف سعر Opus
    res = gateway.claude_client.messages.create(
        model=model,
        max_tokens=4000,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                         "data": base64.b64encode(raw).decode()}},
            {"type": "text", "text": IMAGE_PROMPT},
        ]}],
    )
    _track_claude(tracker, res, model)
    return "".join(b.text for b in res.content if getattr(b, "type", "") == "text")


async def extract_client_file(raw: bytes, filename: str, tracker=None) -> Tuple[str, int]:
    """يعيد (النص، عدد الصفحات/الأوراق). يرفع DocParseError للأنواع غير المدعومة أو الملفات الفارغة."""
    name = safe_filename(filename)
    low = name.lower()
    ext = low[low.rfind("."):] if "." in low else ""
    if ext in (".pdf", ".xlsx", ".xls"):
        text, pages = await parse_financial_document(raw, name)
    elif ext == ".docx":
        text, pages = _docx_text(raw), 1
    elif ext == ".csv":
        rows = csv.reader(io.StringIO(_decode(raw)))
        text, pages = "\n".join(" | ".join(c for c in r if c) for r in rows if any(r)), 1
    elif ext in (".txt", ".md"):
        text, pages = _decode(raw), 1
    elif ext in IMAGE_TYPES:
        import asyncio
        text, pages = await asyncio.to_thread(read_image, raw, IMAGE_TYPES[ext], None, tracker), 1
    else:
        raise DocParseError(f"نوع الملف غير مدعوم ({name}). الأنواع المقبولة: {SUPPORTED_HINT}.")
    text = re.sub(r"[ \t]+", " ", text or "")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 20:
        raise DocParseError(f"لم أجد نصاً مقروءاً في «{name}». إن كان ملفاً ممسوحاً ضوئياً فأرسله كصورة.")
    return text[:MAX_TEXT_PER_FILE], pages


def add_client_doc(docs: Optional[List[Dict[str, Any]]], name: str, text: str) -> List[Dict[str, Any]]:
    """يضيف ملفاً لقائمة ملفات العميل (يستبدل ملفاً بنفس الاسم، وبحد أقصى MAX_FILES)."""
    docs = [d for d in (docs or []) if d.get("name") != name]
    docs.append({"name": name, "text": text})
    return docs[-MAX_FILES:]


def _chunks(text: str) -> List[str]:
    out, cur = [], ""
    for para in re.split(r"\n+", text):
        para = para.strip()
        if not para:
            continue
        while len(para) > CHUNK_CHARS:            # فقرة طويلة جداً تُقسم
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:CHUNK_CHARS])
            para = para[CHUNK_CHARS:]
        if len(cur) + len(para) + 1 > CHUNK_CHARS and cur:
            out.append(cur)
            cur = para
        else:
            cur = f"{cur}\n{para}" if cur else para
    if cur:
        out.append(cur)
    return out


def client_findings(docs: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """يحوّل ملفات العميل إلى مقتطفات قابلة للاستشهاد بنفس شكل نتائج البحث."""
    out: List[Dict[str, Any]] = []
    for d in docs or []:
        parts = _chunks(d.get("text") or "")
        total = len(parts)
        parts = parts[:MAX_CHUNKS_PER_FILE]
        for k, part in enumerate(parts, 1):
            suffix = f" (جزء {k} من {len(parts)})" if len(parts) > 1 else ""
            out.append({
                "url": "", "official": False, "client": True, "topic": "client",
                "title": f"ملف العميل: {d.get('name', 'ملف')}{suffix}",
                "content": part,
            })
        if total > MAX_CHUNKS_PER_FILE:
            logger.info("ملف العميل %s أطول من الحد؛ استُخدمت أول %d مقاطع", d.get("name"), MAX_CHUNKS_PER_FILE)
    return out
