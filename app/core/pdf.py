"""PDF merging, audit-trail appending, and text extraction utilities."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pypdf
from PIL import Image

from app.core.logging import get_logger

logger = get_logger("core.pdf")

_SUPPORTED_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff"}


def merge_attachments_to_pdf(file_paths: list[str], output_path: str) -> str:
    """
    Combine downloaded PDF and image files into a single combined PDF.

    Converts non-RGB images (RGBA, palette, grayscale) to RGB in memory before appending.
    """
    pdf_writer = pypdf.PdfWriter()

    for file_path_str in file_paths:
        file_path = Path(file_path_str)
        if not file_path.exists():
            logger.warning(f"Attachment not found, skipping PDF merge entry: {file_path}")
            continue

        suffix = file_path.suffix.lower()
        if suffix == ".pdf":
            try:
                reader = pypdf.PdfReader(str(file_path))
                for page in reader.pages:
                    pdf_writer.add_page(page)
            except Exception as exc:
                logger.error(f"Failed to read PDF {file_path}: {exc}")
        elif suffix in _SUPPORTED_IMAGE_SUFFIXES:
            try:
                with Image.open(str(file_path)) as image:
                    rgb_image = image.convert("RGB") if image.mode != "RGB" else image
                    img_buffer = io.BytesIO()
                    rgb_image.save(img_buffer, format="PDF", resolution=100.0)
                    img_buffer.seek(0)
                    img_reader = pypdf.PdfReader(img_buffer)
                    for page in img_reader.pages:
                        pdf_writer.add_page(page)
            except Exception as exc:
                logger.error(f"Failed to convert image {file_path} to PDF: {exc}")
        else:
            logger.warning(f"Skipping unsupported attachment format '{suffix}' ({file_path.name})")

    if len(pdf_writer.pages) == 0:
        raise ValueError("No valid pages could be extracted or merged from attachments.")

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "wb") as out_file:
        pdf_writer.write(out_file)

    logger.info(f"Wrote merged PDF ({len(pdf_writer.pages)} pages) to {output_path}")
    return output_path


def append_pdf(base_pdf_path: str, append_pdf_path: str, output_path: str) -> str:
    """Append pages from append_pdf_path (e.g. Audit Report) onto base_pdf_path."""
    if not os.path.exists(base_pdf_path):
        raise FileNotFoundError(f"Base PDF not found: {base_pdf_path}")
    if not os.path.exists(append_pdf_path):
        raise FileNotFoundError(f"Append PDF not found: {append_pdf_path}")

    pdf_writer = pypdf.PdfWriter()
    for src_path in (base_pdf_path, append_pdf_path):
        reader = pypdf.PdfReader(src_path)
        for page in reader.pages:
            pdf_writer.add_page(page)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "wb") as out_file:
        pdf_writer.write(out_file)

    logger.info(f"Saved combined audit PDF ({len(pdf_writer.pages)} pages) to {output_path}")
    return output_path


def extract_text_from_pdf(pdf_path: str) -> str:
    """Extract concatenated page text from a single PDF file."""
    if not pdf_path or not os.path.exists(pdf_path) or not pdf_path.lower().endswith(".pdf"):
        return ""
    try:
        reader = pypdf.PdfReader(pdf_path)
        pages: list[str] = []
        for idx, page in enumerate(reader.pages):
            txt = (page.extract_text() or "").strip()
            if txt:
                pages.append(f"--- Page {idx + 1} ---\n{txt}")
        return "\n\n".join(pages)
    except Exception as exc:
        logger.warning(f"Could not extract text from PDF {pdf_path}: {exc}")
        return ""


def extract_text_from_pdfs(file_paths: list[str]) -> str:
    """Extract labelled text across multiple PDF files."""
    sections: list[str] = []
    for fp in file_paths:
        text = extract_text_from_pdf(fp)
        if text:
            sections.append(f"=== Document: {os.path.basename(fp)} ===\n{text}")
    return "\n\n".join(sections)
