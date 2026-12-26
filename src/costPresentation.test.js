import test from 'node:test'
import assert from 'node:assert/strict'
import { presentCost } from './costPresentation.js'

test('CNY preserves small amounts and accepts decimal strings', () => {
  assert.equal(presentCost({ currency: 'CNY', estimated_cost_cny: '0.00086912' }).amount, '¥ 0.00086912')
})
test('legacy and unpriced calls remain visible', () => {
  assert.match(presentCost({ currency: 'CNY', estimated_cost_cny: 0, legacy_usd_call_count: 2, unpriced_call_count: 1 }).note, /1 次调用待计价，2 次历史/)
})
test('missing cost and old currency never masquerade as zero CNY', () => {
  for (const metrics of [{}, {currency: 'USD', estimated_cost_cny: 1}, {currency: 'CNY', estimated_cost_cny: null}]) {
    assert.equal(presentCost(metrics).amount, '待计价')
  }
})
test('offline sample is explicitly marked', () => {
  assert.equal(presentCost(null, '0.030000').amount, '¥ 0.030000')
})
