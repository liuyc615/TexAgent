import test from 'node:test'
import assert from 'node:assert/strict'
import { slaText, serviceTime, sampleRate } from './workbenchPresentation.js'

test('SLA uses the batch clock and excludes completed and historical tickets', () => {
  const t = { status: 'pending', source_type: 'created', sla_due_at: '2026-12-24T14:00:00+08:00' }
  const now = '2026-12-24T05:30:00Z'
  assert.equal(slaText(t, now), '剩余 30 分钟')
  assert.equal(slaText(t, t.sla_due_at), '已到期')
  assert.equal(slaText(t, '2026-12-24T07:05:00Z'), '逾期 1 小时 5 分钟')
  assert.equal(slaText(t, undefined), '')
  for (const status of ['resolved','closed']) assert.equal(slaText({ ...t, status }, now), '')
  assert.equal(slaText({ ...t, source_type: 'history' }, now), '')
})
test('service metrics separate missing samples, zeros and short durations', () => {
  assert.equal(serviceTime(null), '—')
  assert.equal(serviceTime(0), '0 秒')
  assert.equal(serviceTime(0.0001), '小于 1 秒')
  assert.equal(serviceTime(3599.7), '1 小时')
  assert.equal(sampleRate(0, 0), '—')
  assert.equal(sampleRate(0, 1), '0%')
})
