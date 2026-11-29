import assert from 'node:assert/strict'
import test from 'node:test'
import { persistHistory, removeNotice } from './history.js'

test('delete removes only the selected notice', () => {
  const notices = [{ id: 'one' }, { id: 'two' }]
  assert.deepEqual(removeNotice(notices, 'one'), [{ id: 'two' }])
})

test('deleted notice is absent from persisted history', () => {
  const values = new Map()
  const storage = { setItem: (key, value) => values.set(key, value) }
  persistHistory(storage, removeNotice([{ id: 'one' }, { id: 'two' }], 'two'))
  assert.deepEqual(JSON.parse(values.get('college-notice-history-v1')), [{ id: 'one' }])
})
