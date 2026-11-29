"""Route tests for upload validation and safe Gemini failure handling."""

import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz

from app import create_app
from services.document_processor import DocumentExtractionError, OcrUnavailableError, extract_document_text, extract_pdf_direct_text, get_tesseract_diagnostic
import httpx

from services.gemini_service import (
    GeminiAuthenticationError,
    GeminiBadRequestError,
    GeminiModelNotFoundError,
    GeminiRateLimitError,
    GeminiRequestTimeoutError,
    GeminiService,
    GeminiServiceUnavailableError,
)
from services.local_summarizer import NOT_MENTIONED, summarize_notice as summarize_locally
from services.notice_details import extract_deadlines


def text_pdf_bytes() -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), 'Exam notice: submit the form by 20 December 2026.')
    data = document.tobytes()
    document.close()
    return data


def image_bytes(kind: str) -> bytes:
    # Signatures are enough for route validation; Gemini extraction is mocked below.
    return b'\xff\xd8\xff\xe0test' if kind == 'jpeg' else b'\x89PNG\r\n\x1a\nimage'


SUMMARY = {
    'short_summary': 'Exam form deadline',
    'detailed_summary': 'Students must submit the exam form by 20 December 2026.',
    'important_dates': ['20 December 2026'],
    'target_audience': 'Students',
    'department': 'Examination Cell',
    'urgency': 'High',
    'action_items': ['Submit the form'],
    'important_instructions': ['Use the prescribed form'],
    'source_information': 'ignored by route mock',
    'uncertainty_warnings': [],
}

NOTICE_TEXT = '''COLLEGE NOTICE: Annual Science Seminar
All final-year B.Sc. students are eligible to attend the Annual Science Seminar.
The seminar will be held on 20 December 2026 at the Main Auditorium.
Students must register by 15 December 2026 and submit their college ID card copy.
For assistance, contact the Science Department at science@example.edu.
'''


class SummarizeRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config.update(TESTING=True, GEMINI_API_KEY='test-key', GEMINI_MODEL='test-model')
        self.client = self.app.test_client()

    def post_file(self, data: bytes, filename: str):
        return self.client.post('/api/v1/summarize', data={'file': (io.BytesIO(data), filename)})

    def test_health_check(self):
        response = self.client.get('/api/health')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['status'], 'healthy')
        self.assertTrue(response.json['success'])

    def test_deadline_metadata_preserves_page_reference(self):
        deadlines = extract_deadlines('[Page 1]\nRegister by 15 December 2026.\n[Page 2]\nThe seminar is held on 20 December 2026.')
        self.assertEqual(deadlines[0]['date'], '15 December 2026')
        self.assertEqual(deadlines[0]['source_page'], 1)
        self.assertEqual(deadlines[1]['source_page'], 2)

    @patch('routes.chat.GeminiService')
    def test_chat_requires_context_and_returns_grounded_answer(self, gemini_class):
        missing = self.client.post('/api/v1/chat', json={'question': 'When is the deadline?'})
        self.assertEqual(missing.status_code, 400)
        gemini_class.return_value.answer_notice_question.return_value = 'Register by 15 December 2026. [Page 1]'
        response = self.client.post('/api/v1/chat', json={'question': 'When is the deadline?', 'document_text': '[Page 1]\nRegister by 15 December 2026.'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('[Page 1]', response.json['answer'])

    @patch('routes.health.get_tesseract_diagnostic', return_value={'available': False, 'version': None, 'languages': [], 'message': 'Tesseract OCR is not available in this runtime.'})
    def test_ocr_health_check_is_safe_when_binary_is_missing(self, _diagnostic):
        response = self.client.get('/api/health/ocr')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json['success'])
        self.assertEqual(response.json['status'], 'degraded')
        self.assertNotIn('path', response.json)

    @patch('routes.summarize.extract_document_text')
    @patch('routes.summarize.GeminiService')
    def test_text_pdf_returns_summary(self, gemini_class, extract_text):
        gemini_class.return_value.summarize_notice.return_value = SUMMARY
        extract_text.return_value = ('Exam notice', 'Direct PDF text.', [])
        response = self.post_file(text_pdf_bytes(), 'exam_notice.pdf')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['success'])
        self.assertEqual(response.json['filename'], 'exam_notice.pdf')
        self.assertEqual(response.json['file_type'], 'pdf')
        self.assertIn('Exam notice:', response.json['extracted_text'])
        self.assertEqual(response.json['summary'], SUMMARY)
        self.assertEqual(response.json['summary_mode'], 'ai')
        self.assertNotIn('warning', response.json)
        gemini_class.assert_called_once_with(
            'test-key', 'test-model', timeout_ms=20_000, retry_attempts=1, total_budget_ms=60_000,
            fallback_model='gemini-3.5-flash-lite',
        )

    @patch('routes.summarize.extract_local_image_text')
    @patch('routes.summarize.GeminiService')
    def test_jpg_jpeg_and_png_use_one_multimodal_summary_call(self, gemini_class, local_text):
        gemini_class.return_value.summarize_image_notice.return_value = ('[Page 1]\nNotice', SUMMARY)
        local_text.return_value = ('', '', [])
        for filename, data in [('notice.jpg', image_bytes('jpeg')), ('notice.jpeg', image_bytes('jpeg')), ('notice.png', image_bytes('png'))]:
            with self.subTest(filename=filename):
                self.assertEqual(self.post_file(data, filename).status_code, 200)
        self.assertEqual(gemini_class.return_value.summarize_image_notice.call_count, 3)
        gemini_class.return_value.summarize_notice.assert_not_called()

    def test_unsupported_file_is_rejected(self):
        response = self.post_file(b'plain text', 'notice.txt')
        self.assertEqual(response.status_code, 415)

    def test_file_signature_must_match_extension(self):
        response = self.post_file(image_bytes('png'), 'notice.pdf')
        self.assertEqual(response.status_code, 415)

    def test_missing_file_is_rejected(self):
        response = self.client.post('/api/v1/summarize', data={})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json['success'])

    def test_empty_file_is_rejected(self):
        response = self.post_file(b'', 'notice.pdf')
        self.assertEqual(response.status_code, 400)

    def test_file_over_limit_is_rejected(self):
        response = self.post_file(b'%PDF-' + b'x' * (10 * 1024 * 1024), 'large.pdf')
        self.assertEqual(response.status_code, 413)

    def test_missing_gemini_key_returns_local_summary_for_text_pdf(self):
        self.app.config['GEMINI_API_KEY'] = ''
        response = self.post_file(text_pdf_bytes(), 'exam_notice.pdf')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['summary_mode'], 'local')

    @patch('routes.summarize.extract_document_text')
    @patch('routes.summarize.GeminiService')
    def test_gemini_quota_error_is_reported_without_fake_summary(self, gemini_class, extract_text):
        extract_text.return_value = (NOTICE_TEXT, 'Direct PDF text.', [])
        gemini_class.return_value.summarize_notice.side_effect = GeminiRateLimitError('Quota exhausted')

        response = self.post_file(text_pdf_bytes(), 'seminar.pdf')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['summary_mode'], 'local')

    @patch('routes.summarize.extract_document_text')
    @patch('routes.summarize.GeminiService')
    def test_gemini_503_uses_safe_local_summary(self, gemini_class, extract_text):
        extract_text.return_value = (NOTICE_TEXT, 'Direct PDF text.', [])
        gemini_class.return_value.summarize_notice.side_effect = GeminiServiceUnavailableError('High demand')

        response = self.post_file(text_pdf_bytes(), 'seminar.pdf')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['summary_mode'], 'local')
        self.assertIn('local extractive summary', response.json['warning'])

    @patch('routes.summarize.extract_document_text')
    @patch('routes.summarize.GeminiService')
    def test_gemini_ocr_503_is_reported_as_ocr_failure(self, gemini_class, extract_text):
        extract_text.side_effect = GeminiServiceUnavailableError(
            'Gemini OCR is temporarily unavailable. Please try again shortly.',
        )

        scanned = fitz.open()
        scanned.new_page()
        scanned_bytes = scanned.tobytes()
        scanned.close()
        response = self.post_file(scanned_bytes, 'scanned.pdf')

        self.assertEqual(response.status_code, 503)
        self.assertIn('OCR', response.json['message'])

    @patch('routes.summarize.extract_document_text')
    @patch('routes.summarize.GeminiService')
    def test_gemini_ocr_timeout_is_reported_as_ocr_failure(self, gemini_class, extract_text):
        error = GeminiRequestTimeoutError('Gemini OCR timed out.')
        error.error_code = 'ocr_failure'
        extract_text.side_effect = error
        scanned = fitz.open()
        scanned.new_page()
        scanned_bytes = scanned.tobytes()
        scanned.close()
        response = self.post_file(scanned_bytes, 'scanned-timeout.pdf')
        self.assertEqual(response.status_code, 504)
        self.assertEqual(response.json['error_code'], 'ocr_failure')

    @patch('routes.summarize.extract_document_text')
    @patch('routes.summarize.GeminiService')
    def test_gemini_timeout_is_reported(self, gemini_class, extract_text):
        extract_text.return_value = (NOTICE_TEXT, 'Direct PDF text.', [])
        gemini_class.return_value.summarize_notice.side_effect = GeminiRequestTimeoutError('Timed out')

        response = self.post_file(text_pdf_bytes(), 'seminar.pdf')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['summary_mode'], 'local')

    @patch('routes.summarize.GeminiService')
    def test_text_pdf_without_gemini_does_not_construct_client(self, gemini_class):
        self.app.config['GEMINI_API_KEY'] = ''
        response = self.post_file(text_pdf_bytes(), 'exam_notice.pdf')
        self.assertEqual(response.status_code, 200)
        gemini_class.assert_not_called()

    @patch('routes.summarize.GeminiService')
    def test_text_pdf_does_not_trigger_gemini_ocr(self, gemini_class):
        gemini_class.return_value.summarize_notice.return_value = SUMMARY
        response = self.post_file(text_pdf_bytes(), 'text-only.pdf')
        self.assertEqual(response.status_code, 200)
        gemini_class.return_value.extract_text_from_image.assert_not_called()
        self.assertIn('timings_ms', response.json)

    @patch('routes.summarize.extract_document_text')
    @patch('routes.summarize.extract_pdf_direct_text')
    @patch('routes.summarize.GeminiService')
    def test_empty_extracted_text_remains_an_error(self, _gemini_class, direct_text, extract_text):
        direct_text.return_value = ('', '', [])
        extract_text.return_value = ('', 'OCR text.', [])
        response = self.post_file(text_pdf_bytes(), 'empty.pdf')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json['success'])

    @patch('routes.summarize.GeminiService')
    def test_gemini_failure_uses_local_summary(self, gemini_class):
        gemini_class.side_effect = GeminiServiceUnavailableError('Gemini is unavailable.')
        response = self.post_file(text_pdf_bytes(), 'exam_notice.pdf')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['summary_mode'], 'local')

    @patch('routes.summarize.extract_pdf_direct_text')
    @patch('routes.summarize.GeminiService')
    def test_unexpected_processing_failure_returns_safe_500(self, gemini_class, extract_text):
        extract_text.side_effect = RuntimeError('internal provider details must not be public')
        response = self.post_file(text_pdf_bytes(), 'exam_notice.pdf')
        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json['message'],
            'The document could not be processed due to a server error. Please try again later.',
        )
        self.assertNotIn('internal provider details', response.get_data(as_text=True))


class DocumentExtractionTests(unittest.TestCase):
    def make_pdf(self, with_text: bool) -> str:
        document = fitz.open()
        page = document.new_page()
        if with_text:
            page.insert_text((72, 72), 'Page one notice text.')
        temporary_file = tempfile.NamedTemporaryFile(suffix='.pdf', delete=False)
        temporary_file.write(document.tobytes())
        temporary_file.close()
        document.close()
        return temporary_file.name

    def test_text_pdf_preserves_page_text(self):
        path = self.make_pdf(with_text=True)
        try:
            text, source, warnings = extract_document_text(Path(path), 'pdf', 'application/pdf', None)
            self.assertIn('Page one notice text.', text)
            self.assertIn('directly', source)
            self.assertEqual(warnings, [])
        finally:
            os.unlink(path)

    @patch('services.document_processor._tesseract_bytes', side_effect=OcrUnavailableError('not installed'))
    def test_standalone_image_reuses_supplied_bytes_for_gemini_fallback(self, _tesseract):
        test_case = self

        class FakeGemini:
            def extract_text_from_image(self, image_data, mime_type, source):
                test_case.assertEqual(image_data, b'raw-image')
                test_case.assertEqual(mime_type, 'image/png')
                test_case.assertEqual(source, 'notice.png')
                return 'Image notice text.'

        timings = {}
        text, source, warnings = extract_document_text(
            Path('notice.png'), 'image', 'image/png', FakeGemini(),
            image_data=b'raw-image', timings=timings,
        )
        self.assertEqual(text, 'Image notice text.')
        self.assertIn('Gemini vision OCR', source)
        self.assertEqual(warnings, [])
        self.assertIn('image_preprocessing', timings)
        self.assertIn('gemini_ocr', timings)

    def test_mixed_pdf_does_not_use_direct_text_fast_path(self):
        document = fitz.open()
        page = document.new_page()
        page.insert_text((72, 72), 'Embedded page text.')
        document.new_page()
        temporary_file = tempfile.NamedTemporaryFile(suffix='.pdf', delete=False)
        temporary_file.write(document.tobytes())
        temporary_file.close()
        document.close()
        try:
            text, source, warnings = extract_pdf_direct_text(Path(temporary_file.name))
            self.assertEqual((text, source, warnings), ('', '', []))
        finally:
            os.unlink(temporary_file.name)

    @patch('services.document_processor._tesseract_bytes', side_effect=OcrUnavailableError('not installed'))
    def test_scanned_pdf_uses_vision_ocr_when_tesseract_unavailable(self, _tesseract):
        class FakeGemini:
            def extract_text_from_image(self, *_args):
                return 'OCR transcribed notice text.'

        path = self.make_pdf(with_text=False)
        try:
            text, source, warnings = extract_document_text(Path(path), 'pdf', 'application/pdf', FakeGemini())
            self.assertIn('OCR transcribed notice text.', text)
            self.assertIn('vision OCR', source)
            self.assertTrue(warnings)
        finally:
            os.unlink(path)

    @patch('services.document_processor._ensure_tesseract_available', side_effect=OcrUnavailableError('Tesseract is unavailable'))
    def test_mixed_pdf_ocr_falls_back_only_for_image_pages(self, _tesseract):
        class FakeGemini:
            def extract_text_from_image(self, *_args):
                return 'Scanned page text.'

        document = fitz.open()
        page = document.new_page()
        page.insert_text((72, 72), 'Embedded page text.')
        document.new_page()
        temporary_file = tempfile.NamedTemporaryFile(suffix='.pdf', delete=False)
        temporary_file.write(document.tobytes())
        temporary_file.close()
        document.close()
        try:
            text, source, warnings = extract_document_text(Path(temporary_file.name), 'pdf', 'application/pdf', FakeGemini())
            self.assertIn('[Page 1]\nEmbedded page text.', text)
            self.assertIn('[Page 2]\nScanned page text.', text)
            self.assertIn('mixed 2-page PDF', source)
            self.assertTrue(warnings)
        finally:
            os.unlink(temporary_file.name)

    @patch('services.document_processor._ensure_tesseract_available', side_effect=OcrUnavailableError('not installed'))
    def test_mixed_pdf_reuses_supplied_embedded_text(self, _tesseract):
        calls = []

        class FakeGemini:
            def extract_text_from_image(self, _image, _mime, source):
                calls.append(source)
                return 'Scanned page text.'

        path = self.make_pdf(with_text=False)
        try:
            text, source, _warnings = extract_document_text(
                Path(path), 'pdf', 'application/pdf', FakeGemini(),
                pdf_page_texts=['Embedded page text.'],
            )
            self.assertIn('[Page 1]\nEmbedded page text.', text)
            self.assertEqual(calls, [])
            self.assertIn('directly', source)
        finally:
            os.unlink(path)

    @patch('services.document_processor._ensure_tesseract_available', side_effect=OcrUnavailableError('not installed'))
    def test_gemini_ocr_is_bounded_and_page_order_is_preserved(self, _tesseract):
        active = 0
        maximum = 0

        class FakeGemini:
            def extract_text_from_image(self, _image, _mime, source):
                nonlocal active, maximum
                active += 1
                maximum = max(maximum, active)
                time.sleep(0.03)
                active -= 1
                return f'OCR {source}'

        document = fitz.open()
        for _ in range(4):
            document.new_page()
        temporary_file = tempfile.NamedTemporaryFile(suffix='.pdf', delete=False)
        temporary_file.write(document.tobytes())
        temporary_file.close()
        document.close()
        try:
            text, _source, _warnings = extract_document_text(
                Path(temporary_file.name), 'pdf', 'application/pdf', FakeGemini(),
            )
            self.assertEqual(maximum, 2)
            self.assertEqual(
                [line for line in text.splitlines() if line.startswith('[Page ')],
                ['[Page 1]', '[Page 2]', '[Page 3]', '[Page 4]'],
            )
            self.assertIn('page 1', text)
            self.assertIn('page 4', text)
        finally:
            os.unlink(temporary_file.name)

    @patch('services.document_processor._ensure_tesseract_available', return_value={'version': 'tesseract 5', 'languages': ['eng']})
    @patch('services.document_processor._tesseract_bytes', side_effect=['First scanned page', 'Second scanned page'])
    def test_multipage_scanned_pdf_uses_local_tesseract(self, _tesseract, _diagnostic):
        document = fitz.open()
        document.new_page()
        document.new_page()
        temporary_file = tempfile.NamedTemporaryFile(suffix='.pdf', delete=False)
        temporary_file.write(document.tobytes())
        temporary_file.close()
        document.close()
        try:
            text, source, warnings = extract_document_text(Path(temporary_file.name), 'pdf', 'application/pdf', None)
            self.assertIn('[Page 1]\nFirst scanned page', text)
            self.assertIn('[Page 2]\nSecond scanned page', text)
            self.assertIn('local Tesseract OCR', source)
            self.assertTrue(warnings)
        finally:
            os.unlink(temporary_file.name)

    @patch('services.document_processor._tesseract_bytes', side_effect=OcrUnavailableError('not installed'))
    def test_scanned_pdf_without_ocr_provider_returns_clear_failure(self, _tesseract):
        path = self.make_pdf(with_text=False)
        try:
            with self.assertRaises(DocumentExtractionError) as raised:
                extract_document_text(Path(path), 'pdf', 'application/pdf', None)
            self.assertEqual(raised.exception.error_code, 'ocr_failure')
            self.assertIn('Tesseract', str(raised.exception))
        finally:
            os.unlink(path)

    def test_scanned_pdf_page_count_is_bounded(self):
        document = fitz.open()
        for _ in range(41):
            document.new_page()
        temporary_file = tempfile.NamedTemporaryFile(suffix='.pdf', delete=False)
        temporary_file.write(document.tobytes())
        temporary_file.close()
        document.close()
        try:
            with self.assertRaises(DocumentExtractionError) as raised:
                extract_document_text(Path(temporary_file.name), 'pdf', 'application/pdf', None)
            self.assertEqual(raised.exception.error_code, 'ocr_failure')
            self.assertIn('40 pages', str(raised.exception))
        finally:
            os.unlink(temporary_file.name)

    @patch('services.document_processor.subprocess.run', side_effect=FileNotFoundError())
    def test_tesseract_diagnostic_reports_missing_binary_without_paths(self, _run):
        diagnostic = get_tesseract_diagnostic()
        self.assertFalse(diagnostic['available'])
        self.assertEqual(diagnostic['languages'], [])
        self.assertNotIn('TESSERACT_CMD', str(diagnostic))
        self.assertNotIn('backend', str(diagnostic))

    @patch('services.document_processor.subprocess.run')
    def test_tesseract_diagnostic_reports_missing_english_data(self, run):
        version = type('Completed', (), {'stdout': 'tesseract 5.3.0\n'})()
        languages = type('Completed', (), {'stdout': 'List of available languages in "/tmp":\nosd\n'})()
        run.side_effect = [version, languages]
        diagnostic = get_tesseract_diagnostic()
        self.assertFalse(diagnostic['available'])
        self.assertEqual(diagnostic['languages'], [])


class GeminiServiceTests(unittest.TestCase):
    def _summary_response(self):
        return type('Response', (), {'text': '{"notice_title":"Notice","short_summary":"Summary"}'})()

    def _model(self, name):
        return type('Model', (), {'name': f'models/{name}', 'supported_actions': ['generateContent']})()

    @patch('services.gemini_service.time.sleep')
    @patch('services.gemini_service.genai.Client')
    def test_primary_model_success(self, client_class, _sleep):
        service = GeminiService('test-key', 'primary')
        service.client.models.generate_content.return_value = self._summary_response()
        result = service.summarize_notice('notice text', 'direct extraction', [])
        self.assertEqual(result['notice_title'], 'Notice')
        self.assertEqual(service.client.models.generate_content.call_count, 1)

    @patch('services.gemini_service.genai.Client')
    def test_image_summary_extracts_text_and_structure_in_one_request(self, client_class):
        service = GeminiService('test-key', 'primary')
        service.client.models.generate_content.return_value = type(
            'Response', (), {'text': '{"extracted_text":"[Page 1]\\nRegister by 20 December 2026."}'},
        )()
        extracted_text, summary = service.summarize_image_notice(b'image', 'image/png', 'notice.png')
        self.assertIn('[Page 1]', extracted_text)
        self.assertEqual(summary['source_information'], 'Text extracted and summarised directly from the uploaded image.')
        self.assertEqual(service.client.models.generate_content.call_count, 1)

    @patch('services.gemini_service.time.sleep')
    @patch('services.gemini_service.genai.Client')
    def test_primary_503_retries_then_succeeds(self, client_class, sleep):
        class ProviderError(Exception):
            code = 503
        service = GeminiService('test-key', 'primary')
        service.client.models.generate_content.side_effect = [ProviderError(), self._summary_response()]
        service.summarize_notice('notice text', 'direct extraction', [])
        self.assertEqual(service.client.models.generate_content.call_count, 2)
        self.assertEqual(sleep.call_count, 1)

    @patch('services.gemini_service.time.sleep')
    @patch('services.gemini_service.genai.Client')
    def test_primary_failure_uses_verified_fallback(self, client_class, _sleep):
        class ProviderError(Exception):
            code = 503
        service = GeminiService('test-key', 'primary', 'fallback')
        service.client.models.list.return_value = [self._model('fallback')]
        service.client.models.generate_content.side_effect = [ProviderError(), ProviderError(), ProviderError(), self._summary_response()]
        service.summarize_notice('notice text', 'direct extraction', [])
        calls = service.client.models.generate_content.call_args_list
        self.assertEqual(calls[-1].kwargs['model'], 'fallback')
        self.assertEqual(len(calls), 4)

    @patch('services.gemini_service.time.sleep')
    @patch('services.gemini_service.genai.Client')
    def test_both_models_failing_is_bounded(self, client_class, _sleep):
        class ProviderError(Exception):
            code = 503
        service = GeminiService('test-key', 'primary', 'fallback')
        service.client.models.list.return_value = [self._model('fallback')]
        service.client.models.generate_content.side_effect = ProviderError()
        with self.assertRaises(GeminiServiceUnavailableError):
            service.summarize_notice('notice text', 'direct extraction', [])
        self.assertEqual(service.client.models.generate_content.call_count, 4)

    @patch('services.gemini_service.genai.Client')
    def test_rate_limit_is_distinct_and_not_infinite(self, client_class):
        class ProviderError(Exception):
            code = 429
        service = GeminiService('test-key', 'primary')
        service.client.models.generate_content.side_effect = ProviderError()
        with self.assertRaises(GeminiRateLimitError):
            service.summarize_notice('notice text', 'direct extraction', [])
        self.assertEqual(service.client.models.generate_content.call_count, 2)

    @patch('services.gemini_service.genai.Client')
    def test_authentication_and_unsupported_model_are_not_retried(self, client_class):
        class AuthError(Exception):
            code = 401
        class ModelError(Exception):
            code = 404
        service = GeminiService('test-key', 'primary')
        service.client.models.generate_content.side_effect = AuthError()
        with self.assertRaises(GeminiAuthenticationError):
            service.summarize_notice('notice text', 'direct extraction', [])
        self.assertEqual(service.client.models.generate_content.call_count, 1)
        service.client.models.generate_content.reset_mock(side_effect=True)
        service.client.models.generate_content.side_effect = ModelError()
        with self.assertRaises(GeminiModelNotFoundError):
            service.summarize_notice('notice text', 'direct extraction', [])
        self.assertEqual(service.client.models.generate_content.call_count, 1)

    @patch('services.gemini_service.genai.Client')
    def test_ocr_failure_is_separate_from_summarization_failure(self, client_class):
        class ProviderError(Exception):
            code = 503
        service = GeminiService('test-key', 'primary')
        service.client.models.generate_content.side_effect = ProviderError()
        with self.assertRaises(GeminiServiceUnavailableError) as raised:
            service.extract_text_from_image(b'image', 'image/png', 'notice.png')
        self.assertEqual(raised.exception.error_code, 'ocr_failure')

    @patch('services.gemini_service.time.sleep')
    @patch('services.gemini_service.genai.Client')
    def test_ocr_does_not_retry_before_using_fallback(self, client_class, sleep):
        class ProviderError(Exception):
            code = 503
        service = GeminiService('test-key', 'primary', 'fallback')
        service.client.models.generate_content.side_effect = [ProviderError(), self._summary_response()]
        service.extract_text_from_image(b'image', 'image/png', 'notice.png')
        self.assertEqual(service.client.models.generate_content.call_count, 2)
        sleep.assert_not_called()
    @patch('services.gemini_service.genai.Client')
    def test_gemini_failures_are_logged_without_api_key(self, client_class):
        service = GeminiService('test-secret-key', 'test-model')
        self.assertEqual(client_class.call_args.kwargs['http_options'].timeout, 20_000)
        retry_options = client_class.call_args.kwargs['http_options'].retry_options
        self.assertEqual(retry_options.attempts, 1)
        self.assertEqual(service.total_budget_ms, 30_000)
        service.client.models.generate_content.side_effect = RuntimeError('Connection failed for test-secret-key')

        with self.assertLogs('services.gemini_service', level='ERROR') as logs:
            with self.assertRaises(GeminiServiceUnavailableError):
                service.extract_text_from_image(b'image', 'image/png', 'notice.png')

        output = '\n'.join(logs.output)
        self.assertIn('exception_type=RuntimeError', output)
        self.assertIn('[REDACTED]', output)
        self.assertNotIn('test-secret-key', output)

    @patch('services.gemini_service.genai.Client')
    def test_gemini_timeout_has_bounded_safe_error(self, _client_class):
        service = GeminiService('test-key', 'test-model')
        service.client.models.generate_content.side_effect = httpx.ReadTimeout('request timed out')

        with self.assertRaises(GeminiRequestTimeoutError) as raised:
            service.summarize_notice('notice text', 'direct extraction', [])

        self.assertEqual(raised.exception.status_code, 504)
        self.assertEqual(str(raised.exception), 'Gemini summarisation timed out. Please try again.')

    @patch('services.gemini_service.genai.Client')
    def test_primary_timeout_uses_verified_fallback(self, client_class):
        class ProviderTimeout(httpx.ReadTimeout):
            pass

        service = GeminiService('test-key', 'primary', 'fallback', total_budget_ms=60_000)
        service.client.models.list.return_value = [self._model('fallback')]
        service.client.models.generate_content.side_effect = [
            ProviderTimeout('primary timed out'), self._summary_response(),
        ]
        result = service.summarize_notice('notice text', 'direct extraction', [])
        self.assertEqual(result['notice_title'], 'Notice')
        self.assertEqual(service.client.models.generate_content.call_args_list[-1].kwargs['model'], 'fallback')

    def test_provider_errors_map_to_distinct_safe_statuses(self):
        class ProviderError(Exception):
            def __init__(self, code):
                self.code = code

        self.assertIsInstance(
            GeminiService._request_error(ProviderError(429), 'summarisation'), GeminiRateLimitError,
        )
        self.assertIsInstance(
            GeminiService._request_error(ProviderError(401), 'summarisation'), GeminiAuthenticationError,
        )
        self.assertIsInstance(
            GeminiService._request_error(ProviderError(404), 'summarisation'), GeminiModelNotFoundError,
        )
        self.assertIsInstance(
            GeminiService._request_error(ProviderError(400), 'summarisation'), GeminiBadRequestError,
        )
        self.assertEqual(GeminiService._request_error(ProviderError(500), 'summarisation').status_code, 503)
        self.assertIn('OCR', str(GeminiService._request_error(ProviderError(503), 'OCR')))

    def test_invalid_api_key_message_on_400_maps_to_authentication_error(self):
        class ProviderError(Exception):
            code = 400
            message = 'API key not valid. Please pass a valid API key.'

        self.assertIsInstance(
            GeminiService._request_error(ProviderError(), 'summarisation'), GeminiAuthenticationError,
        )


class LocalSummarizerTests(unittest.TestCase):
    def test_local_fallback_extracts_summary_and_notice_details(self):
        summary = summarize_locally(NOTICE_TEXT, 'Direct PDF text.', [])

        self.assertIn('seminar', summary['short_summary'].lower())
        self.assertLess(len(summary['detailed_summary']), len(NOTICE_TEXT))
        self.assertEqual(summary['notice_title'], 'COLLEGE NOTICE: Annual Science Seminar')
        self.assertIn('15 December 2026', summary['important_dates'])
        self.assertIn('20 December 2026', summary['event_dates'])
        self.assertIn('final-year B.Sc. students', summary['target_audience'])
        self.assertIn('Main Auditorium', summary['venue'])
        self.assertIn('college ID card copy', summary['required_documents'][0])
        self.assertIn('science@example.edu', summary['contact_information'])

    def test_local_fallback_uses_not_mentioned_without_inventing_fields(self):
        summary = summarize_locally('NOTICE\nThe library will remain open on weekdays.', 'Direct PDF text.', [])

        self.assertEqual(summary['event_dates'], [NOT_MENTIONED])
        self.assertEqual(summary['venue'], NOT_MENTIONED)
        self.assertEqual(summary['contact_information'], NOT_MENTIONED)

if __name__ == '__main__':
    unittest.main()
