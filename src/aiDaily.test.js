import test from 'node:test'
import assert from 'node:assert/strict'
import { dayDetails, dayMetrics, linePath, metrics, money, scale, summarize } from './aiDaily.js'

const empty = {
  messages: 0, conversations: 0, calls: 0, unknown: 0, unanswered: 0,
  reasons: { knowledge: 0, business: 0, system: 0 },
  duration_ms: 0, timed: 0, p95_ms: null, tokens: [0, 0, 0],
  estimated_cny: '0', cost_parts_cny: ['0','0','0'], usage_unknown: 0,
  unpriced: 0, legacy_usd: 0, ratings: [0,0,0,0,0],
}

test('summary weights timings, known outcomes and explicit ratings by sample size', () => {
  const rows = [
    { ...empty, messages: 5, timed: 4, duration_ms: 2000, unanswered: 2, ratings: [0,0,0,0,3] },
    { ...empty, messages: 2, timed: 1, duration_ms: 3000, unknown: 1, ratings: [1,0,0,0,0] },
    empty,
  ].map(dayMetrics)
  const r = summarize(rows)
  assert.equal(r.average, 1)
  assert.equal(r.rate, 200 / 6)
  assert.equal(r.score, 4)
  assert.equal(r.satisfaction, 75)
  assert.equal(rows[2].score, null)
  assert.equal(rows[2].rate, null)
  assert.equal(rows[2].average, null)
  assert.equal(rows[2].unitCost, null)
})

test('unknown calls stay distinct from free rules and small CNY amounts survive', () => {
  const missing = { ...empty, messages:1, calls:1, unpriced:1, usage_unknown:1, tokens:null, estimated_cny:null }
  const known = { ...empty, messages:2, calls:1, tokens:[31,256,8], estimated_cny:'0.00013624' }
  assert.equal(summarize([empty, missing]).fee, null)
  assert.equal(summarize([empty, missing]).volume, null)
  assert.equal(summarize([known, missing]).volume, 295)
  assert.equal(summarize([known, missing]).unitCost, null)
  assert.equal(dayMetrics(known).unitCost, 0.00006812)
  assert.equal(money(summarize([known, missing]).fee), '¥0.00013624')
  assert.equal(money(0), '¥0')
  assert.equal(money(null), '—')
})

test('all switches handle empty dates and disconnected samples', () => {
  const row = dayMetrics(empty)
  metrics.forEach((metric, i) => metric.options.forEach(option => {
    assert.notEqual(row[option.key], undefined)
    assert.ok(dayDetails(i, option, row).lines.length)
    assert.ok(scale([row[option.key]], option.key).max > 0)
  }))
  assert.equal(linePath([1,null,3,2], i=>i, n=>n), 'M0 1 M2 3 L3 2')
})
