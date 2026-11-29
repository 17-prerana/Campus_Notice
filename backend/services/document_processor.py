"""Extract notice text without coupling extraction to summarisation providers."""

from io import BytesIO
from pathlib import Path
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import fitz

from services.gemini_service import GeminiRequestTimeoutError, GeminiService, GeminiServiceError

OCR_MAX_PAGES = 40
OCR_MAX_PIXELS_PER_PAGE = 20_000_000
OCR_MAX_IMAGE_DIMENSION = 4096
GEMINI_OCR_MAX_CONCURRENCY = 2


class DocumentExtractionError(ValueError):
    """Raised when a document cannot yield readable notice text."""
    error_code = 'invalid_pdf'
    status_code = 400


class OcrUnavailableError(RuntimeError):
    """Raised when the local OCR engine is not installed or cannot run."""


def extract_document_text(file_path: Path, file_type: str, mime_type: str, gemini: GeminiService | None, deadline: float | None = None, timings: dict[str, float] | None = None, pdf_page_texts: list[str] | None = None, image_data: bytes | None = None) -> tuple[str, str, list[str]]:
    """Extract text, preferring local Tesseract before optional Gemini OCR."""
    if file_type == 'image':
        return _extract_image_text(file_path, mime_type, gemini, deadline, timings, image_data)
    return _extract_pdf_text(file_path, gemini, deadline, timings, pdf_page_texts)


def _extract_image_text(file_path: Path, mime_type: str, gemini: GeminiService | None, deadline: float | None, timings: dict[str, float] | None = None, image_data: bytes | None = None):
    text, source, warnings = extract_local_image_text(file_path, deadline, timings, image_data)
    if text:
        return text, source, warnings
    if gemini is not None:
        _ensure_time_for_ocr(deadline, gemini)
        started = time.monotonic()
        image_data = image_data if image_data is not None else file_path.read_bytes()
        image_data, normalized_mime = _normalize_image_for_ocr(image_data, mime_type)
        _record_timing(timings, 'image_preprocessing', started)
        started = time.monotonic()
        text = gemini.extract_text_from_image(image_data, normalized_mime, file_path.name)
        _record_timing(timings, 'gemini_ocr', started)
        if text:
            return text, 'Text extracted with Gemini vision OCR from an uploaded image.', _ocr_warnings(text)
    raise _ocr_error('The image could not be read by OCR. Install/configure Tesseract or configure Gemini OCR.')


def extract_local_image_text(file_path: Path, deadline: float | None = None, timings: dict[str, float] | None = None, image_data: bytes | None = None) -> tuple[str, str, list[str]]:
    """Try only local OCR so callers can choose a more efficient provider fallback."""
    if image_data is None:
        read_started = time.monotonic()
        image_data = file_path.read_bytes()
        _record_timing(timings, 'image_preprocessing', read_started)
    try:
        started = time.monotonic()
        try:
            text = _tesseract_bytes(image_data, deadline, file_path.name)
        finally:
            _record_timing(timings, 'local_ocr', started)
        if text:
            return text, 'Text extracted with local Tesseract OCR from an uploaded image.', _ocr_warnings(text)
    except (OcrUnavailableError, DocumentExtractionError):
        return '', '', []
    return '', '', []


def _extract_pdf_text(file_path: Path, gemini: GeminiService | None, deadline: float | None, timings: dict[str, float] | None = None, pdf_page_texts: list[str] | None = None):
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

        page_texts = list(pdf_page_texts) if pdf_page_texts is not None else []
        used_direct_text = any(bool(text) for text in page_texts)
        used_ocr = False
        ocr_sources = set()

        if pdf_page_texts is None:
            detection_started = time.monotonic()
            for page in document:
                started = time.monotonic()
                page_texts.append(page.get_text('text').strip())
                _record_timing(timings, 'pdf_text_extraction', started)
            used_direct_text = any(bool(text) for text in page_texts)
            scanned_indexes = [index for index, text in enumerate(page_texts) if not text]
            _record_timing(timings, 'scanned_page_detection', detection_started)
        else:
            detection_started = time.monotonic()
            scanned_indexes = [index for index, text in enumerate(page_texts) if not text]
            _record_timing(timings, 'scanned_page_detection', detection_started)

        page_failures = {}
        for batch_start in range(0, len(scanned_indexes), GEMINI_OCR_MAX_CONCURRENCY):
            batch_indexes = scanned_indexes[batch_start:batch_start + GEMINI_OCR_MAX_CONCURRENCY]
            # Keep at most two rendered images resident while allowing two
            # independent Gemini requests to overlap.
            rendered_pages = {}
            for index in batch_indexes:
                started = time.monotonic()
                rendered_pages[index] = _render_page(document[index], index)
                _record_timing(timings, 'pdf_page_rendering', started)

            gemini_pages = {}
            for index in batch_indexes:
                page_text = ''
                page_failure = tesseract_failure
                if tesseract_available:
                    try:
                        started = time.monotonic()
                        page_text = _tesseract_bytes(rendered_pages[index], deadline, f'{file_path.name}, page {index + 1}')
                        _record_timing(timings, 'local_ocr', started)
                        if page_text:
                            ocr_sources.add('local Tesseract OCR')
                    except (OcrUnavailableError, DocumentExtractionError) as error:
                        tesseract_available = False
                        page_failure = str(error)
                if page_text:
                    page_texts[index] = page_text
                    used_ocr = True
                elif gemini is not None:
                    gemini_pages[index] = (rendered_pages[index], page_failure)
                else:
                    page_failures[index] = page_failure or 'No OCR provider returned readable text.'

            if gemini_pages:
                ocr_results = _ocr_pages_concurrently(gemini, gemini_pages, file_path.name, deadline, timings)
                for index, (page_text, failure) in ocr_results.items():
                    if page_text:
                        page_texts[index] = page_text
                        ocr_sources.add('Gemini vision OCR')
                        used_ocr = True
                    else:
                        page_failures[index] = failure or 'No OCR provider returned readable text.'

        if page_failures:
            index, detail = min(page_failures.items())
            if isinstance(detail, GeminiServiceError):
                detail.error_code = 'ocr_failure'
                raise detail
            status_code = 503 if not gemini and not tesseract_available else 422
            raise _ocr_error(f'Page {index + 1} of the scanned PDF could not be read. {detail}', status_code)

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
        # Keep ordinary notice pages at the existing 2.5x OCR quality, but cap
        # unusually large pages before allocating a very large bitmap.
        bounds = page.rect
        scale = min(2.5, OCR_MAX_IMAGE_DIMENSION / max(bounds.width, bounds.height))
        pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    except (RuntimeError, ValueError) as error:
        raise DocumentExtractionError('A PDF page could not be rendered for OCR.') from error
    if pixmap.width * pixmap.height > OCR_MAX_PIXELS_PER_PAGE:
        too_large = DocumentExtractionError(f'PDF page {index + 1} is too large for OCR.')
        too_large.error_code = 'ocr_failure'
        raise too_large
    return pixmap.tobytes('png')


def _ocr_pages_concurrently(gemini: GeminiService, pages: dict[int, tuple[bytes, str | None]], file_name: str, deadline: float | None, timings: dict[str, float] | None) -> dict[int, tuple[str, Exception | None]]:
    """OCR at most two independent pages, then return results by page index."""
    results: dict[int, tuple[str, Exception | None]] = {}

    def process(index: int, image_data: bytes) -> tuple[int, str, Exception | None]:
        try:
            _ensure_time_for_ocr(deadline, gemini)
            text = gemini.extract_text_from_image(image_data, 'image/png', f'{file_name}, page {index + 1}').strip()
            return index, text, None
        except Exception as error:  # Provider errors are normalized by GeminiService.
            return index, '', error

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=min(GEMINI_OCR_MAX_CONCURRENCY, len(pages))) as executor:
        futures = [executor.submit(process, index, image_data) for index, (image_data, _) in pages.items()]
        for future in as_completed(futures):
            index, text, failure = future.result()
            results[index] = (text, failure)
    _record_timing(timings, 'gemini_ocr', started)
    return results


def _normalize_image_for_ocr(image_data: bytes, mime_type: str) -> tuple[bytes, str]:
    """Bound image dimensions before sending them to a vision provider.

    Phone photos and screenshots can be several times larger than needed for
    OCR. Keep the original aspect ratio and use a lossless format for PNGs;
    JPEG input is re-encoded at high quality only when it must be resized.
    """
    try:
        from PIL import Image
    except ImportError:
        return image_data, mime_type

    try:
        from io import BytesIO
        with Image.open(BytesIO(image_data)) as image:
            width, height = image.size
            scale = min(1.0, OCR_MAX_IMAGE_DIMENSION / max(width, height))
            if scale == 1.0:
                return image_data, mime_type
            image.load()
            resized = image.resize((max(1, round(width * scale)), max(1, round(height * scale))), Image.Resampling.LANCZOS)
            output = BytesIO()
            output_format = 'PNG' if mime_type == 'image/png' else 'JPEG'
            if output_format == 'JPEG' and resized.mode not in ('RGB', 'L'):
                resized = resized.convert('RGB')
            resized.save(output, format=output_format, quality=95 if output_format == 'JPEG' else None, optimize=True)
            return output.getvalue(), f'image/{output_format.lower()}'
    except (OSError, ValueError):
        # The normal upload validation has already checked the signature. If
        # Pillow cannot decode a valid-looking image, let the OCR provider
        # produce the precise failure rather than fabricating content.
        return image_data, mime_type


def prepare_image_for_ocr(image_data: bytes, mime_type: str) -> tuple[bytes, str]:
    """Apply the bounded, quality-preserving image preparation once per upload."""
    return _normalize_image_for_ocr(image_data, mime_type)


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
    configured_command = os.getenv('TESSERACT_CMD', '').strip()
    if configured_command:
        configured_path = Path(configured_command)
        command_available = configured_path.exists() or shutil.which(configured_command) is not None
    else:
        command_available = shutil.which('tesseract') is not None
    if not command_available:
        raise OcrUnavailableError('Tesseract executable is unavailable.')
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


def extract_pdf_page_texts(file_path: Path, timings: dict[str, float] | None = None) -> list[str]:
    """Read each PDF page's embedded text once for direct/mixed processing."""
    try:
        document = fitz.open(file_path)
    except (fitz.FileDataError, RuntimeError) as error:
        raise DocumentExtractionError('The PDF could not be opened.') from error
    try:
        started = time.monotonic()
        pages = [page.get_text('text').strip() for page in document]
        _record_timing(timings, 'pdf_text_extraction', started)
        detection_started = time.monotonic()
        # Materialize the scanned-page decision once so mixed PDFs can reuse it.
        [index for index, text in enumerate(pages) if not text]
        _record_timing(timings, 'scanned_page_detection', detection_started)
        return pages
    finally:
        document.close()


def extract_pdf_direct_text(file_path: Path, timings: dict[str, float] | None = None, page_texts: list[str] | None = None) -> tuple[str, str, list[str]]:
    """Extract embedded PDF text without requiring OCR or Gemini."""
    pages = page_texts if page_texts is not None else extract_pdf_page_texts(file_path, timings)
    # Only use the route's fast path when every page has selectable text.
    # A mixed PDF must continue into extract_document_text so image-only
    # pages receive OCR instead of being silently omitted.
    if not pages or any(not page for page in pages):
        return '', '', []
    extracted = _format_pages(pages)
    return (extracted, f'Text extracted directly from a {len(pages)}-page PDF.', []) if extracted else ('', '', [])


def _ocr_warnings(text: str) -> list[str]:
    return ['OCR contains one or more unclear sections.'] if '[unclear]' in text.lower() or '[unreadable]' in text.lower() else []


def _record_timing(timings: dict[str, float] | None, name: str, started: float) -> None:
    if timings is not None:
        timings[name] = timings.get(name, 0.0) + (time.monotonic() - started) * 1000
