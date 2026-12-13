"""Bounded local extraction for research attachments."""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
import shutil
import subprocess
import unicodedata
import zipfile
from pathlib import PurePath
from xml.etree import ElementTree

from .schema import FileUpload, IngestText

MAX_BYTES = 6 * 1024 * 1024
MAX_CHARS = 100_000
MAX_PAGES = 120
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def attachment(upload: FileUpload) -> tuple[dict, bytes]:
    name = unicodedata.normalize("NFC", upload.name.strip())
    if not name or re.search(r'[\x00-\x1f\x7f<>:"/\\|?*]', name) or name.startswith("."):
        raise ValueError("INVALID_FILENAME")
    suffix = PurePath(name).suffix.lower()
    if suffix not in {".txt", ".md", ".pdf", ".docx"}:
        raise ValueError("UNSUPPORTED_FILE_FORMAT")
    try:
        content = base64.b64decode(upload.content_base64, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("INVALID_FILE_ENCODING") from None
    if not content or len(content) > MAX_BYTES:
        raise ValueError("FILE_SIZE_LIMIT")
    return {"name": name, "format": suffix[1:], "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest()}, content


def pdf_pages(content: bytes) -> list[str]:
    if not content.startswith(b"%PDF-"):
        raise ValueError("INVALID_PDF")
    executable = shutil.which("pdftotext")
    if not executable:
        raise ValueError("PDF_PARSER_UNAVAILABLE")
    try:
        result = subprocess.run(
            [executable, "-enc", "UTF-8", "-f", "1", "-l", str(MAX_PAGES + 1), "-", "-"],
            input=content, capture_output=True, timeout=25, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("PDF_PARSE_FAILED") from None
    if result.returncode:
        raise ValueError("PDF_PARSE_FAILED")
    pages = result.stdout.decode("utf-8", errors="strict").removesuffix("\f").split("\f")
    if len(pages) > MAX_PAGES:
        raise ValueError("PDF_PAGE_LIMIT")
    if not any(page.strip() for page in pages):
        raise ValueError("SCANNED_PDF_OCR_UNSUPPORTED")
    return pages


def docx_text(content: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            item = archive.getinfo("word/document.xml")
            if item.file_size > MAX_BYTES or item.flag_bits & 1:
                raise ValueError("DOCX_DOCUMENT_LIMIT")
            xml = archive.read(item)
        if b"<!DOCTYPE" in xml.upper():
            raise ValueError("INVALID_DOCX")
        root = ElementTree.fromstring(xml)
        return "\n".join("".join(el.text or "" for el in paragraph.iter(WORD + "t"))
                         for paragraph in root.iter(WORD + "p"))
    except (KeyError, OSError, RuntimeError, zipfile.BadZipFile, ElementTree.ParseError):
        raise ValueError("INVALID_DOCX") from None


def extract(info: dict, content: bytes) -> tuple[list[IngestText], str, int | None]:
    kind, name = info["format"], info["name"]
    if kind == "pdf":
        pages = pdf_pages(content)
    elif kind == "docx":
        pages = [docx_text(content)]
    else:
        try:
            pages = [content.decode("utf-8-sig")]
        except UnicodeDecodeError:
            raise ValueError("TEXT_MUST_BE_UTF8") from None

    if sum(len(page) for page in pages) > MAX_CHARS:
        raise ValueError("FILE_TEXT_LIMIT")
    if any("\x00" in page for page in pages):
        raise ValueError("INVALID_TEXT")
    records = [IngestText.model_construct(title=name, content=page.strip(), source_ref=(
        f"{name} · 第 {index} 页" if kind == "pdf" else name))
        for index, page in enumerate(pages, 1) if page.strip()]
    if not records or sum(len(record.content) for record in records) < 20:
        raise ValueError("FILE_HAS_TOO_LITTLE_TEXT")
    preview = "\n\n".join(
        f"第 {index} 页\n{page.strip()}" if kind == "pdf" else page.strip()
        for index, page in enumerate(pages, 1) if page.strip()
    )[:3500]
    return records, preview, len(pages) if kind == "pdf" else None
