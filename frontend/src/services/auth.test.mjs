import test from 'node:test'
import assert from 'node:assert/strict'
import { login, logout, restoreSession, signUp } from './auth.js'

function fakeClient() {
  const calls = []
  return { calls, auth: { signUp: (value) => { calls.push(['signup', value]); return Promise.resolve({ data: { session: null }, error: null }) }, signInWithPassword: (value) => { calls.push(['login', value]); return Promise.resolve({ data: { session: { access_token: 'token' } }, error: null }) }, signOut: () => { calls.push(['logout']); return Promise.resolve({ error: null }) }, getSession: () => { calls.push(['session']); return Promise.resolve({ data: { session: { access_token: 'token' } } }) } } }
}

test('signup and login call Supabase email auth', async () => { const client = fakeClient(); await signUp(client, 'a@b.test', 'password'); await login(client, 'a@b.test', 'password'); assert.deepEqual(client.calls.slice(0, 2), [['signup', { email: 'a@b.test', password: 'password' }], ['login', { email: 'a@b.test', password: 'password' }]]) })
test('session restoration and logout use the Supabase auth session', async () => { const client = fakeClient(); const restored = await restoreSession(client); await logout(client); assert.equal(restored.data.session.access_token, 'token'); assert.deepEqual(client.calls, [['session'], ['logout']]) })
