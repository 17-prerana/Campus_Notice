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
    # 3.5 Flash-Lite is the dependable multimodal baseline. Keep the model
    # configurable because model access is project/key dependent.
    GEMINI_MODEL = os.getenv('GEMINI_MODEL', 'gemini-3.5-flash-lite')
    GEMINI_FALLBACK_MODEL = os.getenv('GEMINI_FALLBACK_MODEL', 'gemini-3.5-flash-lite')
    # Keep provider work comfortably below the browser and serverless budgets.
    GEMINI_REQUEST_TIMEOUT_MS = 20_000
    GEMINI_RETRY_ATTEMPTS = 1
    # A primary attempt plus fallback verification and one fallback attempt.
    # The individual provider timeout remains 20 seconds.
    GEMINI_TOTAL_BUDGET_MS = 60_000
    # Leave headroom below the Vercel function's 300-second maximum while
    # allowing scanned multipage PDFs to OCR one page at a time.
    DOCUMENT_PROCESSING_BUDGET_MS = 240_000
    # Optional path to the Tesseract executable. Vercel deployments should
    # provide a compatible binary through the runtime/image or leave this
    # unset to use the configured Gemini OCR fallback.
    TESSERACT_CMD = os.getenv('TESSERACT_CMD', '')
    TESSDATA_PREFIX = os.getenv('TESSDATA_PREFIX', '')
    OCR_MAX_PAGES = 40
    OCR_MAX_PIXELS_PER_PAGE = 20_000_000
    SUPABASE_URL = os.getenv('SUPABASE_URL')
    # Publishable/anon key is used only by the backend's Supabase Auth user
    # verification client. It is never exposed through frontend configuration.
    # Supabase renamed the dashboard's anon key to publishable key. Accept
    # both names so existing deployments and new production projects work.
    SUPABASE_ANON_KEY = os.getenv('SUPABASE_ANON_KEY') or os.getenv('SUPABASE_PUBLISHABLE_KEY')
    # Retained for future server-side database operations. Phase 2A does not
    # use this key and it must never be sent to the browser.
    SUPABASE_SECRET_KEY = os.getenv('SUPABASE_SECRET_KEY')
    SUPABASE_SERVICE_ROLE_KEY = os.getenv('SUPABASE_SERVICE_ROLE_KEY')
    # Local development remains convenient. On Vercel, use the deployment
    # URL when FRONTEND_URL has not been configured explicitly; same-origin
    # requests do not need CORS, but this keeps cross-origin API calls from a
    # Vercel preview/deployment origin working as well.
    # VERCEL_URL is a deployment/preview hostname. OAuth must return to the
    # stable production hostname when Vercel provides it.
    _VERCEL_URL = os.getenv('VERCEL_PROJECT_PRODUCTION_URL') or os.getenv('VERCEL_URL')
    FRONTEND_URL = (
        os.getenv('FRONTEND_URL')
        or (f'https://{_VERCEL_URL}' if IS_PRODUCTION and _VERCEL_URL else None)
        or (None if IS_PRODUCTION else 'http://localhost:5173')
    )
    MAX_CONTENT_LENGTH = 10 * 1024 * 1024
    JSON_SORT_KEYS = False

    # Google Calendar OAuth
    GOOGLE_CLIENT_ID = os.getenv('GOOGLE_CLIENT_ID')
    GOOGLE_CLIENT_SECRET = os.getenv('GOOGLE_CLIENT_SECRET')
    GOOGLE_REDIRECT_URI = os.getenv(
        'GOOGLE_REDIRECT_URI',
        'http://localhost:5000/api/v1/calendar/google/callback'
    )

    GOOGLE_TOKEN_ENCRYPTION_KEY = os.getenv('GOOGLE_TOKEN_ENCRYPTION_KEY')
    CALENDAR_DEFAULT_TIME_ZONE = os.getenv(
        'CALENDAR_DEFAULT_TIME_ZONE',
        'Asia/Kolkata'
    )

    SECRET_KEY = os.getenv('FLASK_SECRET_KEY')
