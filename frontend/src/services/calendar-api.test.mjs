import test from 'node:test'
import assert from 'node:assert/strict'
import { getCalendarDrafts, saveCalendarDrafts, getGoogleCalendarStatus, startGoogleCalendarConnection, disconnectGoogleCalendar, syncApprovedCalendarEvents } from './api.js'

const session = { access_token: 'user-a-token' }

test('calendar draft GET sends the authenticated bearer token', async () => {
  const originalFetch = globalThis.fetch
  let request
  globalThis.fetch = async (url, options) => { request = { url, options }; return new Response(JSON.stringify({ success: true, events: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } }) }
  try { await getCalendarDrafts(session) } finally { globalThis.fetch = originalFetch }
  assert.equal(request.url.endsWith('/api/v1/calendar/drafts'), true)
  assert.equal(request.options.headers.Authorization, 'Bearer user-a-token')
})

test('calendar draft PUT sends only the supplied events and bearer token', async () => {
  const originalFetch = globalThis.fetch
  let request
  globalThis.fetch = async (_url, options) => { request = options; return new Response(JSON.stringify({ success: true, events: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } }) }
  try { await saveCalendarDrafts(session, [{ id: 'event-a', status: 'approved' }]) } finally { globalThis.fetch = originalFetch }
  assert.equal(request.method, 'PUT')
  assert.equal(request.headers.Authorization, 'Bearer user-a-token')
  assert.deepEqual(JSON.parse(request.body), { events: [{ id: 'event-a', status: 'approved' }] })
})

test('calendar draft API errors are surfaced to the persistence UI', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async () => new Response(JSON.stringify({ message: 'Draft service unavailable.' }), { status: 503, headers: { 'Content-Type': 'application/json' } })
  try { await getCalendarDrafts(session); assert.fail('expected GET to reject') } catch (error) { assert.equal(error.message, 'Draft service unavailable.') } finally { globalThis.fetch = originalFetch }
})

test('Google Calendar status request failures are surfaced', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async () => new Response(JSON.stringify({ message: 'Could not retrieve Google Calendar status.' }), { status: 500, headers: { 'Content-Type': 'application/json' } })
  try {
    await assert.rejects(() => getGoogleCalendarStatus({ access_token: 'session-token' }), /Could not retrieve Google Calendar status\./)
  } finally { globalThis.fetch = originalFetch }
})

test('Google Calendar APIs use the authenticated bearer token', async () => {
  const originalFetch = globalThis.fetch
  const requests = []
  globalThis.fetch = async (url, options) => { requests.push({ url, options }); return new Response(JSON.stringify({ success: true, connected: true, authorization_url: 'https://accounts.google.test', events: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } }) }
  try {
    await getGoogleCalendarStatus(session)
    await startGoogleCalendarConnection(session)
    await disconnectGoogleCalendar(session)
    await syncApprovedCalendarEvents(session, ['draft-1'])
  } finally { globalThis.fetch = originalFetch }
  assert.deepEqual(requests.map(({ url }) => url.split('/api/')[1]), ['v1/calendar/google/status', 'v1/calendar/google/connect', 'v1/calendar/google/disconnect', 'v1/calendar/google/sync'])
  assert.equal(requests.every(({ options }) => options.headers.Authorization === 'Bearer user-a-token'), true)
  assert.equal(requests[2].options.method, 'POST')
  assert.deepEqual(JSON.parse(requests[3].options.body), { event_ids: ['draft-1'] })
})
