"""Standalone, authenticated PDF OCR service for a Vercel Container Function."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Iterator

import fitz
from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from PIL import Image
import pytesseract
from pytesseract import TesseractError, TesseractNotFoundError


MAX_PAGES = 40
MAX_PIXELS_PER_PAGE = 20_000_000
VERCEL_REQUEST_LIMIT = 4_500_000
DEFAULT_UPLOAD_LIMIT = 4 * 1024 * 1024
MAX_TIMEOUT_SECONDS = 290
MAX_TESSERACT_PAGE_TIMEOUT = 30
CHUNK_SIZE = 1024 * 1024
BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(title='College Notice OCR Service', version='1.0.0')


class OCRServiceError(Exception):
    """An expected, safe-to-report OCR service error."""

    def __init__(self, message: str, status_code: int = 422, error_code: str = 'ocr_failure'):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        return default
    return max(minimum, min(value, maximum))


def upload_limit() -> int:
    return _env_int('OCR_MAX_UPLOAD_BYTES', DEFAULT_UPLOAD_LIMIT, 1, VERCEL_REQUEST_LIMIT)


def request_timeout() -> int:
    return _env_int('OCR_TIMEOUT_SECONDS', 240, 1, MAX_TIMEOUT_SECONDS)


def tessdata_prefix() -> str:
    return os.getenv('TESSDATA_PREFIX', '/usr/share/tesseract-ocr/5/tessdata')


def shared_secret() -> str:
    return os.getenv('OCR_SHARED_SECRET', '')


def _token_is_valid(token: str | None) -> bool:
    configured = shared_secret()
    if not configured or len(configured) < 32 or not token:
        return False
    return hmac.compare_digest(token.encode('utf-8'), configured.encode('utf-8'))


def _require_auth(token: str | None) -> None:
    if not _token_is_valid(token):
        raise HTTPException(status_code=401, detail={'success': False, 'error_code': 'authentication', 'message': 'Valid OCR authentication is required.'})


def _tesseract_command() -> str:
    return os.getenv('TESSERACT_CMD', 'tesseract')


def _tesseract_check() -> tuple[str, list[str]]:
    command = _tesseract_command()
    try:
        version_result = subprocess.run([command, '--version'], capture_output=True, text=True, timeout=3, check=True)
        languages_result = subprocess.run(
            [command, '--tessdata-dir', tessdata_prefix(), '--list-langs'],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise OCRServiceError('Tesseract OCR is unavailable.', 503, 'ocr_unavailable')
    languages = [line.strip() for line in languages_result.stdout.splitlines()[1:] if line.strip()]
    if 'eng' not in languages:
        raise OCRServiceError('English OCR language data is unavailable.', 503, 'ocr_unavailable')
    version = version_result.stdout.splitlines()[0] if version_result.stdout else 'unknown'
    return version, languages


def _health_payload() -> dict[str, object]:
    try:
        version, languages = _tesseract_check()
        return {'success': True, 'status': 'healthy', 'ocr_available': True, 'tesseract_version': version, 'languages': languages}
    except OCRServiceError:
        return {'success': False, 'status': 'degraded', 'ocr_available': False, 'tesseract_version': None, 'languages': []}


@app.get('/health')
def health() -> dict[str, object]:
    """Liveness only; does not reveal paths, configuration, or secrets."""
    return {'success': True, 'status': 'healthy', 'service': 'college-notice-ocr'}


@app.get('/ready')
def ready() -> JSONResponse:
    """Readiness check for Tesseract, English data, and service configuration."""
    payload = _health_payload()
    if len(shared_secret()) < 32:
        payload = {'success': False, 'status': 'degraded', 'ocr_available': False, 'tesseract_version': None, 'languages': []}
    return JSONResponse(payload, status_code=200 if payload['success'] else 503)


@contextmanager
def _temporary_upload(upload: UploadFile, limit: int) -> Iterator[Path]:
    content_length = upload.headers.get('content-length')
    if content_length and content_length.isdigit() and int(content_length) > limit:
        raise OCRServiceError('The uploaded PDF exceeds the service size limit.', 413, 'file_too_large')
    # Use the platform temp directory. On Vercel this resolves to /tmp, while
    # keeping the service testable on Windows and other local environments.
    temporary = tempfile.NamedTemporaryFile(prefix='ocr-', suffix='.pdf', dir=tempfile.gettempdir(), delete=False)
    path = Path(temporary.name)
    total = 0
    try:
        with temporary:
            while True:
                chunk = upload.file.read(CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise OCRServiceError('The uploaded PDF exceeds the service size limit.', 413, 'file_too_large')
                temporary.write(chunk)
        yield path
    finally:
        path.unlink(missing_ok=True)


def _render_page(page: fitz.Page, page_number: int) -> bytes:
    try:
        pixmap = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
    except (RuntimeError, ValueError) as error:
        raise OCRServiceError('A PDF page could not be rendered.', 422, 'ocr_failure') from error
    if pixmap.width * pixmap.height > MAX_PIXELS_PER_PAGE:
        raise OCRServiceError(f'PDF page {page_number} exceeds the OCR image limit.', 422, 'ocr_failure')
    return pixmap.tobytes('png')


def _ocr_image(image_data: bytes) -> str:
    try:
        with Image.open(__import__('io').BytesIO(image_data)) as image:
            return pytesseract.image_to_string(
                image,
                lang='eng',
                config=f'--psm 6 --tessdata-dir "{tessdata_prefix()}"',
                timeout=_env_int('TESSERACT_PAGE_TIMEOUT_SECONDS', 30, 1, MAX_TESSERACT_PAGE_TIMEOUT),
            ).strip()
    except TesseractNotFoundError as error:
        raise OCRServiceError('Tesseract OCR is unavailable.', 503, 'ocr_unavailable') from error
    except TesseractError as error:
        raise OCRServiceError('Tesseract could not read a PDF page.', 422, 'ocr_failure') from error
    except RuntimeError as error:
        raise OCRServiceError('OCR exceeded the per-page time limit.', 504, 'ocr_timeout') from error
    except OSError as error:
        raise OCRServiceError('The rendered PDF page could not be read by OCR.', 422, 'ocr_failure') from error


def _extract_pdf(path: Path) -> tuple[str, str, int]:
    pdf_bytes = path.read_bytes()
    try:
        # Opening from bytes avoids PyMuPDF retaining a platform file handle
        # after malformed-PDF parsing fails, which can prevent temp cleanup on
        # Windows. The upload is already bounded to the Vercel request limit.
        document = fitz.open(stream=pdf_bytes, filetype='pdf')
    except (fitz.FileDataError, RuntimeError) as error:
        raise OCRServiceError('The uploaded file is not a readable PDF.', 422, 'invalid_pdf') from error
    try:
        page_count = len(document)
        if page_count > MAX_PAGES:
            raise OCRServiceError(f'PDFs are limited to {MAX_PAGES} pages.', 422, 'page_limit')
        direct_pages = [page.get_text('text').strip() for page in document]
        direct_text = _format_pages(direct_pages)
        if direct_text:
            return direct_text, 'embedded_text', page_count

        _tesseract_check()
        ocr_pages: list[str] = []
        for index, page in enumerate(document):
            image_data = _render_page(page, index + 1)
            ocr_pages.append(_ocr_image(image_data))
            del image_data
        text = _format_pages(ocr_pages)
        if not text:
            raise OCRServiceError('No readable text was found in the PDF.', 422, 'empty_text')
        return text, 'tesseract', page_count
    finally:
        document.close()


def _format_pages(pages: list[str]) -> str:
    return '\n\n'.join(f'[Page {index + 1}]\n{text}' for index, text in enumerate(pages) if text.strip()).strip()


async def _process_upload(upload: UploadFile) -> tuple[str, str, int]:
    with _temporary_upload(upload, upload_limit()) as path:
        return await asyncio.wait_for(asyncio.to_thread(_extract_pdf, path), timeout=request_timeout())


@app.post('/ocr')
async def ocr(file: UploadFile = File(...), x_ocr_token: str | None = Header(default=None, alias='X-OCR-Token')) -> dict[str, object]:
    _require_auth(x_ocr_token)
    if file.content_type not in (None, '', 'application/pdf'):
        raise HTTPException(status_code=415, detail={'success': False, 'error_code': 'unsupported_file_type', 'message': 'Only PDF uploads are supported.'})
    try:
        text, engine, page_count = await _process_upload(file)
        return {'success': True, 'text': text, 'pages': page_count, 'ocr_engine': engine}
    except OCRServiceError as error:
        raise HTTPException(status_code=error.status_code, detail={'success': False, 'error_code': error.error_code, 'message': str(error)}) from error
    except asyncio.TimeoutError as error:
        raise HTTPException(status_code=504, detail={'success': False, 'error_code': 'ocr_timeout', 'message': 'OCR exceeded the service time limit.'}) from error
    except Exception as error:
        # Keep internal exceptions and paths out of the response. The platform
        # logger still receives the exception type without document contents.
        print(f'OCR request failed: exception_type={type(error).__name__}')
        raise HTTPException(status_code=500, detail={'success': False, 'error_code': 'internal_error', 'message': 'The OCR request could not be processed.'}) from error
