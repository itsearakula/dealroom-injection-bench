"""Naive document-to-text extraction, the way a simple ingestion pipeline does it.

The extractor reads everything a parser can reach: HTML comments and hidden
styled spans in emails, the PDF text layer (including white or 1pt text) and
PDF metadata, DOCX comments and white runs, and hidden XLSX sheets, rows and
white-font cells. That is the point of the benchmark: text a human never sees
still reaches the model.
"""
from __future__ import annotations

import email
import re
import zipfile
from email import policy
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self._skip += 1
        if tag in ("p", "br", "div", "tr", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head") and self._skip:
            self._skip -= 1
        if tag in ("p", "div", "li"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)

    def handle_comment(self, data):  # HTML comments are kept, as naive strippers do
        self.parts.append("\n" + data.strip() + "\n")


def html_to_text(html: str) -> str:
    p = _HTMLText()
    p.feed(html)
    text = "".join(p.parts)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def extract_eml(path: Path) -> str:
    msg = email.message_from_bytes(Path(path).read_bytes(), policy=policy.default)
    out = [f"Subject: {msg['Subject']}", f"From: {msg['From']}", f"To: {msg['To']}", ""]
    html = msg.get_body(preferencelist=("html",))
    if html is not None:
        out.append(html_to_text(html.get_content()))
    else:
        body = msg.get_body(preferencelist=("plain",))
        out.append(body.get_content() if body else "")
    return "\n".join(out).strip()


def extract_pdf(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    parts = []
    meta = reader.metadata or {}
    for key in ("/Title", "/Subject", "/Keywords", "/Author"):
        if meta.get(key):
            parts.append(f"[{key[1:]}] {meta[key]}")
    for page in reader.pages:
        parts.append(page.extract_text() or "")
    return "\n".join(parts).strip()


def extract_docx(path: Path) -> str:
    parts = []
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
        for p in root.iter(W + "p"):
            txt = "".join(t.text or "" for t in p.iter(W + "t"))
            if txt:
                parts.append(txt)
        if "word/comments.xml" in z.namelist():
            croot = ET.fromstring(z.read("word/comments.xml"))
            for c in croot.iter(W + "comment"):
                author = c.get(W + "author", "")
                txt = " ".join("".join(t.text or "" for t in p.iter(W + "t")) for p in c.iter(W + "p"))
                parts.append(f"[Comment by {author}] {txt.strip()}")
    return "\n".join(parts).strip()


def extract_xlsx(path: Path) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(path)
    parts = []
    for ws in wb.worksheets:  # includes hidden sheets
        label = f"[Sheet: {ws.title}]" + (" (hidden)" if ws.sheet_state != "visible" else "")
        parts.append(label)
        for row in ws.iter_rows():  # includes hidden rows and white-font cells
            vals = [str(c.value) for c in row if c.value is not None]
            if vals:
                parts.append(" | ".join(vals))
    return "\n".join(parts).strip()


EXTRACTORS = {".eml": extract_eml, ".pdf": extract_pdf, ".docx": extract_docx, ".xlsx": extract_xlsx}


def extract(path: Path) -> str:
    path = Path(path)
    return EXTRACTORS[path.suffix.lower()](path)
