"""Extracts text from PDFs and images without combining extraction with summarisation."""

from pathlib import Path
import time

import fitz

from services.gemini_service import GeminiRequestTimeoutError, GeminiService


class DocumentExtractionError(ValueError):
    """Raised when a document cannot yield readable notice text."""

    error_code = 'invalid_pdf'


def extract_document_text(file_path: Path, file_type: str, mime_type: str, gemini: GeminiService, deadline: float | None = None) -> tuple[str, str, list[str]]:
    """Return extracted text, source information, and OCR uncertainty warnings."""
    if file_type == 'image':
        _ensure_time_for_ocr(deadline, gemini)
        text = gemini.extract_text_from_image(file_path.read_bytes(), mime_type, file_path.name)
        return text, 'Text extracted with Gemini vision OCR from an uploaded image.', _ocr_warnings(text)
    return _extract_pdf_text(file_path, gemini, deadline)


def _extract_pdf_text(file_path: Path, gemini: GeminiService, deadline: float | None = None) -> tuple[str, str, list[str]]:
    try:
        document = fitz.open(file_path)
    except (fitz.FileDataError, RuntimeError) as error:
        raise DocumentExtractionError('The PDF could not be opened.') from error

    try:
        pages = [page.get_text('text').strip() for page in document]
        extracted = '\n\n'.join(f'[Page {index + 1}]\n{text}' for index, text in enumerate(pages) if text)
        if extracted:
            return extracted, f'Text extracted directly from a {len(pages)}-page PDF.', []

        ocr_pages = []
        for index, page in enumerate(document):
            _ensure_time_for_ocr(deadline, gemini)
            try:
                image_data = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).tobytes('png')
            except (RuntimeError, ValueError) as error:
                raise DocumentExtractionError('A PDF page could not be rendered for OCR.') from error
            page_text = gemini.extract_text_from_image(image_data, 'image/png', f'{file_path.name}, page {index + 1}')
            ocr_pages.append(f'[Page {index + 1}]\n{page_text}')
        text = '\n\n'.join(ocr_pages).strip()
        if not text:
            raise DocumentExtractionError('No readable text was found in this PDF.')
        warnings = _ocr_warnings(text)
        warnings.insert(0, 'This scanned PDF was transcribed with vision OCR; verify critical details against the original document.')
        return text, f'Text extracted with Gemini vision OCR from a scanned {len(pages)}-page PDF.', warnings
    finally:
        document.close()


def _ensure_time_for_ocr(deadline: float | None, gemini: GeminiService) -> None:
    provider_timeout = max(getattr(gemini, 'timeout_ms', 5_000), 1) / 1000
    if deadline is not None and time.monotonic() + provider_timeout >= deadline:
        error = GeminiRequestTimeoutError('OCR could not finish within the document processing time budget.')
        error.error_code = 'ocr_failure'
        raise error


def extract_pdf_direct_text(file_path: Path) -> tuple[str, str, list[str]]:
    """Extract embedded PDF text without requiring Gemini or rendering pages."""
    try:
        document = fitz.open(file_path)
    except (fitz.FileDataError, RuntimeError) as error:
        raise DocumentExtractionError('The PDF could not be opened.') from error
    try:
        pages = [page.get_text('text').strip() for page in document]
        extracted = '\n\n'.join(
            f'[Page {index + 1}]\n{text}' for index, text in enumerate(pages) if text
        )
        if not extracted:
            return '', '', []
        return extracted, f'Text extracted directly from a {len(pages)}-page PDF.', []
    finally:
        document.close()


def _ocr_warnings(text: str) -> list[str]:
    return ['OCR contains one or more unclear sections.'] if '[unclear]' in text.lower() or '[unreadable]' in text.lower() else []
