"""Application configuration sourced from environment variables."""

import os
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / '.env')


class Config:
    """Base configuration for the Flask application."""

    APP_ENV = os.getenv('APP_ENV', 'development').lower()
    IS_PRODUCTION = APP_ENV == 'production' or os.getenv('VERCEL') == '1'
    GEMINI_API_KEY = os.getenv('GEMINI_API_KEY')
    GEMINI_MODEL = os.getenv('GEMINI_MODEL', 'gemini-3.8-flash')
    GEMINI_FALLBACK_MODEL = os.getenv('GEMINI_FALLBACK_MODEL', '')
    GEMINI_REQUEST_TIMEOUT_MS = 15_000
    GEMINI_RETRY_ATTEMPTS = 2
    SUPABASE_URL = os.getenv('SUPABASE_URL')
    SUPABASE_SECRET_KEY = os.getenv('SUPABASE_SECRET_KEY')
    # Local development remains convenient. On Vercel, use the deployment
    # URL when FRONTEND_URL has not been configured explicitly; same-origin
    # requests do not need CORS, but this keeps cross-origin API calls from a
    # Vercel preview/deployment origin working as well.
    _VERCEL_URL = os.getenv('VERCEL_URL')
    FRONTEND_URL = (
        os.getenv('FRONTEND_URL')
        or (f'https://{_VERCEL_URL}' if IS_PRODUCTION and _VERCEL_URL else None)
        or (None if IS_PRODUCTION else 'http://localhost:5173')
    )
    MAX_CONTENT_LENGTH = 10 * 1024 * 1024
    JSON_SORT_KEYS = False
