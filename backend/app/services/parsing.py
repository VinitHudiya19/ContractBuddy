from __future__ import annotations

from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING
from zipfile import BadZipFile, ZipFile

from app.core.exceptions import UnsupportedFileTypeError, ValidationError
from app.models.enums import FileType
from app.services.chunking import TextBlock

if TYPE_CHECKING:
    import fitz

_MAX_DOCX_EXPANDED_BYTES = 80 * 1024 * 1024
_MAX_PDF_PAGES = 1000
_pdf_lock = Lock()
_MAX_EXTRACTED_CHARS = 2_000_000


def validate_format(path: Path, file_type: FileType) -> None:
    with path.open("rb") as source:
        header = source.read(8)
    if file_type is FileType.pdf and header.startswith(b"%PDF-"):
        return
    if file_type is FileType.docx and header.startswith(b"PK"):
        try:
            with ZipFile(path) as archive:
                entries = archive.infolist()
                if (
                    len(entries) > 5000
                    or sum(e.file_size for e in entries) > _MAX_DOCX_EXPANDED_BYTES
                ):
                    raise ValidationError("The Word document expands beyond the supported size.")
                if {"[Content_Types].xml", "word/document.xml"} <= set(archive.namelist()):
                    return
        except BadZipFile:
            pass
    raise UnsupportedFileTypeError("The contents do not match the selected PDF or DOCX format.")


def parse_document(path: Path, file_type: FileType) -> tuple[list[TextBlock], int | None]:
    validate_format(path, file_type)
    blocks, count = _parse_pdf(path) if file_type is FileType.pdf else _parse_docx(path)
    if sum(len(block.text) for block in blocks) > _MAX_EXTRACTED_CHARS:
        raise ValidationError("The document contains more text than can be indexed.")
    return blocks, count


def _pdf_blocks(page: fitz.Page, number: int) -> list[TextBlock]:
    import fitz

    text = page.get_text("blocks", flags=fitz.TEXTFLAGS_TEXT, sort=True)
    if not text:
        return []
    tables = []
    if page.get_drawings():
        try:
            for table in page.find_tables(strategy="lines_strict").tables:
                rows = [
                    " | ".join(" ".join((cell or "").split()) for cell in row)
                    for row in table.extract()
                    if any(cell for cell in row)
                ]
                if rows:
                    tables.append((fitz.Rect(table.bbox), "\n".join(rows)))
        except (RuntimeError, ValueError):
            pass

    ordered = [(rect.y0, rect.x0, TextBlock(rows, number, table=True)) for rect, rows in tables]
    for x0, y0, x1, y1, content, *_ in text:
        rect = fitz.Rect(x0, y0, x1, y1)
        if not content.strip() or any(
            (rect & table).get_area() >= 0.9 * rect.get_area() for table, _ in tables
        ):
            continue
        ordered.append((y0, x0, TextBlock(content.strip(), number)))
    return [block for _, _, block in sorted(ordered, key=lambda item: item[:2])]


def _parse_pdf(path: Path) -> tuple[list[TextBlock], int]:
    import fitz

    blocks: list[TextBlock] = []
    chars = 0
    try:
        # MuPDF must not parse multiple documents concurrently inside this process.
        with _pdf_lock, fitz.open(path, filetype="pdf") as document:
            if document.needs_pass:
                raise ValidationError("Unlock the PDF before uploading it.")
            if document.page_count > _MAX_PDF_PAGES:
                raise ValidationError(f"PDFs can contain up to {_MAX_PDF_PAGES} pages.")
            for page_number, page in enumerate(document, start=1):
                page_blocks = _pdf_blocks(page, page_number)
                chars += sum(len(block.text) for block in page_blocks)
                if chars > _MAX_EXTRACTED_CHARS:
                    raise ValidationError("The document contains more text than can be indexed.")
                blocks.extend(page_blocks)
            page_count = document.page_count
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError("The PDF is damaged or unreadable.") from exc
    if not blocks:
        raise ValidationError(
            "This PDF has no selectable text. Run OCR on scanned pages and upload again."
        )
    return blocks, page_count


def _parse_docx(path: Path) -> tuple[list[TextBlock], None]:
    import docx
    from docx.table import Table

    blocks: list[TextBlock] = []
    try:
        document = docx.Document(str(path))
        for item in document.iter_inner_content():
            if isinstance(item, Table):
                rows = [
                    " | ".join(" ".join(cell.text.split()) for cell in row.cells)
                    for row in item.rows
                    if any(cell.text.strip() for cell in row.cells)
                ]
                if rows:
                    blocks.append(TextBlock("\n".join(rows), table=True))
            elif item.text.strip():
                style = (item.style.name or "") if item.style else ""
                blocks.append(TextBlock(item.text.strip(), heading=style.startswith("Heading")))
    except Exception as exc:
        raise ValidationError("The Word document is damaged or unreadable.") from exc
    if not blocks:
        raise ValidationError("This Word document has no readable text.")
    return blocks, None
