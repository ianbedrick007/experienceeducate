import os
import io
from pathlib import Path
from PIL import Image
import pypdf


def merge_attachments_to_pdf(file_paths: list[str], output_path: str) -> str:
    """
    Combines a list of downloaded files (PDFs and images) into a single PDF.
    Converts transparent PNGs / RGBA / palette images to RGB before saving.
    """
    print(f"[PDF Merger] Starting PDF merge operation. Output: {output_path}")
    print(f"   Files to process: {file_paths}")

    pdf_writer = pypdf.PdfWriter()
    valid_files_processed = 0

    for file_path_str in file_paths:
        file_path = Path(file_path_str)
        if not file_path.exists():
            print(f"[PDF Merger] WARNING: File not found, skipping: {file_path}")
            continue

        suffix = file_path.suffix.lower()
        print(f"   Processing file: {file_path.name} (type: {suffix})")

        if suffix == '.pdf':
            try:
                pdf_reader = pypdf.PdfReader(str(file_path))
                print(f"   - Adding {len(pdf_reader.pages)} page(s) from PDF.")
                for page in pdf_reader.pages:
                    pdf_writer.add_page(page)
                valid_files_processed += 1
            except Exception as e:
                print(f"[PDF Merger] ERROR: Failed to read PDF {file_path}: {e}")

        elif suffix in ['.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tiff']:
            try:
                image = Image.open(str(file_path))
                # Ensure image is in RGB format for PDF compatibility (handles RGBA, P, L, etc.)
                if image.mode != 'RGB':
                    image = image.convert('RGB')

                # Convert in-memory to avoid writing temp file on disk
                img_bytes_io = io.BytesIO()
                image.save(img_bytes_io, format="PDF", resolution=100.0)
                img_bytes_io.seek(0)

                img_pdf_reader = pypdf.PdfReader(img_bytes_io)
                print(f"   - Converted image and adding {len(img_pdf_reader.pages)} page(s).")
                for page in img_pdf_reader.pages:
                    pdf_writer.add_page(page)
                valid_files_processed += 1
            except Exception as e:
                print(f"[PDF Merger] ERROR: Failed to convert image {file_path} to PDF: {e}")

        else:
            print(f"[PDF Merger] Skipping unsupported file format: {suffix} for {file_path.name}")

    if len(pdf_writer.pages) == 0:
        raise ValueError("No valid pages could be extracted or merged from the provided attachments.")

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, 'wb') as out_file:
        pdf_writer.write(out_file)

    print(f"[PDF Merger] SUCCESS: Wrote merged PDF ({len(pdf_writer.pages)} total pages) to: {output_path}")
    return output_path


def append_pdf(base_pdf_path: str, append_pdf_path: str, output_path: str) -> str:
    """
    Appends the contents of append_pdf_path (e.g. Audit Report) to the end of base_pdf_path.
    """
    print(f"[PDF Merger] Appending PDF: {append_pdf_path} to {base_pdf_path}")
    if not os.path.exists(base_pdf_path):
        raise FileNotFoundError(f"Base PDF not found: {base_pdf_path}")
    if not os.path.exists(append_pdf_path):
        raise FileNotFoundError(f"Append PDF not found: {append_pdf_path}")

    pdf_writer = pypdf.PdfWriter()

    # 1. Read base PDF
    base_reader = pypdf.PdfReader(base_pdf_path)
    for page in base_reader.pages:
        pdf_writer.add_page(page)
    print(f"   - Added {len(base_reader.pages)} pages from base PDF.")

    # 2. Read append PDF (Audit Trail)
    append_reader = pypdf.PdfReader(append_pdf_path)
    for page in append_reader.pages:
        pdf_writer.add_page(page)
    print(f"   - Added {len(append_reader.pages)} pages from Audit Trail PDF.")

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, 'wb') as out_file:
        pdf_writer.write(out_file)

    print(f"[PDF Merger] SUCCESS: Combined PDF saved to {output_path} ({len(pdf_writer.pages)} total pages)")
    return output_path