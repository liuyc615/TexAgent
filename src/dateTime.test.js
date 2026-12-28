import assert from 'node:assert/strict'
import test from 'node:test'
import { formatDateTime, formatTime, shanghaiDay } from './dateTime.js'

test('Shanghai calendar rolls over at 16:00 UTC even across years', () => {
  assert.equal(shanghaiDay('2026-12-31T15:59:59.999Z'), '2026-12-31')
  assert.equal(shanghaiDay('2026-12-31T16:00:00Z'), '2027-01-01')
  assert.equal(formatTime('2026-12-31T08:00:00-08:00'), '00:00')
  assert.equal(formatDateTime('2026-12-31T16:00:00Z'), formatDateTime('2027-01-01T00:00:00+08:00'))
  assert.equal(shanghaiDay(null), '')
})
