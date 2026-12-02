import { useState } from 'react'
import { useAuth } from '../context/AuthContext'
import { requireSupabase } from '../services/supabase'
import { login, logout, signUp } from '../services/auth'

export default function AuthPanel() {
  const { user, loading, configured } = useAuth()
  const [mode, setMode] = useState('login'); const [email, setEmail] = useState(''); const [password, setPassword] = useState(''); const [message, setMessage] = useState(''); const [busy, setBusy] = useState(false)
  if (loading) return <span className="text-xs text-slate-500">Restoring session...</span>
  if (user) return <div className="flex items-center gap-3"><span className="hidden text-xs text-slate-500 sm:inline">{user.email}</span><button className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-medium text-slate-700" onClick={() => logout(requireSupabase())} type="button">Log out</button></div>
  if (!configured) return <span className="text-xs text-amber-700">Calendar sign-in is not configured.</span>
  const submit = async (event) => { event.preventDefault(); setBusy(true); setMessage(''); try { const client = requireSupabase(); const result = mode === 'login' ? await login(client, email, password) : await signUp(client, email, password); if (result.error) throw result.error; setMessage(mode === 'login' ? 'Signed in.' : 'Account created. Check your email if confirmation is enabled.') } catch (error) { setMessage(error.message || 'Authentication failed.') } finally { setBusy(false) } }
  return <div className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:w-auto"><form className="flex flex-wrap items-end gap-2" onSubmit={submit}><label className="min-w-32 flex-1 text-xs font-medium text-slate-600">Email<input className="mt-1 w-full rounded-lg border border-slate-200 px-2.5 py-2 text-sm" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></label><label className="min-w-32 flex-1 text-xs font-medium text-slate-600">Password<input className="mt-1 w-full rounded-lg border border-slate-200 px-2.5 py-2 text-sm" type="password" minLength="6" value={password} onChange={(e) => setPassword(e.target.value)} required /></label><button className="rounded-lg bg-brand-600 px-3 py-2 text-xs font-medium text-white disabled:opacity-50" disabled={busy} type="submit">{busy ? 'Please wait...' : mode === 'login' ? 'Log in' : 'Sign up'}</button></form><div className="mt-2 flex items-center justify-between gap-2 text-xs"><button className="text-brand-700" onClick={() => { setMode(mode === 'login' ? 'signup' : 'login'); setMessage('') }} type="button">{mode === 'login' ? 'Create an account' : 'Already have an account? Log in'}</button>{message && <span className="text-slate-500">{message}</span>}</div></div>
}
