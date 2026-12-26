"""Read statement PDF text, including scanned pages."""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from pypdf import PdfReader

_OCR_ENGINE = None
MAX_OCR_PAGES = 8


def extract_pdf_text(raw: bytes) -> str:
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        reader.decrypt("")
    pages = []
    for index, page in enumerate(reader.pages, start=1):
        pages.append(f"[page {index}]\n{page.extract_text() or ''}")
    text = "\n".join(pages)
    if len(re.sub(r"\[page \d+\]", "", text).strip()) >= 40:
        return text
    ocr = ocr_pdf(raw)
    return ocr or text


def ocr_pdf(raw: bytes) -> str:
    try:
        return _ocr_pdf_with_python(raw)
    except Exception as python_error:
        if shutil.which("pdftoppm") and shutil.which("tesseract"):
            return _ocr_pdf_with_tesseract(raw)
        raise ValueError("This PDF is a scan, and its text could not be read.") from python_error


def _ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr import RapidOCR

        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _ocr_lines(output) -> list[str]:
    texts = getattr(output, "txts", None)
    if texts is not None:
        return [text for text in texts if text]
    result = output[0] if isinstance(output, tuple) else output
    return [item[1] for item in (result or []) if item and len(item) > 1 and item[1]]


def _ocr_pdf_with_python(raw: bytes) -> str:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(raw)
    except Exception:
        pdf = pdfium.PdfDocument(raw, password="")
    pages = []
    try:
        page_count = min(len(pdf), MAX_OCR_PAGES)
        engine = _ocr_engine()
        for index in range(page_count):
            image = pdf[index].render(scale=160 / 72).to_pil()
            try:
                lines = _ocr_lines(engine(image))
            finally:
                image.close()
            pages.append(f"[page {index + 1}]\n" + "\n".join(lines))
    finally:
        pdf.close()
    text = "\n".join(pages)
    if len(re.sub(r"\[page \d+\]", "", text).strip()) < 20:
        raise ValueError("Scan OCR returned no text")
    return text


def _ocr_pdf_with_tesseract(raw: bytes) -> str:
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "statement.pdf"
        source.write_bytes(raw)
        prefix = Path(folder) / "page"
        subprocess.run(
            ["pdftoppm", "-png", "-r", "200", "-f", "1", "-l", str(MAX_OCR_PAGES), str(source), str(prefix)],
            check=True,
            capture_output=True,
        )
        pages = []
        for index, image in enumerate(sorted(Path(folder).glob("page*.png")), start=1):
            result = subprocess.run(
                ["tesseract", str(image), "stdout", "-l", "eng+chi_tra", "--psm", "6"],
                check=True,
                capture_output=True,
                text=True,
            )
            pages.append(f"[page {index}]\n{result.stdout}")
        return "\n".join(pages)
