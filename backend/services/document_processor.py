"""Extract notice text without coupling extraction to summarisation providers."""

from io import BytesIO
from pathlib import Path
import os
import subprocess
import time

import fitz

from services.gemini_service import GeminiRequestTimeoutError, GeminiService

OCR_MAX_PAGES = 40
OCR_MAX_PIXELS_PER_PAGE = 20_000_000


class DocumentExtractionError(ValueError):
    """Raised when a document cannot yield readable notice text."""
    error_code = 'invalid_pdf'
    status_code = 400


class OcrUnavailableError(RuntimeError):
    """Raised when the local OCR engine is not installed or cannot run."""


def extract_document_text(file_path: Path, file_type: str, mime_type: str, gemini: GeminiService | None, deadline: float | None = None) -> tuple[str, str, list[str]]:
    """Extract text, preferring local Tesseract before optional Gemini OCR."""
    if file_type == 'image':
        return _extract_image_text(file_path, mime_type, gemini, deadline)
    return _extract_pdf_text(file_path, gemini, deadline)


def _extract_image_text(file_path: Path, mime_type: str, gemini: GeminiService | None, deadline: float | None):
    try:
        text = _tesseract_bytes(file_path.read_bytes(), deadline, file_path.name)
        if text:
            return text, 'Text extracted with local Tesseract OCR from an uploaded image.', _ocr_warnings(text)
    except (OcrUnavailableError, DocumentExtractionError):
        pass
    if gemini is not None:
        _ensure_time_for_ocr(deadline, gemini)
        text = gemini.extract_text_from_image(file_path.read_bytes(), mime_type, file_path.name)
        if text:
            return text, 'Text extracted with Gemini vision OCR from an uploaded image.', _ocr_warnings(text)
    raise _ocr_error('The image could not be read by OCR. Install/configure Tesseract or configure Gemini OCR.')


def _extract_pdf_text(file_path: Path, gemini: GeminiService | None, deadline: float | None):
    try:
        document = fitz.open(file_path)
    except (fitz.FileDataError, RuntimeError) as error:
        raise DocumentExtractionError('The PDF could not be opened.') from error
    try:
        page_count = len(document)
        if page_count > OCR_MAX_PAGES:
            raise _ocr_error(f'This PDF has {page_count} pages; OCR is limited to {OCR_MAX_PAGES} pages per request.')

        try:
            _ensure_tesseract_available()
            tesseract_available = True
            tesseract_failure = None
        except OcrUnavailableError as error:
            tesseract_available = False
            tesseract_failure = str(error)

        page_texts = []
        used_direct_text = False
        used_ocr = False
        ocr_sources = set()

        for index, page in enumerate(document):
            direct_text = page.get_text('text').strip()
            if direct_text:
                page_texts.append(direct_text)
                used_direct_text = True
                continue

            image_data = _render_page(page, index)
            page_text = ''
            page_failure = tesseract_failure
            if tesseract_available:
                try:
                    page_text = _tesseract_bytes(image_data, deadline, f'{file_path.name}, page {index + 1}')
                    if page_text:
                        ocr_sources.add('local Tesseract OCR')
                except (OcrUnavailableError, DocumentExtractionError) as error:
                    # A single bad/slow local OCR attempt must still permit the
                    # optional Gemini fallback for this page. The failure is
                    # retained for a useful final diagnostic if both fail.
                    tesseract_available = False
                    page_failure = str(error)

            if not page_text and gemini is not None:
                _ensure_time_for_ocr(deadline, gemini)
                page_text = gemini.extract_text_from_image(
                    image_data, 'image/png', f'{file_path.name}, page {index + 1}',
                ).strip()
                if page_text:
                    ocr_sources.add('Gemini vision OCR')

            if not page_text:
                detail = page_failure or 'No OCR provider returned readable text.'
                status_code = 503 if not gemini and not tesseract_available else 422
                raise _ocr_error(f'Page {index + 1} of the scanned PDF could not be read. {detail}', status_code)
            page_texts.append(page_text)
            used_ocr = True

        extracted = _format_pages(page_texts)
        if not extracted:
            raise _ocr_error('No readable text was found in this PDF.')

        if used_ocr:
            source = ' and '.join(sorted(ocr_sources))
            if used_direct_text:
                source_information = f'Text extracted directly and with {source} from a mixed {page_count}-page PDF.'
            else:
                source_information = f'Text extracted with {source} from a scanned {page_count}-page PDF.'
            warnings = _ocr_warnings(extracted)
            warnings.insert(0, 'OCR was used for one or more PDF pages; verify critical details against the original document.')
            return extracted, source_information, warnings

        return extracted, f'Text extracted directly from a {page_count}-page PDF.', []
    finally:
        document.close()


def _render_page(page, index: int) -> bytes:
    try:
        # 2.5x gives printed scans enough detail for OCR while remaining under
        # the per-page pixel guard for ordinary notice pages. PyMuPDF applies
        # the page's declared rotation while rendering.
        pixmap = page.get_pixmap(matrix=fitz.Matrix(2.5, 2.5), alpha=False)
    except (RuntimeError, ValueError) as error:
        raise DocumentExtractionError('A PDF page could not be rendered for OCR.') from error
    if pixmap.width * pixmap.height > OCR_MAX_PIXELS_PER_PAGE:
        too_large = DocumentExtractionError(f'PDF page {index + 1} is too large for OCR.')
        too_large.error_code = 'ocr_failure'
        raise too_large
    return pixmap.tobytes('png')


def _resolve_tesseract_command() -> str:
    configured = os.getenv('TESSERACT_CMD', '').strip()
    if not configured:
        return 'tesseract'
    candidate = Path(configured)
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    return str(candidate)


def _tessdata_prefix() -> str:
    configured = os.getenv('TESSDATA_PREFIX', '').strip()
    if not configured:
        return ''
    candidate = Path(configured)
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    return str(candidate)


def _ensure_tesseract_available() -> dict[str, object]:
    command = _resolve_tesseract_command()
    tessdata = _tessdata_prefix()
    try:
        version = subprocess.run([command, '--version'], capture_output=True, text=True, timeout=3, check=True)
        list_args = [command]
        if tessdata:
            list_args.extend(['--tessdata-dir', tessdata])
        list_args.append('--list-langs')
        languages = subprocess.run(list_args, capture_output=True, text=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise OcrUnavailableError('Tesseract executable is unavailable.') from error
    available_languages = [line.strip() for line in languages.stdout.splitlines()[1:] if line.strip()]
    if 'eng' not in available_languages:
        raise OcrUnavailableError('Tesseract English language data is unavailable.')
    return {'version': version.stdout.splitlines()[0] if version.stdout else 'unknown', 'languages': available_languages}


def get_tesseract_diagnostic() -> dict[str, object]:
    """Return safe OCR capability information without paths or secrets."""
    try:
        details = _ensure_tesseract_available()
        return {'available': True, **details}
    except OcrUnavailableError:
        return {'available': False, 'version': None, 'languages': [], 'message': 'Tesseract OCR is not available in this runtime.'}


def _tessdata_config() -> str:
    tessdata = _tessdata_prefix()
    return f'--tessdata-dir "{tessdata}"' if tessdata else ''


def _tesseract_bytes(image_data: bytes, deadline: float | None, label: str) -> str:
    try:
        import pytesseract
        from PIL import Image
        from pytesseract import TesseractError, TesseractNotFoundError
    except ImportError as error:
        raise OcrUnavailableError('Tesseract OCR dependencies are not installed.') from error
    command = os.getenv('TESSERACT_CMD')
    if command:
        pytesseract.pytesseract.tesseract_cmd = command
    timeout = max(deadline - time.monotonic(), 0.5) if deadline is not None else None
    try:
        with Image.open(BytesIO(image_data)) as image:
            # Grayscale plus contrast normalization improves uneven phone and
            # photocopy scans without adding another external dependency.
            from PIL import ImageOps
            normalized = ImageOps.autocontrast(image.convert('L'))
            return pytesseract.image_to_string(
                normalized,
                config=f'--psm 6 {_tessdata_config()}'.strip(),
                timeout=timeout,
            ).strip()
    except (TesseractError, TesseractNotFoundError, OSError) as error:
        raise OcrUnavailableError(f'Tesseract could not process {label}.') from error
    except RuntimeError as error:
        raise DocumentExtractionError('Tesseract OCR timed out while reading the document.') from error


def _format_pages(pages: list[str]) -> str:
    return '\n\n'.join(f'[Page {index + 1}]\n{text}' for index, text in enumerate(pages) if text.strip()).strip()


def _ocr_error(message: str, status_code: int = 422) -> DocumentExtractionError:
    error = DocumentExtractionError(message)
    error.error_code = 'ocr_failure'
    error.status_code = status_code
    return error


def _ensure_time_for_ocr(deadline: float | None, gemini: GeminiService) -> None:
    provider_timeout = max(getattr(gemini, 'timeout_ms', 5_000), 1) / 1000
    if deadline is not None and time.monotonic() + provider_timeout >= deadline:
        error = GeminiRequestTimeoutError('OCR could not finish within the document processing time budget.')
        error.error_code = 'ocr_failure'
        raise error


def extract_pdf_direct_text(file_path: Path) -> tuple[str, str, list[str]]:
    """Extract embedded PDF text without requiring OCR or Gemini."""
    try:
        document = fitz.open(file_path)
    except (fitz.FileDataError, RuntimeError) as error:
        raise DocumentExtractionError('The PDF could not be opened.') from error
    try:
        pages = [page.get_text('text').strip() for page in document]
        # Only use the route's fast path when every page has selectable text.
        # A mixed PDF must continue into extract_document_text so image-only
        # pages receive OCR instead of being silently omitted.
        if not pages or any(not page for page in pages):
            return '', '', []
        extracted = _format_pages(pages)
        return (extracted, f'Text extracted directly from a {len(document)}-page PDF.', []) if extracted else ('', '', [])
    finally:
        document.close()


def _ocr_warnings(text: str) -> list[str]:
    return ['OCR contains one or more unclear sections.'] if '[unclear]' in text.lower() or '[unreadable]' in text.lower() else []
