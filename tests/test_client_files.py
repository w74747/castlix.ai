"""ملفات العميل: قراءتها وتحويلها لمقتطفات قابلة للاستشهاد، واعتمادها بثقة مرتفعة في الفرضيات والملف."""
import asyncio
import io

import pytest
from pypdf import PdfReader

from agents.assumptions_agent import validate_assumptions
from utils.client_files import add_client_doc, client_findings, extract_client_file
from utils.doc_parser import DocParseError


def test_docx_csv_txt_extraction():
    import docx
    d = docx.Document()
    d.add_paragraph("عرض سعر خط عصر السمسم: 480,000 دولار شامل التركيب.")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "الطاقة", "20 طن/يوم"
    buf = io.BytesIO()
    d.save(buf)
    text, _ = asyncio.run(extract_client_file(buf.getvalue(), "عرض.docx"))
    assert "480,000" in text and "الطاقة | 20 طن/يوم" in text
    text, _ = asyncio.run(extract_client_file("البند,القيمة\nسعر الطن,3400\n".encode(), "أسعار.csv"))
    assert "سعر الطن | 3400" in text
    text, _ = asyncio.run(extract_client_file("ملاحظات المشروع: الموقع في المنطقة الصناعية".encode(), "n.txt"))
    assert "المنطقة الصناعية" in text


def test_unsupported_and_empty_files_are_refused():
    with pytest.raises(DocParseError):
        asyncio.run(extract_client_file(b"x" * 100, "a.zip"))
    with pytest.raises(DocParseError):
        asyncio.run(extract_client_file(b"  ", "a.txt"))


def test_findings_are_chunked_and_marked_as_client():
    docs = add_client_doc(None, "دراسة.pdf", "فقرة أولى. " * 300)
    docs = add_client_doc(docs, "دراسة.pdf", "نسخة أحدث " * 300)          # نفس الاسم يستبدل القديم
    docs = add_client_doc(docs, "عرض.docx", "عرض سعر 480,000 دولار")
    assert [d["name"] for d in docs] == ["دراسة.pdf", "عرض.docx"]
    f = client_findings(docs)
    assert all(x["client"] and x["url"] == "" for x in f)
    assert f[0]["title"].startswith("ملف العميل: دراسة.pdf (جزء 1 من")
    assert f[-1]["title"] == "ملف العميل: عرض.docx" and "480,000" in f[-1]["content"]
    assert all(len(x["content"]) <= 1100 for x in f)


def test_client_finding_gives_high_confidence():
    findings = [{"url": "https://example.com", "title": "مقال", "official": False},
                {"url": "", "title": "ملف العميل: عرض.docx", "client": True}]
    data = {"unit": "طن", "assumptions": {"capex": {"base": 480_000, "down": 520_000, "up": 450_000, "source_ref": 2}}}
    ov, _, _ = validate_assumptions(data, findings, None)
    assert ov["capex"]["confidence"] == "High"
    assert ov["capex"]["source"].startswith("[2] ملف العميل: عرض.docx") and "—" not in ov["capex"]["source"]


def test_pdf_cites_client_file_in_footnote_without_link():
    from agents.study_team import StudyDraft
    from utils.report_pdf import build_project_pdf
    draft = StudyDraft(plan={"project_title": "مصنع زيت سمسم"}, sections={"market": "## السوق\n- عرض المعدات [1]."},
                       risks=[], executive="ملخص [1].", qa_notes=[],
                       recommendation={"verdict": "متباينة", "code": "CONDITIONAL", "conditions": ""})
    raw = build_project_pdf("مصنع زيت سمسم", "تشاد", "", draft,
                            findings=[{"url": "", "title": "ملف العميل: عرض.docx", "client": True}])
    pdf = PdfReader(io.BytesIO(raw))
    assert not any((a.get_object().get("/A") or {}).get("/URI") for p in pdf.pages for a in (p.get("/Annots") or []))
