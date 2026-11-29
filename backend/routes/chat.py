"""Document-grounded chat route."""
from flask import Blueprint, current_app, jsonify, request

from services.gemini_service import GeminiService, GeminiServiceError, GeminiServiceUnavailableError

chat_bp = Blueprint('chat', __name__)

@chat_bp.post('/api/v1/chat')
def chat_with_notice():
    payload = request.get_json(silent=True) or {}
    question = payload.get('question', '')
    document_text = payload.get('document_text', '')
    history = payload.get('history', [])
    if not isinstance(question, str) or not question.strip():
        return _error('Ask a question about the uploaded notice.', 400, 'empty_message')
    if not isinstance(document_text, str) or not document_text.strip():
        return _error('Upload and process a notice before starting a chat.', 400, 'missing_document_context')
    if len(document_text) > 500_000:
        return _error('This notice is too large to use for chat.', 413, 'context_too_large')
    if not current_app.config.get('GEMINI_API_KEY'):
        return _error('Chat is unavailable because Gemini is not configured on the server.', 503, 'gemini_unavailable')
    options = {'timeout_ms': current_app.config['GEMINI_REQUEST_TIMEOUT_MS'], 'retry_attempts': current_app.config['GEMINI_RETRY_ATTEMPTS'], 'total_budget_ms': current_app.config['GEMINI_TOTAL_BUDGET_MS']}
    fallback = current_app.config.get('GEMINI_FALLBACK_MODEL')
    if fallback:
        options['fallback_model'] = fallback
    try:
        answer = GeminiService(current_app.config['GEMINI_API_KEY'], current_app.config['GEMINI_MODEL'], **options).answer_notice_question(question.strip(), document_text, history)
        return jsonify({'success': True, 'answer': answer}), 200
    except GeminiServiceError as error:
        return _error(str(error), error.status_code, error.error_code)

def _error(message, status_code, code):
    return jsonify({'success': False, 'message': message, 'error_code': code, 'status': 'error'}), status_code
