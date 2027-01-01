import test from 'node:test'
import assert from 'node:assert/strict'
import { blockers, changes, modeOf, copy } from './aiPolicy.js'

test('budget requirements remain separate from key availability', () => {
  const config = { ai_mode: 'live', has_api_key: true, pricing_configured: true }
  assert.equal(blockers(config).length, 2)
  Object.assign(config, { message_budget_cny: '0.1', rolling_budget_cny: '1', rolling_budget_remaining_cny: '0.10' })
  assert.deepEqual(blockers(config), [])
  config.rolling_budget_remaining_cny = '0.09'
  assert.match(blockers(config).join(), /不足/)
  config.rolling_budget_status = 'unavailable'
  assert.match(blockers(config).join(), /暂不可用/)
})

test('draft changes exclude unrelated settings and preserve explicit false and empty values', () => {
  const before = { auto_intents: ['spec','stock'], retry_enabled: true, reply_instructions: '简洁' }
  const draft = copy(before)
  draft.auto_intents.reverse()
  draft.high_hours = 20
  assert.deepEqual(changes(before, draft), {})
  draft.retry_enabled = false
  draft.reply_instructions = ''
  assert.deepEqual(changes(before, draft), { retry_enabled: false, reply_instructions: '' })
  assert.deepEqual(before.auto_intents, ['spec','stock'])
})

test('modes reflect server precedence for legacy policies', () => {
  assert.equal(modeOf({}), 'auto')
  assert.equal(modeOf({suggest_only: true}), 'suggest')
  assert.equal(modeOf({suggest_only: true, auto_paused: true}), 'paused')
})

test('retired workflow controls cannot be restored from history', () => {
  assert.deepEqual(changes({workflow_version:'v1'}, {workflow_version:'v2',shadow_v2:true}),
    {})
})
