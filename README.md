# College Notice Assistant

An AI-powered college notice workspace that extracts text from PDFs and images, produces grounded structured summaries, surfaces explicit deadlines, and lets students ask questions about the currently processed notice.

## Problem statement

College notices are often distributed as lengthy PDFs across multiple channels. Important dates, eligibility rules, and required actions can be missed. This project will provide one focused workspace for organising notices and making their key information easier to understand.

## Objectives

- Provide a clean, responsive dashboard for managing notices and circulars.
- Accept PDF documents for later text extraction with PyMuPDF.
- Use Google Gemini to generate clear summaries in a future phase.
- Store application data securely with Supabase.
- Keep frontend and backend independently deployable.

## Technology stack

| Layer | Technology |
| --- | --- |
| Frontend | React, Vite, Tailwind CSS |
| Backend | Python, Flask, Flask-CORS |
| Database | Supabase |
| AI | Google GenAI SDK (Gemini) |
| PDF processing | PyMuPDF |
| Deployment | Vercel |

## Folder structure

```text
college-notice-assistant/
├── frontend/                 # Vite + React dashboard
│   ├── src/components/       # Reusable UI components
│   ├── src/pages/            # Page-level components
│   └── src/services/         # API client
├── backend/                  # Flask API
│   ├── routes/               # API blueprints
│   ├── services/             # Future business services
│   └── utils/                # Future shared utilities
└── database/                 # Future Supabase schema and migrations
```

## Prerequisites

- Node.js 20 or later
- Python 3.12 (see `backend/.python-version`)

## Environment setup

Create local environment files from the examples. Never commit the resulting `.env` files.

```powershell
Copy-Item backend/.env.example backend/.env
Copy-Item frontend/.env.example frontend/.env
```

Backend variables:

| Variable | Purpose |
| --- | --- |
| `APP_ENV` | Use `development` locally and `production` in Vercel. |
| `GEMINI_API_KEY` | Optional server-only Google Gemini credential. It is used for AI summaries and as the final OCR fallback. |
| `TESSERACT_CMD` | Optional path to the Tesseract executable. Tesseract is preferred for local OCR; leave unset when the runtime provides `tesseract` on `PATH`. |
| `GEMINI_MODEL` | Optional Gemini model name; defaults to `gemini-3.5-flash-lite`. |
| `GEMINI_FALLBACK_MODEL` | Optional fallback model. It is called only after a retryable primary failure; configure a compatible `generateContent` model for the key. No preflight `models.list` verification call is made. |
| `TESSERACT_CMD` | Optional path to a Linux Tesseract executable. The executable and its native libraries must be bundled separately; `pytesseract` alone is not sufficient. |
| `TESSDATA_PREFIX` | Optional path to the directory containing `eng.traineddata` and other Tesseract language files. |
| `SUPABASE_URL` | Supabase project URL; required when database features are added. |
| `SUPABASE_SECRET_KEY` | Server-only Supabase credential; do not expose it to the frontend. |
| `FRONTEND_URL` | Allowed CORS origin, such as `http://localhost:5173`. |

Frontend variables:

| Variable | Purpose |
| --- | --- |
| `VITE_API_BASE_URL` | Local Flask API base URL, such as `http://localhost:5000`. Leave unset in Vercel so the frontend uses same-origin `/api` routes. |

## Run locally

Start the backend in one terminal:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

Start the frontend in another terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open the Vite URL shown in the terminal (normally `http://localhost:5173`).

## Health check

With the Flask server running, request:

```powershell
Invoke-RestMethod http://localhost:5000/api/health
```

Expected response:

```json
{
  "success": true,
  "message": "College Notice Assistant API is running",
  "status": "healthy"
}
```

## Vercel deployment

This repository deploys as one Vercel project. The Vite frontend is built from `frontend/`, and Vercel runs the Flask WSGI application through `api/index.py`, which imports the existing `backend/app.py` application. The root `vercel.json` supplies the Vite build/output settings and function configuration.

1. Push this repository to GitHub, then choose **Add New → Project** in Vercel and import the repository.
2. Keep the Vercel project **Root Directory** set to the repository root. Do not set it to `frontend/` or `backend/`.
3. The checked-in `vercel.json` supplies the install command, build command, and output directory. No Gunicorn start command is used on Vercel.
4. In **Settings → Environment Variables**, add the following for Production (and Preview if you want previews to process documents):

   | Variable | Value |
   | --- | --- |
   | `APP_ENV` | `production` |
   | `GEMINI_API_KEY` | Your secret Gemini API key |
   | `GEMINI_MODEL` | Optional; defaults to `gemini-3.5-flash-lite` |
   | `GEMINI_FALLBACK_MODEL` | Optional; set only to a model verified for this key and `generateContent` |
   | `FRONTEND_URL` | Optional exact frontend origin, for example `https://your-project.vercel.app`; Vercel uses `VERCEL_URL` automatically when omitted |

   Do not set `VITE_API_BASE_URL` in Vercel. The production frontend uses the same-origin API paths `/api/health` and `/api/v1/summarize`, so the Gemini key is never shipped to the browser.
5. Deploy from the Vercel dashboard. Confirm `GET https://your-project.vercel.app/api/health` returns a healthy JSON response, then test a small PDF or image upload.

Vercel Functions use the configured Python 3.12 runtime and have a 500 MB uncompressed Python function-bundle limit. Tests and fixture files are excluded from the runtime bundle. PyMuPDF must install its Linux wheel during Vercel's build; verify the first deployment log because the final dependency bundle size cannot be confirmed locally.

Summary calls use one initial request plus at most two retries for 429, 500, 502, and 503 responses. OCR calls make one attempt per model and move directly to the configured fallback after a retryable primary failure, avoiding a second full timeout for every scanned page. Backoff is jittered and capped; `Retry-After` is honored up to two seconds. Authentication, malformed requests, unsupported models, invalid PDFs, and response parsing errors are not blindly retried. If `GEMINI_FALLBACK_MODEL` is set, it is used only after a retryable primary failure; the fallback generation request is the compatibility check and no separate `models.list` request is made.

### Vercel upload and execution limits

The application validation limit is 10 MB, but Vercel Functions currently limit request and response bodies to 4.5 MB. Files larger than 4.5 MB are rejected by Vercel before Flask can process them, so the deployed upload path does not support the full local 10 MB limit. Scanned multi-page PDFs are rendered in bounded batches and OCRed page by page. The application prefers Tesseract, with Gemini used only when configured and local OCR is unavailable. Vercel does not provide a system Tesseract binary by default, so a deployment that needs provider-independent OCR must supply a compatible binary and set `TESSERACT_CMD`.

## Main features

- PDF, JPG, JPEG, and PNG uploads with size/signature validation.
- Page-ordered extraction for text PDFs, scanned PDFs, mixed PDFs, and images.
- Tesseract OCR with configured Gemini vision fallback; Gemini model selection remains environment-driven.
- Structured summaries covering overview, announcements, dates, eligibility, documents, fees when stated, actions, contacts, warnings, and source information.
- Explicit deadline/event extraction with source pages and upcoming/passed status where the date can be parsed.
- Grounded “Chat with this notice” answers with page references and safe missing-context handling.
- Browser-local notice history with search, category filters, saved summaries, and clear empty/loading/error states.

## API endpoints

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/api/health` | API liveness |
| GET | `/api/health/ocr` | Safe OCR capability diagnostic |
| POST | `/api/v1/summarize` | Multipart `file` upload and structured summary |
| POST | `/api/v1/chat` | JSON `{ question, document_text, history }` grounded chat |

## Document processing

The API accepts PDF, JPG, JPEG, and PNG notice files up to 10 MB at `POST /api/v1/summarize` using multipart form field `file`. It extracts native PDF text with PyMuPDF, prefers Tesseract OCR for scanned PDFs and images, and uses Gemini vision OCR only as an optional fallback. If OCR fails, it returns a clear error and does not generate a summary from missing text. Gemini remains optional for local extractive summarisation. `GET /api/health/ocr` reports only whether Tesseract and English language data are available; it never returns executable paths or environment values. No Supabase integration, API authentication, or webhooks are included.

## Known limitations

Notice history is intentionally browser-local because the existing architecture has no authenticated persistence layer; clearing browser storage removes it. Chat context is supplied by the current browser result and is not a cross-user document store. Reminder metadata is prepared, but the application does not send notifications. Vercel request-body limits still apply to uploads, and scans over the configured page/time limits are rejected safely.

## Testing

```powershell
cd backend
python -m pytest tests -q
cd ..\ocr-service
python -m pytest tests -q
cd ..\frontend
npm.cmd run build
```

The OCR suite is run from `ocr-service` because its tests intentionally import the local `server` module. Running both suites from the repository root is not supported by that existing import layout.
