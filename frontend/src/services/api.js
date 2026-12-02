const configuredApiBaseUrl = import.meta.env?.VITE_API_BASE_URL?.trim()
const isLocalApiUrl = configuredApiBaseUrl && /^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?\/?$/i.test(configuredApiBaseUrl)
const API_BASE_URL = import.meta.env?.PROD
  ? (configuredApiBaseUrl && !isLocalApiUrl ? configuredApiBaseUrl.replace(/\/$/, '') : '')
  : (configuredApiBaseUrl || 'http://localhost:5000')
const GENERIC_PROCESSING_ERROR = 'The document could not be processed.'

const FRIENDLY_ERRORS = {
  authentication: 'The Gemini API key is missing, invalid, or not permitted. Check the server configuration.',
  permission: 'The Gemini API key does not have permission to use this service.',
  unsupported_model: 'The configured Gemini model is not available for this API key. Update the model settings and try again.',
  rate_limit: 'Gemini rate limit or quota reached. Please wait a moment and retry.',
  timeout: 'Gemini took too long to respond. Please retry the notice.',
  ocr_failure: 'OCR could not read one or more pages of this notice. Check the scan quality and retry.',
  summarization_failure: 'The notice text was extracted, but summarization failed. Please retry.',
  empty_text: 'No readable text was found in this PDF. Try a clearer scan or text-based PDF.',
  invalid_pdf: 'The PDF could not be opened or rendered. Please choose a valid PDF.',
  gemini_unavailable: 'Gemini is temporarily overloaded. Please retry in a moment.',
}

function messageForFailedResponse(status, data) {
  // Backend OCR diagnostics are deliberately sanitized server-side and are
  // more useful than hiding every OCR failure behind one generic message.
  if (data?.error_code === 'ocr_failure' && typeof data?.message === 'string' && data.message.trim()) return data.message
  if (data?.error_code && FRIENDLY_ERRORS[data.error_code]) return FRIENDLY_ERRORS[data.error_code]
  if (typeof data?.message === 'string' && data.message.trim()) return data.message
  if (status === 413) return 'The document is too large. Please choose a file smaller than 10 MB.'
  if (status >= 500) return 'The document could not be processed because the server is temporarily unavailable.'
  return 'Unable to complete the request.'
}

/** Makes a request to the Flask API and returns parsed JSON. */
export async function apiRequest(path, options = {}) {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    headers: { Accept: 'application/json', ...options.headers },
    ...options,
  })

  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    throw new Error(messageForFailedResponse(response.status, data))
  }

  return data
}

export function getHealthStatus() {
  return apiRequest('/api/health')
}

export function chatWithNotice(question, documentText, history = []) {
  return apiRequest('/api/v1/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question, document_text: documentText, history }),
  })
}

export function extractCalendarEvents(summary, extractedText) {
  return apiRequest('/api/v1/calendar/extract', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ summary, extracted_text: extractedText }),
  })
}

async function calendarHeaders(session) {
  if (!session?.access_token) throw new Error('Sign in to use persistent calendar features.')
  return { 'Content-Type': 'application/json', Authorization: `Bearer ${session.access_token}` }
}

export async function getCalendarDrafts(session) {
  return apiRequest('/api/v1/calendar/drafts', { headers: await calendarHeaders(session) })
}

export async function saveCalendarDrafts(session, events) {
  return apiRequest('/api/v1/calendar/drafts', { method: 'PUT', headers: await calendarHeaders(session), body: JSON.stringify({ events }) })
}

export async function getGoogleCalendarStatus(session) {
  return apiRequest('/api/v1/calendar/google/status', { headers: await calendarHeaders(session) })
}

export async function startGoogleCalendarConnection(session) {
  return apiRequest('/api/v1/calendar/google/connect', { headers: await calendarHeaders(session) })
}

export async function disconnectGoogleCalendar(session) {
  return apiRequest('/api/v1/calendar/google/disconnect', { method: 'POST', headers: await calendarHeaders(session) })
}

export async function syncApprovedCalendarEvents(session, eventIds) {
  return apiRequest('/api/v1/calendar/google/sync', { method: 'POST', headers: await calendarHeaders(session), body: JSON.stringify({ event_ids: eventIds }) })
}

export function getCalendarStatus() {
  return apiRequest('/api/v1/calendar/status')
}

/** Upload one document and report transport progress plus the known server stage. */
export function summarizeDocument(file, onProgress) {
  return new Promise((resolve, reject) => {
    const requestStartedAt = performance.now()
    const formData = new FormData()
    formData.append('file', file)

    const request = new XMLHttpRequest()
    request.open('POST', `${API_BASE_URL}/api/v1/summarize`)
    // Allow bounded Gemini retries plus model verification/fallback without
    // making the browser give up before the Vercel function does.
    // The backend allows at most two short Gemini attempts before returning a
    // local summary or a precise OCR error.
    request.timeout = 270_000
    request.setRequestHeader('Accept', 'application/json')
    request.upload.addEventListener('progress', (event) => {
      if (!event.lengthComputable) return
      const percent = Math.round((event.loaded / event.total) * 100)
      onProgress?.({ stage: 'uploading', percent })
    })
    request.upload.addEventListener('loadend', () => onProgress?.({
      stage: file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf')
        ? 'extracting-pdf-text'
        : 'processing-image',
      percent: null,
    }))
    request.addEventListener('load', () => {
      let data = {}
      try { data = JSON.parse(request.responseText) } catch { /* Handled below. */ }
      data.frontend_request_ms = Math.round(performance.now() - requestStartedAt)
      onProgress?.({ stage: 'preparing-results', percent: null, request_ms: data.frontend_request_ms })
      if (request.status >= 200 && request.status < 300 && data.success === true && data.summary) {
        resolve(data)
      } else {
        reject(new Error(messageForFailedResponse(request.status, data) || GENERIC_PROCESSING_ERROR))
      }
    })
    request.addEventListener('error', () => reject(new Error(navigator.onLine === false
      ? 'No network connection. Check your connection and try again.'
      : 'Unable to reach the College Notice API. Make sure the backend is running and CORS is enabled.')))
    request.addEventListener('timeout', () => reject(new Error('The processing request exceeded the server processing window. Please retry the notice.')))
    request.addEventListener('abort', () => reject(new Error('The processing request was cancelled.')))
    request.send(formData)
  })
}
