import { useEffect, useMemo, useRef, useState } from 'react'
import FileUpload from '../components/FileUpload'
import Icon from '../components/Icon'
import NoticeChat from '../components/NoticeChat'
import DeadlineList from '../components/DeadlineList'
import Sidebar from '../components/Sidebar'
import SummaryPreview from '../components/SummaryPreview'
import CalendarReview from '../components/CalendarReview'
import { useAuth } from '../context/AuthContext'
import { getCalendarDrafts, saveCalendarDrafts } from '../services/api'
import { extractCalendarEvents, summarizeDocument } from '../services/api'
import { persistHistory, removeNotice } from '../services/history'

function Dashboard() {
  const [activeItem, setActiveItem] = useState('Overview')
  const [result, setResult] = useState(null)
  const [history, setHistory] = useState(() => { try { return JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]') } catch { return [] } })
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('All')
  const [requestError, setRequestError] = useState('')
  const [successMessage, setSuccessMessage] = useState('')
  const [isProcessing, setIsProcessing] = useState(false)
  const [deletingId, setDeletingId] = useState(null)
  const [progress, setProgress] = useState({ stage: 'uploading', percent: 0 })
  const [calendarEvents, setCalendarEvents] = useState(() => { try { return JSON.parse(localStorage.getItem(CALENDAR_STORAGE_KEY) || '[]') } catch { return [] } })
  const [calendarPersistence, setCalendarPersistence] = useState({ state: 'local', message: '' })
  const calendarSessionRef = useRef(null)
  const calendarLoadedRef = useRef(false)
  const { session } = useAuth()

  useEffect(() => { try { localStorage.setItem(CALENDAR_STORAGE_KEY, JSON.stringify(calendarEvents)) } catch { setRequestError('Calendar review decisions could not be saved in this browser.') } }, [calendarEvents])

  useEffect(() => {
    const sessionKey = session?.access_token || null
    calendarSessionRef.current = sessionKey
    calendarLoadedRef.current = false
    if (!sessionKey) {
      setCalendarPersistence({ state: 'local', message: '' })
      return
    }

    // Clear the previous user's view immediately. The server response is the
    // source of truth for an authenticated session.
    setCalendarEvents([])
    setCalendarPersistence({ state: 'loading', message: '' })
    getCalendarDrafts(session).then(({ events }) => {
      if (calendarSessionRef.current !== sessionKey) return
      const drafts = Array.isArray(events) ? events.map((event) => ({
        ...event,
        id: event.source_event_key,
        notice_filename: event.source_notice_id,
        status: event.approval_status,
      })) : []
      setCalendarEvents(drafts)
      calendarLoadedRef.current = true
      setCalendarPersistence({ state: 'saved', message: '' })
    }).catch((error) => {
      if (calendarSessionRef.current !== sessionKey) return
      calendarLoadedRef.current = true
      setCalendarPersistence({ state: 'error', message: error.message })
    })
  }, [session?.access_token])

  useEffect(() => {
    if (!session || !calendarLoadedRef.current || calendarSessionRef.current !== session.access_token) return
    setCalendarPersistence((current) => ({ ...current, state: 'saving', message: '' }))
    const timer = setTimeout(() => saveCalendarDrafts(session, calendarEvents).then(() => {
      if (calendarSessionRef.current === session.access_token) setCalendarPersistence({ state: 'saved', message: '' })
    }).catch((error) => {
      if (calendarSessionRef.current === session.access_token) setCalendarPersistence({ state: 'error', message: error.message })
    }), 500)
    return () => clearTimeout(timer)
  }, [calendarEvents, session?.access_token])

  useEffect(() => {
    try { persistHistory(localStorage, history) } catch { setRequestError('Notice history could not be saved in this browser.') }
  }, [history])

  const categories = useMemo(() => ['All', ...new Set(history.map((item) => item.category).filter(Boolean))], [history])
  const filteredHistory = useMemo(() => history.filter((item) => (category === 'All' || item.category === category) && item.title.toLowerCase().includes(query.toLowerCase())), [history, query, category])
  const deadlines = history.flatMap((item) => item.summary?.deadlines || []).slice(0, 6)
  const navigateToSection = (label, sectionId) => { setActiveItem(label); const section = document.getElementById(sectionId); section?.scrollIntoView({ behavior: 'smooth', block: 'start' }); section?.focus({ preventScroll: true }) }

  const processFile = async (file) => {
    if (isProcessing) return
    setIsProcessing(true); setRequestError(''); setSuccessMessage(''); setResult(null); setProgress({ stage: 'uploading', percent: 0 })
    try {
      const response = await summarizeDocument(file, setProgress)
      setResult(response); setSuccessMessage(`Notice processed successfully using ${response.summary_mode === 'local' ? 'Local Summary' : 'AI Summary'}.`)
      const extracted = await extractCalendarEvents(response.summary, response.extracted_text).catch(() => ({ events: [] }))
      setCalendarEvents((items) => {
        const previous = new Map(items.filter((item) => item.notice_filename === response.filename).map((item) => [item.id, item]))
        const next = (extracted.events || []).map((event) => ({ ...event, notice_filename: response.filename, status: previous.get(event.id)?.status || event.status }))
        return [...next, ...items.filter((item) => item.notice_filename !== response.filename)]
      })
      const title = response.summary?.notice_title || response.filename
      const entry = { id: `${Date.now()}-${response.filename}`, title, filename: response.filename, category: response.summary?.department || 'General', uploadedAt: new Date().toISOString(), summary: response.summary, extracted_text: response.extracted_text, warning: response.warning }
      setHistory((items) => [entry, ...items.filter((item) => item.filename !== response.filename)].slice(0, 12))
    } catch (error) { setRequestError(error.message || 'The document could not be processed.') } finally { setIsProcessing(false) }
  }

  const deleteNotice = (item) => {
    if (isProcessing || deletingId) return
    if (!window.confirm(`Delete “${item.title}” permanently from this browser?`)) return
    setDeletingId(item.id); setRequestError('')
    try {
      const nextHistory = removeNotice(history, item.id)
      persistHistory(localStorage, nextHistory)
      setHistory(nextHistory)
      if (result?.filename === item.filename) setResult(null)
      setSuccessMessage('Notice deleted.')
    } catch { setRequestError('The notice could not be deleted. Please try again.') } finally { setDeletingId(null) }
  }

  const clearResult = () => { if (!isProcessing) { setResult(null); setRequestError(''); setSuccessMessage('') } }
  const openNotice = async (item) => { setResult({ success: true, filename: item.filename, extracted_text: item.extracted_text, summary: item.summary, summary_mode: 'saved', warning: item.warning }); const extracted = await extractCalendarEvents(item.summary, item.extracted_text).catch(() => ({ events: [] })); setCalendarEvents((items) => { const previous = new Map(items.filter((event) => event.notice_filename === item.filename).map((event) => [event.id, event])); return [...(extracted.events || []).map((event) => ({ ...event, notice_filename: item.filename, status: previous.get(event.id)?.status || event.status })), ...items.filter((event) => event.notice_filename !== item.filename)] }); window.scrollTo({ top: 0, behavior: 'smooth' }) }

  const updateVisibleCalendarEvents = (updated) => setCalendarEvents((items) => result?.filename
    ? [...updated, ...items.filter((event) => event.notice_filename !== result.filename)]
    : updated)
  return <div className="min-h-screen bg-slate-50 md:flex" data-active-page={activeItem}><Sidebar activeItem={activeItem} onNavigate={navigateToSection}/><main className="min-w-0 flex-1 p-5 sm:p-8 lg:p-10"><header className="mb-8 flex flex-col gap-4 border-b border-slate-200 pb-6 sm:flex-row sm:items-start sm:justify-between" id="overview" tabIndex="-1"><div><p className="text-sm font-medium text-brand-700">Academic workspace</p><h1 className="mt-1 text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">Your notice command centre</h1><p className="mt-2 max-w-2xl text-sm leading-6 text-slate-500">Turn college circulars into clear actions, dates, and answers you can trust.</p></div></header><div className="grid gap-4 sm:grid-cols-3"><Stat label="Notices saved" value={history.length} icon="file"/><Stat label="Deadlines found" value={deadlines.length} icon="calendar"/><Stat label="Saved categories" value={categories.length - 1} icon="grid"/></div><div className="mt-6 grid gap-6 xl:grid-cols-[minmax(0,1.1fr)_minmax(360px,0.9fr)]"><div className="space-y-6"><div className="scroll-mt-5" id="upload-notice" tabIndex="-1"><FileUpload isProcessing={isProcessing} onClearResult={clearResult} onProcess={processFile} progress={progress} requestError={requestError} successMessage={successMessage}/></div><div className="scroll-mt-5" id="notice-history" tabIndex="-1"><History items={filteredHistory} query={query} category={category} categories={categories} deletingId={deletingId} onQuery={setQuery} onCategory={setCategory} onOpen={openNotice} onDelete={deleteNotice}/></div></div><div className="space-y-6"><SummaryPreview isProcessing={isProcessing} result={result}/><DeadlineList deadlines={result?.summary?.deadlines || deadlines}/><NoticeChat result={result}/></div></div><div className="mt-6"><CalendarReview events={calendarEvents.filter((event) => !result?.filename || event.notice_filename === result.filename)} onChange={updateVisibleCalendarEvents} authenticated={Boolean(session)} persistenceState={calendarPersistence.state} persistenceError={calendarPersistence.message}/></div><div className="mt-6 grid gap-6 lg:grid-cols-2"><InfoSection id="api-documentation" title="Privacy by design">Notice text is sent only to the configured processing API when you choose Process notice. Saved history remains in this browser.</InfoSection><InfoSection id="settings" title="Settings">Categories are inferred from notice summaries. Deadline metadata is ready for reminder integrations, but no notifications are sent automatically.</InfoSection></div></main></div>
}

function Stat({ label, value, icon }) { return <article className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm"><div className="flex items-center justify-between"><div><p className="text-sm font-medium text-slate-500">{label}</p><p className="mt-2 text-2xl font-bold text-slate-900">{value}</p></div><div className="grid h-10 w-10 place-items-center rounded-xl bg-brand-50 text-brand-700"><Icon name={icon} size={19}/></div></div></article> }

function History({ items, query, category, categories, deletingId, onQuery, onCategory, onOpen, onDelete }) {
  return <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-6"><div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between"><div><h2 className="text-sm font-semibold text-slate-900">Recent notices</h2><p className="mt-1 text-sm text-slate-500">Your processed documents, saved locally for quick return.</p></div><div className="flex gap-2"><label className="relative"><span className="sr-only">Search notices</span><Icon className="pointer-events-none absolute left-2.5 top-2.5 text-slate-400" name="search" size={16}/><input className="w-44 rounded-lg border border-slate-200 py-2 pl-8 pr-2 text-xs outline-none focus:border-brand-500" onChange={(e) => onQuery(e.target.value)} placeholder="Search notices" value={query}/></label><select aria-label="Filter notices by category" className="rounded-lg border border-slate-200 px-2 text-xs" onChange={(e) => onCategory(e.target.value)} value={category}>{categories.map((item) => <option key={item}>{item}</option>)}</select></div></div>{items.length ? <div className="mt-5 divide-y divide-slate-100">{items.map((item) => <div className="flex w-full items-center justify-between gap-3 py-3" key={item.id}><button className="min-w-0 flex-1 text-left transition hover:bg-slate-50" onClick={() => onOpen(item)} type="button"><span className="block truncate text-sm font-semibold text-slate-800">{item.title}</span><span className="mt-1 block text-xs text-slate-500">{item.category} · {new Date(item.uploadedAt).toLocaleDateString()}</span></button><button aria-label={`Delete ${item.title}`} className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-red-100 px-2.5 py-2 text-xs font-medium text-red-600 transition hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-50" disabled={Boolean(deletingId)} onClick={() => onDelete(item)} type="button"><Icon name="trash" size={15}/><span className="hidden sm:inline">{deletingId === item.id ? 'Deleting...' : 'Delete'}</span></button></div>)}</div> : <div className="mt-5 grid min-h-36 place-items-center rounded-xl border border-dashed border-slate-200 bg-slate-50 p-6 text-center"><div><Icon className="mx-auto text-slate-400" name="file" size={22}/><p className="mt-3 text-sm font-medium text-slate-700">{query || category !== 'All' ? 'No matching notices' : 'No notices yet'}</p><p className="mt-1 text-xs text-slate-500">Process a notice to build your private history.</p></div></div>}</section>
}

function InfoSection({ id, title, children }) { return <section className="scroll-mt-5 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-6" id={id} tabIndex="-1"><h2 className="text-sm font-semibold text-slate-900">{title}</h2><div className="mt-2 text-sm leading-6 text-slate-500">{children}</div></section> }
export default Dashboard

const STORAGE_KEY = 'college-notice-history-v1'
const CALENDAR_STORAGE_KEY = 'college-notice-calendar-review-v1'
