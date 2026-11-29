"""Versioned API route for document extraction and Gemini summarisation."""

import tempfile
import time
from contextlib import nullcontext
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request
from werkzeug.utils import secure_filename

from services.document_processor import DocumentExtractionError, extract_document_text, extract_local_image_text, extract_pdf_direct_text, extract_pdf_page_texts, prepare_image_for_ocr
from services.file_validation import FileTooLargeError, UnsupportedFileTypeError, UploadValidationError, validate_upload
from services.gemini_service import (
    GeminiService,
    GeminiServiceError,
    GeminiServiceUnavailableError,
)
from services.local_summarizer import LocalSummaryError, summarize_notice as summarize_locally


summarize_bp = Blueprint('summarize', __name__)


@summarize_bp.post('/api/v1/summarize')
def summarize_document():
    """Validate, extract, and summarise one supported college-notice document."""
    started_at = time.monotonic()
    timings: dict[str, float] = {}
    upload = request.files.get('file')
    if upload is None or not upload.filename:
        return _error('A document file is required.', 400)

    filename = secure_filename(upload.filename)
    if not filename:
        return _error('The uploaded file name is invalid.', 400)

    try:
        read_started = time.monotonic()
        data = upload.read()
        timings['upload_read'] = (time.monotonic() - read_started) * 1000
        validation_started = time.monotonic()
        validated = validate_upload(filename, data)
        timings['upload_validation'] = (time.monotonic() - validation_started) * 1000
        current_app.logger.info(
            'Upload received: filename=%s file_type=%s size_bytes=%d',
            filename, validated.file_type, len(data),
        )
        gemini_options = {
            'timeout_ms': current_app.config['GEMINI_REQUEST_TIMEOUT_MS'],
            'retry_attempts': current_app.config['GEMINI_RETRY_ATTEMPTS'],
            'total_budget_ms': current_app.config['GEMINI_TOTAL_BUDGET_MS'],
        }
        fallback_model = current_app.config.get('GEMINI_FALLBACK_MODEL')
        if fallback_model:
            gemini_options['fallback_model'] = fallback_model
        gemini = None
        summary = None
        summary_mode = None
        warning = None
        file_context = tempfile.TemporaryDirectory(prefix='college-notice-') if validated.file_type == 'pdf' else nullcontext(None)
        with file_context as temporary_directory:
            file_path = Path(temporary_directory, filename) if temporary_directory else Path(filename)
            if validated.file_type == 'pdf':
                write_started = time.monotonic()
                file_path.write_bytes(data)
                timings['temporary_file_write'] = (time.monotonic() - write_started) * 1000
            current_app.logger.info('Document extraction started: filename=%s file_type=%s', filename, validated.file_type)
            if validated.file_type == 'pdf':
                # This path is local and fast. Gemini is only constructed if
                # the PDF really needs OCR, so a missing/provider-down Gemini
                # service cannot block valid text-based PDFs.
                pdf_page_texts = extract_pdf_page_texts(file_path, timings)
                extracted_text, source_information, warnings = extract_pdf_direct_text(file_path, timings, pdf_page_texts)
                if not extracted_text and current_app.config['GEMINI_API_KEY']:
                    gemini = GeminiService(current_app.config['GEMINI_API_KEY'], current_app.config['GEMINI_MODEL'], **gemini_options)
                if not extracted_text:
                    extracted_text, source_information, warnings = extract_document_text(file_path, validated.file_type, validated.mime_type, gemini, started_at + current_app.config['DOCUMENT_PROCESSING_BUDGET_MS'] / 1000, timings, pdf_page_texts)
            else:
                if current_app.config['GEMINI_API_KEY']:
                    gemini = GeminiService(current_app.config['GEMINI_API_KEY'], current_app.config['GEMINI_MODEL'], **gemini_options)
                local_text, local_source, local_warnings = extract_local_image_text(
                    file_path, started_at + current_app.config['DOCUMENT_PROCESSING_BUDGET_MS'] / 1000, timings, data,
                )
                if local_text:
                    extracted_text, source_information, warnings = local_text, local_source, local_warnings
                elif gemini is not None:
                    preprocessing_started = time.monotonic()
                    prepared_image, prepared_mime = prepare_image_for_ocr(data, validated.mime_type)
                    timings['image_preprocessing'] = (time.monotonic() - preprocessing_started) * 1000
                    started = time.monotonic()
                    extracted_text, summary = gemini.summarize_image_notice(prepared_image, prepared_mime, filename)
                    timings['image_gemini_combined'] = (time.monotonic() - started) * 1000
                    timings['summary_generation'] = timings['image_gemini_combined']
                    source_information, warnings = 'Text extracted and summarised directly from the uploaded image.', []
                    summary_mode = 'ai'
                else:
                    error = DocumentExtractionError('The image could not be read by OCR. Install/configure Tesseract or configure Gemini OCR.')
                    error.error_code = 'ocr_failure'
                    raise error
        current_app.logger.info('Document extraction completed: filename=%s duration_seconds=%.3f timings_ms=%s', filename, time.monotonic() - started_at, _rounded_timings(timings))
        if not extracted_text.strip():
            raise DocumentExtractionError('No readable text was found in this document.')
        if summary is None:
            summary_started = time.monotonic()
            current_app.logger.info('Gemini summarisation started: filename=%s', filename)
            try:
                if gemini is None:
                    if not current_app.config['GEMINI_API_KEY']:
                        raise GeminiServiceUnavailableError('Gemini is not configured; using local summary.')
                    gemini = GeminiService(current_app.config['GEMINI_API_KEY'], current_app.config['GEMINI_MODEL'], **gemini_options)
                summary = gemini.summarize_notice(extracted_text, source_information, warnings)
                summary_mode = 'ai'
                warning = None
            except GeminiServiceError:
                # Any valid extracted text can be summarized deterministically.
                # OCR failures happen before this block and remain OCR errors.
                summary = summarize_locally(extracted_text, source_information, warnings)
                summary_mode = 'local'
                warning = 'AI summarisation is temporarily unavailable; a local extractive summary was generated.'
                current_app.logger.warning('AI summarisation unavailable; local summary returned: filename=%s', filename)
            timings['summary_generation'] = (time.monotonic() - summary_started) * 1000
            current_app.logger.info(
                'Gemini summarisation completed: filename=%s duration_seconds=%.3f total_duration_seconds=%.3f timings_ms=%s',
                filename, time.monotonic() - summary_started, time.monotonic() - started_at, _rounded_timings(timings),
            )
        else:
            current_app.logger.info('Gemini image OCR+summarisation completed: filename=%s timings_ms=%s', filename, _rounded_timings(timings))
        timings['total_request'] = (time.monotonic() - started_at) * 1000
    except FileTooLargeError as error:
        return _error(str(error), 413)
    except UnsupportedFileTypeError as error:
        return _error(str(error), 415)
    except (UploadValidationError, DocumentExtractionError, LocalSummaryError) as error:
        code = getattr(error, 'error_code', None)
        if isinstance(error, LocalSummaryError):
            code = 'summarization_failure'
        if 'No readable text' in str(error):
            code = 'empty_text'
        status_code = getattr(error, 'status_code', 400)
        return _error(str(error), status_code, code)
    except GeminiServiceError as error:
        current_app.logger.warning(
            'Document processing failed: filename=%s exception_type=%s http_status=%d total_duration_seconds=%.3f',
            filename, type(error).__name__, error.status_code, time.monotonic() - started_at,
        )
        return _error(str(error), error.status_code, getattr(error, 'error_code', None))
    except Exception as error:
        # Keep provider/processing failures diagnosable in Render logs while
        # never returning exception text, prompts, paths, or SDK details to a
        # browser. The application-level handler is still a final safety net
        # for failures outside this route.
        current_app.logger.exception(
            'Unexpected document processing failure: filename=%s exception_type=%s total_duration_seconds=%.3f',
            filename, type(error).__name__, time.monotonic() - started_at,
        )
        return _error('The document could not be processed due to a server error. Please try again later.', 500)

    return jsonify({
        'success': True,
        'filename': filename,
        'file_type': validated.file_type,
        'extracted_text': extracted_text,
        'summary': summary,
        'summary_mode': summary_mode,
        'timings_ms': _rounded_timings(timings),
        **({'warning': warning} if warning else {}),
    }), 200


def _error(message: str, status_code: int, error_code: str | None = None):
    if error_code is None:
        error_code = 'request_error'
        if status_code == 401:
            error_code = 'authentication'
        elif status_code == 403:
            error_code = 'permission'
        elif status_code == 404:
            error_code = 'unsupported_model'
        elif status_code == 429:
            error_code = 'rate_limit'
        elif status_code == 504:
            error_code = 'timeout'
        elif 'OCR' in message:
            error_code = 'ocr_failure'
        elif 'summaris' in message.lower() or 'summary' in message.lower():
            error_code = 'summarization_failure'
    return jsonify({'success': False, 'message': message, 'error_code': error_code, 'status': 'error'}), status_code


def _rounded_timings(timings: dict[str, float]) -> dict[str, int]:
    return {name: round(max(value, 0.0), 2) for name, value in timings.items()}
