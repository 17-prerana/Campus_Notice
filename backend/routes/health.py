"""Health-check routes."""

from flask import Blueprint, jsonify

from services.document_processor import get_tesseract_diagnostic


health_bp = Blueprint('health', __name__)


@health_bp.get('/api/health')
def health_check():
    """Report that the API is available without revealing configuration."""
    return jsonify({
        'success': True,
        'message': 'College Notice Assistant API is running',
        'status': 'healthy',
    }), 200


@health_bp.get('/api/health/ocr')
def ocr_health_check():
    """Report OCR capability without returning paths, environment, or secrets."""
    diagnostic = get_tesseract_diagnostic()
    return jsonify({'success': diagnostic['available'], 'status': 'healthy' if diagnostic['available'] else 'degraded', **diagnostic}), 200
