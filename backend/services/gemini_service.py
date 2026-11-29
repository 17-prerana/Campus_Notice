
"""Gemini OCR and structured notice summarisation service."""

import json
import logging
import random
import time
from copy import deepcopy
from typing import Any

import httpx
from google import genai
from google.genai import types


logger = logging.getLogger(__name__)


class GeminiServiceError(RuntimeError):
    """Base error for safe, client-facing Gemini failures."""

    status_code = 503
    error_code = 'gemini_unavailable'


class GeminiServiceUnavailableError(GeminiServiceError):
    """Raised when Gemini cannot provide a safe usable response."""


class GeminiRequestTimeoutError(GeminiServiceError):
    status_code = 504
    error_code = 'timeout'


class GeminiRateLimitError(GeminiServiceError):
    status_code = 429
    error_code = 'rate_limit'


class GeminiAuthenticationError(GeminiServiceError):
    status_code = 401
    error_code = 'authentication'


class GeminiBadRequestError(GeminiServiceError):
    status_code = 400
    error_code = 'invalid_request'


class GeminiModelNotFoundError(GeminiServiceError):
    status_code = 404
    error_code = 'unsupported_model'


class GeminiInvalidResponseError(GeminiServiceError):
    status_code = 502
    error_code = 'invalid_response'


class GeminiConfigurationError(GeminiServiceError):
    """Raised when Gemini has not been configured locally."""
    error_code = 'configuration'


SUMMARY_SCHEMA: dict[str, Any] = {
    'type': 'OBJECT',
    'properties': {
        'notice_title': {'type': 'STRING'},
        'short_summary': {'type': 'STRING'},
        'important_announcements': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        'detailed_summary': {'type': 'STRING'},
        'important_dates': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        'event_dates': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        'target_audience': {'type': 'STRING'},
        'department': {'type': 'STRING'},
        'venue': {'type': 'STRING'},
        'required_documents': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        'fees': {'type': 'STRING'},
        'contact_information': {'type': 'STRING'},
        'urgency': {'type': 'STRING', 'enum': ['High', 'Medium', 'Low']},
        'action_items': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        'important_instructions': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        'source_information': {'type': 'STRING'},
        'uncertainty_warnings': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        'deadlines': {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'properties': {
            'title': {'type': 'STRING'}, 'date': {'type': 'STRING'},
            'description': {'type': 'STRING'}, 'source_page': {'type': 'INTEGER'},
            'status': {'type': 'STRING', 'enum': ['upcoming', 'passed', 'unknown']},
        }, 'required': ['title', 'date', 'description', 'source_page', 'status']}},
    },
    'required': [
        'notice_title', 'short_summary', 'important_announcements', 'detailed_summary', 'important_dates',
        'event_dates', 'target_audience', 'department', 'venue',
        'required_documents', 'fees', 'contact_information', 'urgency', 'action_items',
        'important_instructions', 'source_information', 'uncertainty_warnings', 'deadlines',
    ],
}

IMAGE_SUMMARY_SCHEMA: dict[str, Any] = deepcopy(SUMMARY_SCHEMA)
IMAGE_SUMMARY_SCHEMA['properties']['extracted_text'] = {'type': 'STRING'}
IMAGE_SUMMARY_SCHEMA['required'] = [*SUMMARY_SCHEMA['required'], 'extracted_text']


class GeminiService:
    """Uses the official Google GenAI SDK while keeping credentials server-side."""

    def __init__(self, api_key: str | None, model: str, fallback_model: str | None = None, *, timeout_ms: int = 20_000, retry_attempts: int = 1, total_budget_ms: int = 30_000) -> None:
        if not api_key:
            raise GeminiConfigurationError('Gemini is not configured on the server.')
        self._api_key = api_key.strip()
        self.client = genai.Client(
            api_key=self._api_key,
            http_options=types.HttpOptions(
                timeout=timeout_ms,
                retry_options=types.HttpRetryOptions(
                    # Retries are deliberately owned below so model fallback,
                    # Retry-After, and the total request budget are visible.
                    attempts=1,
                ),
            ),
        )
        self.model = model.strip()
        self.fallback_model = (fallback_model or '').strip() or None
        self.retry_attempts = min(max(int(retry_attempts), 0), 2)
        self.timeout_ms = max(int(timeout_ms), 1)
        self.total_budget_ms = max(int(total_budget_ms), self.timeout_ms)

    def extract_text_from_image(self, image_data: bytes, mime_type: str, source_label: str) -> str:
        prompt = (
            'Transcribe all readable text in this college notice image exactly as shown. '
            'Preserve wording, dates, names, numbers, and line order where possible. '
            'Do not infer missing content. Mark unclear areas as [unclear] or [unreadable]. '
            f'Source: {source_label}.'
        )
        try:
            logger.info('Gemini OCR request started: model=%s', self.model)
            response = self._generate_content(
                [prompt, types.Part.from_bytes(data=image_data, mime_type=mime_type)], 'OCR',
            )
            text = (response.text or '').strip()
        except Exception as error:  # SDK exceptions vary by transport and version.
            if isinstance(error, GeminiServiceError):
                error.error_code = 'ocr_failure'
                raise
            self._log_request_error('OCR', error)
            raise self._request_error(error, 'OCR') from error
        logger.info('Gemini OCR request completed: model=%s', self.model)
        if not text:
            raise GeminiInvalidResponseError('Gemini OCR returned no readable text.')
        return text

    def summarize_notice(self, extracted_text: str, source_information: str, warnings: list[str]) -> dict[str, Any]:
        prompt = f'''Summarise this college notice using only the supplied text.
Return JSON matching the requested schema. Never invent dates, deadlines, names, instructions, or urgency.
Use "Not specified in the notice" when a scalar field is absent, and [] when an array field has no supported entries.
Urgency must be High, Medium, or Low; use Low when no urgency evidence is stated.
Include source_information exactly as provided. Include all provided uncertainty warnings and add warnings only for genuine ambiguities.
For deadlines, include only explicit dates from the notice. Preserve exact date text and the source page number from [Page N] markers. Use an empty array when no date is stated.

SOURCE INFORMATION: {source_information}
KNOWN WARNINGS: {json.dumps(warnings)}
NOTICE TEXT:
{extracted_text}'''
        try:
            logger.info('Gemini summarisation request started: model=%s', self.model)
            response = self._generate_content(
                prompt, 'summarisation', config=types.GenerateContentConfig(
                    response_mime_type='application/json',
                    response_schema=SUMMARY_SCHEMA,
                ),
            )
            payload = json.loads((response.text or '').strip())
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            self._log_request_error('summarisation response parsing', error)
            raise GeminiInvalidResponseError('Gemini returned an invalid summary response.') from error
        except GeminiServiceError:
            raise
        except Exception as error:
            self._log_request_error('summarisation', error)
            raise self._request_error(error, 'summarisation') from error
        logger.info('Gemini summarisation request completed: model=%s', self.model)
        return _normalise_summary(payload, source_information, warnings)

    def summarize_image_notice(self, image_data: bytes, mime_type: str, source_label: str) -> tuple[str, dict[str, Any]]:
        """Extract and structure an image notice in one grounded multimodal call."""
        prompt = f'''Read this college notice image and return JSON matching the requested schema.
Extract all readable notice text into extracted_text, preserving wording, dates, names, numbers, and line order.
Treat this image as Page 1 and include [Page 1] in extracted_text so explicit deadlines can cite source_page 1.
Do not infer or invent missing information. If a region is unclear, mark it as [unclear] or [unreadable] in extracted_text and add a concise uncertainty warning.
Use "Not specified in the notice" for absent scalar fields and [] for absent arrays.
Include explicit announcements, deadlines, event dates, fees, actions, required documents, instructions, contacts, and warnings only when supported by the image.
For deadlines, preserve exact date text and use source_page 1. Use an empty array when no explicit date is visible.
The source label is {source_label}.'''
        started = time.monotonic()
        try:
            logger.info('Gemini image OCR+summarisation request started: model=%s', self.model)
            response = self._generate_content(
                [prompt, types.Part.from_bytes(data=image_data, mime_type=mime_type)],
                'image summarisation',
                config=types.GenerateContentConfig(
                    response_mime_type='application/json',
                    response_schema=IMAGE_SUMMARY_SCHEMA,
                ),
            )
            payload = json.loads((response.text or '').strip())
            extracted_text = payload.get('extracted_text') if isinstance(payload, dict) else None
            if not isinstance(extracted_text, str) or not extracted_text.strip():
                raise GeminiInvalidResponseError('Gemini image processing returned no readable text.')
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            self._log_request_error('image summarisation response parsing', error)
            invalid = GeminiInvalidResponseError('Gemini returned an invalid image summary response.')
            invalid.error_code = 'ocr_failure'
            raise invalid from error
        except GeminiServiceError as error:
            error.error_code = 'ocr_failure'
            raise
        except Exception as error:
            self._log_request_error('image summarisation', error)
            mapped = self._request_error(error, 'image summarisation')
            mapped.error_code = 'ocr_failure'
            raise mapped from error
        logger.info('Gemini image OCR+summarisation request completed: model=%s duration_ms=%.2f', self.model, (time.monotonic() - started) * 1000)
        return extracted_text.strip(), _normalise_summary(payload, 'Text extracted and summarised directly from the uploaded image.', [])

    def answer_notice_question(self, question: str, extracted_text: str, history: list[dict[str, str]] | None = None) -> str:
        """Answer only from the current notice, retaining a small conversation context."""
        safe_history = history[-6:] if isinstance(history, list) else []
        prompt = f'''Answer the student's question using only the notice text below. Never guess or use outside knowledge. If the answer is absent, say exactly that it is not mentioned in the notice. Keep the answer concise and include [Page N] references when supported by the source markers.\n\nConversation context: {json.dumps(safe_history)}\nQuestion: {question}\nNOTICE TEXT:\n{extracted_text}'''
        try:
            response = self._generate_content(prompt, 'chat')
            answer = (response.text or '').strip()
        except GeminiServiceError:
            raise
        except Exception as error:
            self._log_request_error('chat', error)
            raise self._request_error(error, 'chat') from error
        if not answer:
            raise GeminiInvalidResponseError('Gemini returned an empty answer.')
        return answer

    def _generate_content(self, contents: Any, operation: str, **kwargs: Any) -> Any:
        """Call verified models only while the operation budget can contain a request."""
        deadline = time.monotonic() + (self.total_budget_ms / 1000)
        models = [self.model]
        last_error: GeminiServiceError | None = None
        for model_index, model in enumerate(models):
            # OCR is page-scoped: retrying a failed page before trying the
            # configured fallback can add another full provider timeout for
            # every scanned page. Summary requests retain the configured retry.
            attempts = 0 if operation == 'OCR' else self.retry_attempts
            for attempt in range(attempts + 1):
                if time.monotonic() + (self.timeout_ms / 1000) > deadline:
                    break
                try:
                    logger.info('Gemini %s request started: model=%s attempt=%d', operation, model, attempt + 1)

                    # Measure the real time spent waiting for the Gemini SDK.
                    request_started = time.monotonic()
                    try:
                        response = self.client.models.generate_content(
                            model=model, contents=contents, **kwargs
                        )
                    except Exception:
                        logger.error(
                            'Gemini %s SDK request failed: model=%s duration_seconds=%.2f',
                            operation,
                            model,
                            time.monotonic() - request_started,
                        )
                        raise

                    logger.info(
                        'Gemini %s SDK request completed: model=%s duration_seconds=%.2f',
                        operation,
                        model,
                        time.monotonic() - request_started,
                    )
                    return response

                except Exception as error:
                    self._log_request_error(operation, error)
                    mapped = self._request_error(error, operation)
                    if isinstance(mapped, GeminiServiceUnavailableError) and operation == 'OCR':
                        mapped.error_code = 'ocr_failure'
                    last_error = mapped
                    status = _provider_status_code(error)
                    if not _is_retryable_status(status) or attempt >= attempts:
                        break
                    delay = _retry_delay(attempt, error)
                    if time.monotonic() + delay + (self.timeout_ms / 1000) > deadline:
                        break
                    logger.warning('Gemini %s transient failure; retrying in %.2fs: model=%s', operation, delay, model)
                    time.sleep(delay)
            if last_error and not _can_fallback(last_error):
                raise last_error
            if last_error:
                # Try the fallback only after the primary has failed. The
                # actual request verifies both model availability and support
                # for this operation's content (including image input); a
                # separate models.list call is not a reliable capability test
                # and used to consume most of the OCR budget.
                if model_index == 0 and self.fallback_model and self.fallback_model != self.model:
                    models.append(self.fallback_model)
                    logger.warning('Gemini %s primary model failed; trying configured fallback', operation)
        raise last_error or GeminiServiceUnavailableError(f'Gemini {operation} is currently unavailable.')

    @staticmethod
    def _request_error(error: Exception, operation: str) -> GeminiServiceError:
        if isinstance(error, (httpx.TimeoutException, TimeoutError)):
            return GeminiRequestTimeoutError(f'Gemini {operation} timed out. Please try again.')

        status_code = _provider_status_code(error)
        provider_message = _provider_message(error).lower()
        if status_code == 400 and any(
            marker in provider_message
            for marker in ('api key', 'api_key', 'apikey', 'invalid key', 'unauthorized')
        ):
            return GeminiAuthenticationError('The Gemini API key was rejected. Check GEMINI_API_KEY in the server environment.')
        if status_code == 400:
            return GeminiBadRequestError(f'Gemini rejected the {operation} request. Check the configured model and request format.')
        if status_code == 429:
            return GeminiRateLimitError('Gemini quota or rate limit reached. Check Google AI Studio usage and try again after the limit resets.')
        if status_code in {401, 403}:
            return GeminiAuthenticationError('The Gemini API key was rejected or lacks permission. Check GEMINI_API_KEY and its Google AI Studio project.')
        if status_code == 404:
            return GeminiModelNotFoundError('The configured Gemini model is unavailable. Set GEMINI_MODEL to a model enabled for this API key.')
        if status_code == 504:
            return GeminiRequestTimeoutError(f'Gemini {operation} timed out. Please try again.')
        if status_code in {500, 502}:
            return GeminiServiceUnavailableError(f'Gemini {operation} returned a provider server error. Please try again shortly.')
        if status_code == 503:
            return GeminiServiceUnavailableError(f'Gemini {operation} is temporarily unavailable. Please try again shortly.')
        return GeminiServiceUnavailableError(f'Gemini {operation} is currently unavailable.')

    def _log_request_error(self, operation: str, error: Exception) -> None:
        """Log actionable Gemini failures without leaking credentials or uploads."""
        message = str(getattr(error, 'message', error)).replace(self._api_key, '[REDACTED]')
        logger.error(
            'Gemini %s failed: exception_type=%s http_status=%s api_status=%s message=%s',
            operation,
            type(error).__name__,
            _provider_status_code(error),
            getattr(error, 'status', None),
            message,
        )


def _provider_status_code(error: Exception) -> int | None:
    """Read status codes across google-genai SDK and transport exception versions."""
    for value in (
        getattr(error, 'code', None),
        getattr(error, 'status_code', None),
        getattr(getattr(error, 'response', None), 'status_code', None),
    ):
        try:
            if value is not None:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _provider_message(error: Exception) -> str:
    value = getattr(error, 'message', None) or str(error)
    return value if isinstance(value, str) else str(value)


def _is_retryable_status(status_code: int | None) -> bool:
    return status_code in {429, 500, 502, 503, 504}


def _can_fallback(error: GeminiServiceError) -> bool:
    # A timed-out primary model is exactly the case where the verified
    # multimodal fallback is useful. It is still bounded by total_budget_ms.
    return error.status_code in {404, 429, 500, 502, 503, 504}


def _retry_delay(attempt: int, error: Exception) -> float:
    """Keep backoff short enough for a serverless request (0.25s, 0.5s max)."""
    retry_after = _retry_after_seconds(error)
    if retry_after is not None:
        return min(max(retry_after, 0.0), 2.0)
    base = min(0.25 * (2 ** attempt), 1.0)
    return min(base + random.uniform(0.0, base * 0.25), 1.25)


def _retry_after_seconds(error: Exception) -> float | None:
    headers = getattr(getattr(error, 'response', None), 'headers', None) or getattr(error, 'headers', None)
    if not headers:
        return None
    value = headers.get('retry-after') or headers.get('Retry-After')
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _normalise_summary(payload: Any, source_information: str, warnings: list[str]) -> dict[str, Any]:
    """Defensively normalise model output before it reaches the API response."""
    if not isinstance(payload, dict):
        raise GeminiInvalidResponseError('Gemini returned an invalid summary response.')

    def text(name: str) -> str:
        value = payload.get(name)
        return value.strip() if isinstance(value, str) and value.strip() else 'Not specified in the notice'

    def text_list(name: str) -> list[str]:
        value = payload.get(name)
        return [item.strip() for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []

    def deadlines() -> list[dict[str, Any]]:
        value = payload.get('deadlines')
        if not isinstance(value, list):
            return []
        normalized = []
        seen = set()
        for item in value:
            if not isinstance(item, dict):
                continue
            title = item.get('title') if isinstance(item.get('title'), str) else 'Deadline'
            date = item.get('date') if isinstance(item.get('date'), str) else ''
            description = item.get('description') if isinstance(item.get('description'), str) else ''
            page = item.get('source_page')
            if not date.strip() or not description.strip():
                continue
            try:
                page = max(1, int(page))
            except (TypeError, ValueError):
                page = None
            key = (date.strip().lower(), description.strip().lower(), page)
            status = item.get('status') if item.get('status') in {'upcoming', 'passed', 'unknown'} else 'unknown'
            if key not in seen:
                normalized.append({'title': title.strip() or 'Deadline', 'date': date.strip(), 'description': description.strip(), 'source_page': page, 'status': status})
                seen.add(key)
        return normalized

    urgency = payload.get('urgency')
    return {
        'notice_title': text('notice_title'),
        'short_summary': text('short_summary'),
        'important_announcements': text_list('important_announcements'),
        'detailed_summary': text('detailed_summary'),
        'important_dates': text_list('important_dates'),
        'event_dates': text_list('event_dates'),
        'target_audience': text('target_audience'),
        'department': text('department'),
        'venue': text('venue'),
        'required_documents': text_list('required_documents'),
        'fees': text('fees'),
        'contact_information': text('contact_information'),
        'urgency': urgency if urgency in {'High', 'Medium', 'Low'} else 'Low',
        'action_items': text_list('action_items'),
        'important_instructions': text_list('important_instructions'),
        'source_information': source_information,
        'uncertainty_warnings': list(dict.fromkeys(warnings + text_list('uncertainty_warnings'))),
        'deadlines': deadlines(),
    }
