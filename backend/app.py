"""Flask application entry point for the College Notice Assistant API."""

import logging
import os

from flask import Flask, jsonify
from flask_cors import CORS
from werkzeug.exceptions import HTTPException

from config import Config
from routes.health import health_bp
from routes.summarize import summarize_bp
from routes.chat import chat_bp
from routes.calendar import calendar_bp
from services.file_validation import MAX_FILE_SIZE


def create_app() -> Flask:
    """Create and configure the Flask application."""
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    flask_app = Flask(__name__)
    flask_app.config.from_object(Config)
    flask_app.logger.setLevel(logging.INFO)
    frontend_url = flask_app.config['FRONTEND_URL']
    # Flask counts multipart boundaries and form headers toward this limit.  Leave
    # room for that small overhead while validate_upload enforces the actual
    # document limit of 10 MiB.
    flask_app.config['MAX_CONTENT_LENGTH'] = MAX_FILE_SIZE + (1024 * 1024)

    # Vercel serves the frontend and Flask function from the same origin, so
    # CORS is not required for the deployed browser upload path. If an
    # explicit frontend origin is configured, enable CORS for that origin;
    # leaving it unset must not prevent the API function from starting.
    if frontend_url:
        cors_origins = frontend_url
        if not flask_app.config['IS_PRODUCTION']:
            cors_origins = list(dict.fromkeys([
                frontend_url,
                'http://localhost:5173',
                'http://127.0.0.1:5173',
            ]))
        CORS(
            flask_app,
            resources={r'/api/*': {'origins': cors_origins}},
            methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'],
        )

    flask_app.register_blueprint(health_bp)
    flask_app.register_blueprint(summarize_bp)
    flask_app.register_blueprint(chat_bp)
    flask_app.register_blueprint(calendar_bp)
    register_error_handlers(flask_app)
    return flask_app


def register_error_handlers(flask_app: Flask) -> None:
    """Register consistent JSON responses for API errors."""

    @flask_app.errorhandler(HTTPException)
    def handle_http_error(error: HTTPException):
        return jsonify({
            'success': False,
            'message': error.description,
            'status': 'error',
        }), error.code

    @flask_app.errorhandler(Exception)
    def handle_unexpected_error(error: Exception):
        # Keep the traceback in server logs for diagnosis. Do not serialize
        # exception text because SDK errors can contain request details.
        flask_app.logger.exception('Unhandled application error: exception_type=%s', type(error).__name__)
        return jsonify({
            'success': False,
            'message': 'The document could not be processed due to a server error. Please try again later.',
            'status': 'error',
        }), 500


# Vercel and WSGI servers use this exported application instance.
app = create_app()


if __name__ == '__main__':
    app.run(
        host='0.0.0.0',
        port=int(os.getenv('PORT', '5000')),
        debug=os.getenv('FLASK_DEBUG', 'false').lower() == 'true',
    )
