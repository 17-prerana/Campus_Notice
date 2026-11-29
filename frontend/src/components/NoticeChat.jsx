import { useState } from 'react'
import Icon from './Icon'
import { chatWithNotice } from '../services/api'

function NoticeChat({ result }) {
  const [messages, setMessages] = useState([])
  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const ask = async (event) => {
    event.preventDefault()
    const value = question.trim()
    if (!value || busy || !result?.extracted_text) return
    setQuestion(''); setError(''); setBusy(true)
    const next = [...messages, { role: 'user', content: value }]
    setMessages(next)
    try {
      const response = await chatWithNotice(value, result.extracted_text, next)
      setMessages([...next, { role: 'assistant', content: response.answer }])
    } catch (requestError) {
      setError(requestError.message || 'Chat is temporarily unavailable.')
    } finally { setBusy(false) }
  }
  const suggestions = ['When is the registration deadline?', 'Who is eligible?', 'What documents are required?']
  return <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-6" aria-label="Chat with notice">
    <div className="flex items-start gap-3"><div className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-brand-50 text-brand-700"><Icon name="message" size={19}/></div><div><h2 className="text-sm font-semibold text-slate-900">Chat with this notice</h2><p className="mt-1 text-sm text-slate-500">Ask questions grounded in the currently processed document.</p></div></div>
    {!result?.extracted_text ? <div className="mt-5 rounded-xl border border-dashed border-slate-200 bg-slate-50 p-4 text-sm text-slate-500">Process a notice to start asking questions.</div> : <>
      <div className="mt-4 space-y-3" aria-live="polite">{messages.map((message, index) => <div className={`rounded-xl px-3 py-2.5 text-sm leading-6 ${message.role === 'user' ? 'ml-8 bg-brand-50 text-brand-950' : 'mr-8 bg-slate-50 text-slate-700'}`} key={`${message.role}-${index}`}><span className="sr-only">{message.role === 'user' ? 'You' : 'Assistant'}: </span>{message.content}</div>)}{busy && <div className="mr-8 rounded-xl bg-slate-50 px-3 py-2.5 text-sm text-slate-500">Checking the notice…</div>}</div>
      {!messages.length && <div className="mt-4 flex flex-wrap gap-2">{suggestions.map((item) => <button className="rounded-full border border-slate-200 px-3 py-1.5 text-xs text-slate-600 transition hover:border-brand-300 hover:text-brand-700" key={item} onClick={() => setQuestion(item)} type="button">{item}</button>)}</div>}
      <form className="mt-4 flex gap-2" onSubmit={ask}><label className="sr-only" htmlFor="notice-question">Ask about this notice</label><input className="min-w-0 flex-1 rounded-xl border border-slate-200 px-3 py-2.5 text-sm outline-none transition placeholder:text-slate-400 focus:border-brand-500 focus:ring-2 focus:ring-brand-100" disabled={busy} id="notice-question" onChange={(event) => setQuestion(event.target.value)} placeholder="Ask a question…" value={question}/><button aria-label="Send question" className="grid h-11 w-11 shrink-0 place-items-center rounded-xl bg-brand-600 text-white transition hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50" disabled={busy || !question.trim()} type="submit"><Icon name="send" size={17}/></button></form>
      {error && <p className="mt-2 text-sm text-red-700" role="alert">{error}</p>}
    </>}
  </section>
}
export default NoticeChat
